from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from http.client import HTTPConnection, IncompleteRead, RemoteDisconnected
from threading import Thread
from time import monotonic, sleep
from urllib.parse import urlencode

from http_delivery_fixture import ResponseGate, install_gate
from practice.deliveries import ABORTED, UNCERTAIN, WRITTEN, delivery_verdict
from tests.support import Browser, Page, WorkbenchTestCase, require_status
from workbench.application import build_server

_TIMEOUT = 8
_TERMINAL_VERDICTS = frozenset((WRITTEN, ABORTED, UNCERTAIN))


def wait_for_verdict(site, practice, attempt):
    """判据裁决在正文写出之后才落库，测试须等到终态再断言。"""
    deadline = monotonic() + _TIMEOUT
    while True:
        with site.connect() as connection:
            verdict = delivery_verdict(connection, practice, attempt)
        if verdict in _TERMINAL_VERDICTS:
            return verdict
        if monotonic() >= deadline:
            raise AssertionError(f'答次 {attempt} 的判据裁决未在 {_TIMEOUT} 秒内到达终态：{verdict}')
        sleep(0.02)


def _collect(port, target, fields):
    with closing(HTTPConnection('127.0.0.1', port, timeout=_TIMEOUT + 2)) as client:
        client.request('POST', target, urlencode(fields), {
            'Content-Type': 'application/x-www-form-urlencoded',
        })
        try:
            with client.getresponse() as response:
                try:
                    return ('complete', response.status, response.read())
                except IncompleteRead as error:
                    return ('truncated', response.status, error.partial)
        except RemoteDisconnected:
            return ('no-response', None, b'')


class TestBlindRetake(WorkbenchTestCase):
    def setUp(self):
        super().setUp()
        self.release, self.revisions = self.site.prepare_pair()

    def open_blind(self, specimen_id='A'):
        form = self.browser.get(f'/practice?release_id={self.release}').form('/practice')
        response = self.browser.submit(form, release_id=self.release, specimen_id=specimen_id,
                                       **{'mode': 'blind-retake'})
        require_status(response, 201)
        self.assertEqual(response.value('practice-mode'), '盲补答')
        return int(response.value('practice-id'))

    def learner(self, practice):
        return require_status(self.browser.get(f'/practice/{practice}'), 200)

    def answer(self, practice, attempt, choice, *, expected=200):
        page = self.browser.request(f'/practice/{practice}/answer', {'attempt': str(attempt), 'choice': choice})
        require_status(page, expected)
        return page

    def grade(self, practice, attempt, *, expected=200):
        page = self.browser.request(f'/practice/{practice}/grade', {'attempt': str(attempt)})
        require_status(page, expected)
        return page

    def retake(self, practice, *, attempt=1, expected=201):
        page = self.browser.request(f'/reviews/{practice}/retake', {'attempt': str(attempt)})
        require_status(page, expected)
        return page

    def test_open_with_mode_and_blank_receipt(self):
        practice = self.open_blind()
        page = self.learner(practice)
        self.assertEqual(page.value('practice-mode'), '盲补答')
        self.assertIn(f'/practice/{practice}/answer', [form.action for form in page.markup.forms])
        # 未作答前没有任何判定、标准分类或判据。
        for secret in ('id="correct"', 'id="expected-fit"', 'id="fit-reason"'):
            self.assertNotIn(secret, page.body)
        receipt = self.answer(practice, 1, 'above')
        self.assertEqual(receipt.value('receipt-attempt'), '1')
        self.assertEqual(receipt.value('receipt-answer'), '高于区间')
        for secret in ('id="correct"', 'id="expected-fit"', 'id="fit-reason"'):
            self.assertNotIn(secret, receipt.body)
        # 刷新与领卡也不揭晓。
        refreshed = self.learner(practice)
        self.assertEqual(refreshed.value('attempt-1-answer'), '高于区间')
        self.assertEqual(refreshed.value('attempt-1-delivery'), '未领取')
        self.assertNotIn('id="correct"', refreshed.body)
        hint = self.browser.request(f'/practice/{practice}/hint', {'card_id': 'gap'})
        self.assertEqual(hint.status, 200)
        self.assertEqual(hint.value('hint-text'), '间隙为 2 毫米')
        self.assertNotIn('id="correct"', hint.body)

    def test_invalid_mode_rejected_without_session(self):
        form = self.browser.get(f'/practice?release_id={self.release}').form('/practice')
        rejected = self.browser.submit(form, release_id=self.release, specimen_id='A', **{'mode': 'open-book'})
        self.assertEqual(rejected.status, 422)
        self.assertEqual(self.site.scalar('SELECT COUNT(*) FROM practice_sessions'), 0)

    def test_one_answer_per_attempt_replay_and_switch(self):
        practice = self.open_blind()
        first = self.answer(practice, 1, 'above')
        self.assertEqual(first.value('receipt-answer'), '高于区间')
        # 同答次同答案重交只复领原回执。
        replay = self.answer(practice, 1, 'above')
        self.assertEqual(replay.value('receipt-attempt'), '1')
        self.assertEqual(replay.value('receipt-answer'), '高于区间')
        self.assertEqual(self.site.scalar('SELECT COUNT(*) FROM blind_attempts'), 1)
        # 同答次改报另一答案返回 409。
        switched = self.answer(practice, 1, 'within', expected=409)
        self.assertIn('已固定实答', switched.text)
        self.assertEqual(self.site.scalar('SELECT choice FROM blind_attempts'), 'above')

    def test_format_errors_are_422(self):
        practice = self.open_blind()
        for bad_attempt in ('', '0', '3', 'one'):
            page = self.browser.request(f'/practice/{practice}/answer',
                                        {'attempt': bad_attempt, 'choice': 'within'})
            self.assertEqual(page.status, 422, bad_attempt)
        bad_choice = self.answer(practice, 1, 'sideways', expected=422)
        self.assertIn('请选择', bad_choice.text)
        self.assertEqual(self.site.scalar('SELECT COUNT(*) FROM blind_attempts'), 0)
        # 答次 2 格式有效但尚未开放，按资格冲突 409 处理。
        not_open = self.grade(practice, 2, expected=409)
        self.assertIn('补答尚未开放', not_open.text)
        bad_retake = self.retake(practice, attempt=2, expected=422)
        self.assertEqual(bad_retake.status, 422)

    def test_unknown_practice_404(self):
        self.open_blind()
        for method_path, fields in (
            ('/practice/90001/answer', {'attempt': '1', 'choice': 'within'}),
            ('/practice/90001/grade', {'attempt': '1'}),
            ('/reviews/90001/retake', {'attempt': '1'}),
        ):
            self.assertEqual(self.browser.request(method_path, fields).status, 404)
        self.assertEqual(self.browser.get('/practice/90001').status, 404)
        self.assertEqual(self.browser.get('/reviews/90001').status, 404)

    def test_retake_conflicts_before_answer(self):
        practice = self.open_blind()
        page = self.retake(practice, expected=409)
        self.assertIn('原答次尚未作答', page.text)
        self.assertEqual(self.site.scalar('SELECT COUNT(*) FROM blind_retakes'), 0)

    def test_full_blind_retake_flow_and_explicit_grade(self):
        practice = self.open_blind()
        self.answer(practice, 1, 'above')
        # 未开放答次 2 不能作答。
        blocked = self.answer(practice, 2, 'within', expected=409)
        self.assertIn('补答尚未开放', blocked.text)
        # 判据未写出，教师可申请补答。
        opened = self.retake(practice)
        self.assertEqual(opened.status, 201)
        self.assertIn('补答已开放', opened.text)
        # 每场只可补答一次。
        again = self.retake(practice, expected=409)
        self.assertIn('已经开放', again.text)
        # 开放后原答次不再接受新答，也不发判据。
        old_answer = self.answer(practice, 1, 'within', expected=409)
        self.assertIn('原答次不再接受', old_answer.text)
        old_grade = self.grade(practice, 1, expected=409)
        self.assertIn('原答次判据不再发出', old_grade.text)
        # 新请求不能发旧判据：同答次 1 的任何领取都被挡。
        self.assertEqual(self.browser.request(f'/practice/{practice}/grade',
                                              {'attempt': '1'}).status, 409)
        # 学员用答次 2 补答。
        retake_receipt = self.answer(practice, 2, 'within')
        self.assertEqual(retake_receipt.value('receipt-attempt'), '2')
        self.assertEqual(retake_receipt.value('receipt-answer'), '区间内')
        self.assertNotIn('id="correct"', retake_receipt.body)
        # 显式领取才看到判定、标准分类和判据。
        grade_page = self.grade(practice, 2)
        self.assertEqual(grade_page.value('correct'), '正确')
        self.assertEqual(grade_page.value('expected-fit'), '区间内')
        self.assertEqual(grade_page.value(f'attempt-2-answer'), '区间内')
        self.assertIn('内宽 12 毫米 − 插片宽 10 毫米 = 间隙 2 毫米', grade_page.value('fit-reason'))
        self.assertIn('间隙等于上界', grade_page.value('fit-reason'))
        self.assertEqual(grade_page.value('revision-id'), str(self.revisions['A']))
        self.assertEqual(wait_for_verdict(self.site, practice, 2), WRITTEN)
        with self.site.connect() as connection:
            self.assertIsNone(delivery_verdict(connection, practice, 1))

    def test_retake_blocked_once_grade_written(self):
        practice = self.open_blind()
        self.answer(practice, 1, 'above')
        grade_page = self.grade(practice, 1)
        self.assertEqual(grade_page.value('correct'), '错误')
        self.assertEqual(grade_page.value('expected-fit'), '区间内')
        self.assertEqual(wait_for_verdict(self.site, practice, 1), WRITTEN)
        rejected = self.retake(practice, expected=409)
        self.assertIn('已写出', rejected.text)
        with self.site.connect() as connection:
            self.assertEqual(delivery_verdict(connection, practice, 1), WRITTEN)

    def test_grade_conflicts_when_attempt_missing_or_not_open(self):
        practice = self.open_blind()
        missing = self.grade(practice, 1, expected=409)
        self.assertIn('尚未作答', missing.text)
        self.answer(practice, 1, 'within')
        not_open = self.grade(practice, 2, expected=409)
        self.assertIn('补答尚未开放', not_open.text)

    def test_review_keeps_both_attempts_and_delivery_verdicts(self):
        practice = self.open_blind()
        self.answer(practice, 1, 'above')
        self.retake(practice)
        self.answer(practice, 2, 'within')
        self.grade(practice, 2)
        self.assertEqual(wait_for_verdict(self.site, practice, 2), WRITTEN)
        review = require_status(self.browser.get(f'/reviews/{practice}'), 200)
        self.assertEqual(review.value('attempt-1-answer'), '高于区间')
        self.assertEqual(review.value('attempt-1-correct'), '错误')
        self.assertEqual(review.value('attempt-1-delivery'), '未领取')
        self.assertEqual(review.value('attempt-2-answer'), '区间内')
        self.assertEqual(review.value('attempt-2-correct'), '正确')
        self.assertEqual(review.value('attempt-2-delivery'), '已写出')
        self.assertIn('间隙等于上界', review.value('attempt-2-reason'))
        # 重开后仍可按原练习号查阅。
        self.site.restart()
        reopened = require_status(self.browser.get(f'/reviews/{practice}'), 200)
        self.assertEqual(reopened.body, review.body)

    def test_normal_practice_unchanged(self):
        practice = self.site.open(self.release, 'A')
        page = self.site.answer(practice, 'within')
        self.assertEqual(page.value('correct'), '正确')
        self.assertIn('id="fit-reason"', page.body)
        # 普通练习不办理盲补答，也没有 grade 路由。
        retake = self.browser.request(f'/reviews/{practice}/retake', {'attempt': '1'})
        self.assertEqual(retake.status, 409)
        grade = self.browser.request(f'/practice/{practice}/grade', {'attempt': '1'})
        self.assertEqual(grade.status, 409)
        blind_answer = self.browser.request(f'/practice/{practice}/answer',
                                            {'attempt': '1', 'choice': 'within'})
        # 普通作答忽略多余字段，仍按首答读回。
        self.assertEqual(blind_answer.status, 200)
        self.assertEqual(blind_answer.value('first-answer'), '区间内')
        review = self.site.review(practice)
        self.assertEqual(review.value('correct'), '正确')


class TestBlindDeliveryTransport(WorkbenchTestCase):
    def setUp(self):
        super().setUp()
        self.release, self.revisions = self.site.prepare_pair()

    def _blind_practice(self):
        # 先用进程内调度把作答落库，再由带夹具的服务器处理领取请求。
        with self.site.connect() as connection:
            from workbench.application import dispatch_request
            opened = dispatch_request(connection, 'POST', '/practice', {
                'release_id': str(self.release), 'specimen_id': 'A', 'mode': 'blind-retake',
            })
            practice = int(Page(opened.status, opened.body).value('practice-id'))
            dispatch_request(connection, 'POST', f'/practice/{practice}/answer',
                             {'attempt': '1', 'choice': 'above'})
        return practice

    def _serve_gated(self, practice, outcome):
        server = build_server(self.site.database, port=0)
        target = f'/practice/{practice}/grade'
        gate = ResponseGate(target, outcome)
        install_gate(server, gate)
        worker = Thread(target=server.serve_forever, kwargs={'poll_interval': 0.05}, daemon=True)
        worker.start()
        return server, worker, gate, target

    def _verdict(self, practice, attempt=1):
        with self.site.connect() as connection:
            return delivery_verdict(connection, practice, attempt)

    def grade(self, practice, attempt, *, expected=200):
        page = self.browser.request(f'/practice/{practice}/grade', {'attempt': str(attempt)})
        require_status(page, expected)
        return page

    def test_abort_before_body_allows_retake_after_confirmation(self):
        practice = self._blind_practice()
        server, worker, gate, target = self._serve_gated(practice, 'abort')
        try:
            with ThreadPoolExecutor(max_workers=1) as callers:
                pending = callers.submit(_collect, server.server_port, target, {'attempt': '1'})
                self.assertTrue(gate.ready.wait(_TIMEOUT))
                # 在途领取时教师看到待核，补答被 409 挡住。
                review = Browser(server.server_port).get(f'/reviews/{practice}')
                self.assertEqual(review.value('attempt-1-delivery'), '待核')
                waiting = Browser(server.server_port).request(f'/reviews/{practice}/retake', {'attempt': '1'})
                self.assertEqual(waiting.status, 409)
                self.assertIn('待核', waiting.text)
                gate.resume.set()
                observed, status, body = pending.result(timeout=_TIMEOUT + 2)
            self.assertTrue(gate.finished.wait(_TIMEOUT))
        finally:
            server.shutdown()
            worker.join()
        self.assertEqual((observed, status, gate.body_calls), ('no-response', None, 0))
        self.assertEqual(body, b'')
        # 已确认正文前断开，裁决落为已断开后不挡补答。
        self.assertEqual(wait_for_verdict(self.site, practice, 1), ABORTED)
        opened = self.browser.request(f'/reviews/{practice}/retake', {'attempt': '1'})
        self.assertEqual(opened.status, 201)
        self.assertIn('补答已开放', opened.text)

    def test_written_blocks_retake_as_written(self):
        practice = self._blind_practice()
        server, worker, gate, target = self._serve_gated(practice, 'write')
        try:
            with ThreadPoolExecutor(max_workers=1) as callers:
                pending = callers.submit(_collect, server.server_port, target, {'attempt': '1'})
                self.assertTrue(gate.ready.wait(_TIMEOUT))
                gate.resume.set()
                observed, status, body = pending.result(timeout=_TIMEOUT + 2)
            self.assertTrue(gate.finished.wait(_TIMEOUT))
        finally:
            server.shutdown()
            worker.join()
        self.assertEqual((observed, status), ('complete', 200))
        self.assertIn(b'expected-fit', body)
        self.assertEqual(wait_for_verdict(self.site, practice, 1), WRITTEN)
        rejected = self.browser.request(f'/reviews/{practice}/retake', {'attempt': '1'})
        self.assertEqual(rejected.status, 409)
        self.assertIn('已写出', rejected.text)

    def test_uncertain_blocks_retake_as_unknown_write(self):
        practice = self._blind_practice()
        server, worker, gate, target = self._serve_gated(practice, 'uncertain')
        try:
            with ThreadPoolExecutor(max_workers=1) as callers:
                pending = callers.submit(_collect, server.server_port, target, {'attempt': '1'})
                self.assertTrue(gate.ready.wait(_TIMEOUT))
                gate.resume.set()
                observed, status, body = pending.result(timeout=_TIMEOUT + 2)
            self.assertTrue(gate.finished.wait(_TIMEOUT))
        finally:
            server.shutdown()
            worker.join()
        self.assertEqual((observed, status), ('truncated', 200))
        self.assertTrue(len(body) > 0)
        self.assertEqual(wait_for_verdict(self.site, practice, 1), UNCERTAIN)
        rejected = self.browser.request(f'/reviews/{practice}/retake', {'attempt': '1'})
        self.assertEqual(rejected.status, 409)
        self.assertIn('写出不明', rejected.text)
        # 恢复的旧请求（重新提交同一领取）也不能再把旧判据发给学员：
        # 先重新领取一次成功写出，随后补答仍被已写出挡住。
        grade = self.grade(practice, 1)
        self.assertEqual(grade.status, 200)
        self.assertEqual(wait_for_verdict(self.site, practice, 1), WRITTEN)
        again = self.browser.request(f'/reviews/{practice}/retake', {'attempt': '1'})
        self.assertEqual(again.status, 409)

    def test_recovered_old_request_after_open_cannot_deliver(self):
        practice = self._blind_practice()
        # 第一次领取在正文前断开，教师随后成功开放补答。
        server, worker, gate, target = self._serve_gated(practice, 'abort')
        try:
            with ThreadPoolExecutor(max_workers=1) as callers:
                pending = callers.submit(_collect, server.server_port, target, {'attempt': '1'})
                self.assertTrue(gate.ready.wait(_TIMEOUT))
                gate.resume.set()
                self.assertEqual(pending.result(timeout=_TIMEOUT + 2)[0], 'no-response')
            self.assertTrue(gate.finished.wait(_TIMEOUT))
        finally:
            server.shutdown()
            worker.join()
        self.assertEqual(wait_for_verdict(self.site, practice, 1), ABORTED)
        self.assertEqual(self.browser.request(f'/reviews/{practice}/retake', {'attempt': '1'}).status, 201)
        # 旧浏览器恢复后重发原领取请求，仍看不到旧判据。
        recovered = self.grade(practice, 1, expected=409)
        self.assertIn('原答次判据不再发出', recovered.text)
        self.assertNotIn('id="fit-reason"', recovered.body)
        self.assertEqual(self._verdict(practice), ABORTED)

    def test_pending_delivery_blocks_second_claim_with_409(self):
        practice = self._blind_practice()
        server, worker, gate, target = self._serve_gated(practice, 'write')
        try:
            with ThreadPoolExecutor(max_workers=1) as callers:
                pending = callers.submit(_collect, server.server_port, target, {'attempt': '1'})
                self.assertTrue(gate.ready.wait(_TIMEOUT))
                duplicate = Browser(server.server_port).request(target, {'attempt': '1'})
                self.assertEqual(duplicate.status, 409)
                self.assertIn('待核', duplicate.text)
                self.assertNotIn('id="fit-reason"', duplicate.body)
                with self.site.connect() as connection:
                    pending_rows = connection.execute(
                        "SELECT COUNT(*) FROM grade_deliveries WHERE practice_id = ? AND status = 'pending'",
                        (practice,),
                    ).fetchone()[0]
                self.assertEqual(pending_rows, 1)
                gate.resume.set()
                pending.result(timeout=_TIMEOUT + 2)
            self.assertTrue(gate.finished.wait(_TIMEOUT))
        finally:
            server.shutdown()
            worker.join()
        self.assertEqual(wait_for_verdict(self.site, practice, 1), WRITTEN)
        self.assertEqual(self.site.scalar(
            "SELECT COUNT(*) FROM grade_deliveries WHERE practice_id = ?", practice), 1)

    def test_pending_then_abort_releases_retake(self):
        # RETAKE.md：领取在途时教师看到待核；旧请求在发正文前确认断开后，重试补答成功。
        practice = self._blind_practice()
        server, worker, gate, target = self._serve_gated(practice, 'abort')
        try:
            with ThreadPoolExecutor(max_workers=1) as callers:
                pending = callers.submit(_collect, server.server_port, target, {'attempt': '1'})
                self.assertTrue(gate.ready.wait(_TIMEOUT))
                waiting = Browser(server.server_port).request(f'/reviews/{practice}/retake', {'attempt': '1'})
                self.assertEqual(waiting.status, 409)
                self.assertIn('待核', waiting.text)
                gate.resume.set()
                self.assertEqual(pending.result(timeout=_TIMEOUT + 2)[0], 'no-response')
            self.assertTrue(gate.finished.wait(_TIMEOUT))
        finally:
            server.shutdown()
            worker.join()
        self.assertEqual(wait_for_verdict(self.site, practice, 1), ABORTED)
        opened = self.browser.request(f'/reviews/{practice}/retake', {'attempt': '1'})
        self.assertEqual(opened.status, 201)
        self.assertIn('补答已开放', opened.text)
        # 学员页此时出现答次 2 的作答表单，且仍无任何判据泄露。
        page = require_status(self.browser.get(f'/practice/{practice}'), 200)
        self.assertIn(f'/practice/{practice}/answer', [form.action for form in page.markup.forms])
        self.assertNotIn('id="fit-reason"', page.body)
        self.assertNotIn('id="correct"', page.body)
