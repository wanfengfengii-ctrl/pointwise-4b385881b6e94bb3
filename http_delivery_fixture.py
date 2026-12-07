from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from http.client import HTTPConnection, IncompleteRead, RemoteDisconnected
from pathlib import Path
from socket import SHUT_WR
from tempfile import TemporaryDirectory
from threading import Event, Lock, Thread
from urllib.parse import urlencode

from tests.support import Browser, Page, require_status
from workbench.application import build_server, dispatch_request, load_demo
from workbench.storage import open_database

_TIMEOUT = 8


class ResponseGate:
    """Pause one matching HTTP response and observe its body writes."""

    def __init__(self, target, outcome="write", *, method="POST"):
        if outcome not in {"write", "abort", "uncertain"}:
            raise ValueError(f"Unsupported transport outcome: {outcome}")
        self.target = target
        self.method = method
        self.outcome = outcome
        self.ready = Event()
        self.resume = Event()
        self.finished = Event()
        self.body_calls = 0
        self.written = bytearray()
        self._claim_lock = Lock()

    def claim(self, method, target):
        with self._claim_lock:
            if self.ready.is_set() or (method, target) != (self.method, self.target):
                return False
            self.ready.set()
            return True


class _FixtureDisconnect(ConnectionResetError):
    pass


def _disconnect(connection, message):
    try:
        connection.shutdown(SHUT_WR)
    except OSError:
        pass
    raise _FixtureDisconnect(message)


class _BodyWriter:
    def __init__(self, stream, connection, gate):
        self._stream = stream
        self._connection = connection
        self._gate = gate

    def __getattr__(self, name):
        return getattr(self._stream, name)

    def write(self, data):
        if not data:
            return self._stream.write(data)
        self._gate.body_calls += 1
        if self._gate.outcome == "uncertain":
            prefix = data[:-1]
            written = self._stream.write(prefix)
            self._gate.written.extend(prefix[:written])
            _disconnect(self._connection, "Connection lost during body write")
        written = self._stream.write(data)
        self._gate.written.extend(data[:written])
        return written


def install_gate(server, gate):
    """Install before serve_forever on a server returned by build_server."""
    class ObservedHandler(server.RequestHandlerClass):
        _observed = False

        def send_response(self, code, message=None):
            if gate.claim(self.command, self.path):
                self._observed = True
                if not gate.resume.wait(_TIMEOUT):
                    raise AssertionError("The test did not release the response gate")
                if gate.outcome == "abort":
                    _disconnect(self.connection, "Connection closed before response body")
            super().send_response(code, message)

        def end_headers(self):
            super().end_headers()
            if self._observed:
                self.wfile = _BodyWriter(self.wfile, self.connection, gate)

        def handle_one_request(self):
            try:
                super().handle_one_request()
            except _FixtureDisconnect:
                self.close_connection = True
            finally:
                if self._observed:
                    gate.finished.set()
                    self._observed = False

    server.RequestHandlerClass = ObservedHandler


def _collect_answer(port, target):
    with closing(HTTPConnection("127.0.0.1", port, timeout=_TIMEOUT + 2)) as client:
        client.request("POST", target, urlencode({"choice": "above"}), {
            "Content-Type": "application/x-www-form-urlencoded",
        })
        try:
            with client.getresponse() as response:
                try:
                    return ("complete", response.status, response.read())
                except IncompleteRead as error:
                    return ("truncated", response.status, error.partial)
        except RemoteDisconnected:
            return ("no-response", None, b"")


def _verify(database, release_id, outcome):
    with closing(open_database(database)) as connection:
        opened = dispatch_request(connection, "POST", "/practice", {
            "release_id": str(release_id), "specimen_id": "A",
        })
    practice_id = require_status(Page(opened.status, opened.body), 201).value("practice-id")
    target = f"/practice/{practice_id}/answer"
    gate = ResponseGate(target, outcome)
    with build_server(database, port=0) as server:
        install_gate(server, gate)
        worker = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        worker.start()
        try:
            with ThreadPoolExecutor(max_workers=1) as callers:
                pending = callers.submit(_collect_answer, server.server_port, target)
                try:
                    assert gate.ready.wait(_TIMEOUT), "The response never reached the gate"
                    assert not pending.done() and gate.body_calls == 0
                    review = require_status(Browser(server.server_port).get(f"/reviews/{practice_id}"), 200)
                    assert review.value("first-answer") == "高于区间"
                    assert review.value("expected-fit") == "区间内"
                finally:
                    gate.resume.set()
                observed, status, body = pending.result(timeout=_TIMEOUT + 2)
            assert gate.finished.wait(_TIMEOUT), "The response handler did not finish"
        finally:
            server.shutdown()
            worker.join()
    assert body == bytes(gate.written)
    if outcome == "abort":
        assert (observed, status, gate.body_calls) == ("no-response", None, 0)
    else:
        expected = "complete" if outcome == "write" else "truncated"
        assert (observed, status, gate.body_calls) == (expected, 200, 1)
        assert b"expected-fit" in body
    print(f"V1_A_FIRST_ANSWER transport={observed} status={status} body_bytes={len(body)}")


def main():
    with TemporaryDirectory() as directory:
        database = Path(directory) / "classroom.sqlite3"
        _, sample = load_demo(database)
        for outcome in ("abort", "write", "uncertain"):
            _verify(database, sample["release_id"], outcome)


if __name__ == "__main__":
    main()
