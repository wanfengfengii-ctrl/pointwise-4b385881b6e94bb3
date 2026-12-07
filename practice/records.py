from dataclasses import dataclass

from specimens.fit_rules import FitClass

NORMAL_MODE = 'normal'
BLIND_RETAKE_MODE = 'blind-retake'
PRACTICE_MODES = frozenset((NORMAL_MODE, BLIND_RETAKE_MODE))

ORIGINAL_ATTEMPT = 1
RETAKE_ATTEMPT = 2


class UnknownPractice(LookupError):
    pass


@dataclass(frozen=True)
class PracticeSession:
    id: int
    release_id: int
    specimen_id: str
    mode: str = NORMAL_MODE


@dataclass(frozen=True)
class HintReceipt:
    id: int
    practice_id: int
    card_id: str
    text: str


@dataclass(frozen=True)
class FirstAnswer:
    practice_id: int
    choice: FitClass


@dataclass(frozen=True)
class BlindAttemptRecord:
    practice_id: int
    attempt: int
    choice: FitClass
    release_id: int
    revision_id: int
    expected: FitClass
    correct: bool


@dataclass(frozen=True)
class RetakeRecord:
    practice_id: int
    opened: bool


@dataclass(frozen=True)
class DeliveryRecord:
    id: int
    practice_id: int
    attempt: int
    status: str


def create_practice_schema(connection):
    connection.execute('''
        CREATE TABLE IF NOT EXISTS practice_sessions (
            id INTEGER PRIMARY KEY,
            release_id INTEGER NOT NULL REFERENCES releases(id),
            specimen_id TEXT NOT NULL REFERENCES specimens(id)
        )
    ''')
    columns = {row['name'] for row in connection.execute('PRAGMA table_info(practice_sessions)')}
    if 'mode' not in columns:
        connection.execute(f"ALTER TABLE practice_sessions ADD COLUMN mode TEXT NOT NULL DEFAULT '{NORMAL_MODE}'")
    connection.execute('''
        CREATE TABLE IF NOT EXISTS hint_receipts (
            id INTEGER PRIMARY KEY,
            practice_id INTEGER NOT NULL REFERENCES practice_sessions(id),
            card_id TEXT NOT NULL,
            text TEXT NOT NULL
        )
    ''')
    connection.execute('''
        CREATE INDEX IF NOT EXISTS hint_receipt_order ON hint_receipts (practice_id, id)
    ''')
    connection.execute('''
        CREATE TABLE IF NOT EXISTS first_answers (
            practice_id INTEGER PRIMARY KEY REFERENCES practice_sessions(id),
            choice TEXT NOT NULL
        )
    ''')
    connection.execute('''
        CREATE TABLE IF NOT EXISTS blind_attempts (
            practice_id INTEGER NOT NULL REFERENCES practice_sessions(id),
            attempt INTEGER NOT NULL CHECK (attempt IN (1, 2)),
            choice TEXT NOT NULL,
            release_id INTEGER NOT NULL REFERENCES releases(id),
            revision_id INTEGER NOT NULL REFERENCES measurement_revisions(id),
            expected TEXT NOT NULL,
            correct INTEGER NOT NULL CHECK (correct IN (0, 1)),
            PRIMARY KEY (practice_id, attempt)
        )
    ''')
    connection.execute('''
        CREATE TABLE IF NOT EXISTS blind_retakes (
            practice_id INTEGER PRIMARY KEY REFERENCES practice_sessions(id),
            opened INTEGER NOT NULL CHECK (opened IN (0, 1))
        )
    ''')
    connection.execute('''
        CREATE TABLE IF NOT EXISTS grade_deliveries (
            id INTEGER PRIMARY KEY,
            practice_id INTEGER NOT NULL REFERENCES practice_sessions(id),
            attempt INTEGER NOT NULL CHECK (attempt IN (1, 2)),
            status TEXT NOT NULL CHECK (status IN ('pending', 'written', 'aborted', 'uncertain'))
        )
    ''')
    connection.execute('''
        CREATE INDEX IF NOT EXISTS grade_delivery_order
        ON grade_deliveries (practice_id, attempt, id)
    ''')


def insert_session(connection, release_id, specimen_id, mode=NORMAL_MODE):
    cursor = connection.execute('''
        INSERT INTO practice_sessions (release_id, specimen_id, mode) VALUES (?, ?, ?)
    ''', (release_id, specimen_id, mode))
    return PracticeSession(cursor.lastrowid, release_id, specimen_id, mode)


def get_session(connection, practice_id):
    row = connection.execute('SELECT * FROM practice_sessions WHERE id = ?', (practice_id,)).fetchone()
    if row is None:
        return None
    keys = row.keys()
    mode = row['mode'] if 'mode' in keys else NORMAL_MODE
    return PracticeSession(row['id'], row['release_id'], row['specimen_id'], mode)


def require_session(connection, practice_id):
    session = get_session(connection, practice_id)
    if session is None:
        raise UnknownPractice('找不到该练习。')
    return session


def append_hint_receipt(connection, practice_id, card_id, text):
    cursor = connection.execute('''
        INSERT INTO hint_receipts (practice_id, card_id, text) VALUES (?, ?, ?)
    ''', (practice_id, card_id, text))
    return HintReceipt(cursor.lastrowid, practice_id, card_id, text)


def list_hint_receipts(connection, practice_id):
    rows = connection.execute('''
        SELECT * FROM hint_receipts WHERE practice_id = ? ORDER BY id
    ''', (practice_id,))
    return tuple(HintReceipt(row['id'], row['practice_id'], row['card_id'], row['text']) for row in rows)


def insert_first_answer(connection, practice_id, choice):
    connection.execute('INSERT INTO first_answers (practice_id, choice) VALUES (?, ?)', (practice_id, choice.value))
    return FirstAnswer(practice_id, choice)


def get_first_answer(connection, practice_id):
    row = connection.execute('SELECT choice FROM first_answers WHERE practice_id = ?', (practice_id,)).fetchone()
    return FirstAnswer(practice_id, FitClass(row['choice'])) if row else None


def insert_blind_attempt(connection, session, attempt, choice, decision):
    connection.execute('''
        INSERT INTO blind_attempts (practice_id, attempt, choice, release_id, revision_id, expected, correct)
        VALUES (?, ?, ?, ?, ?, ?, ?)
    ''', (
        session.id, attempt, choice.value, decision.release_id, decision.revision_id,
        decision.expected.value, int(decision.correct),
    ))
    return BlindAttemptRecord(
        session.id, attempt, choice, decision.release_id, decision.revision_id,
        decision.expected, decision.correct,
    )


def get_blind_attempt(connection, practice_id, attempt):
    row = connection.execute('''
        SELECT * FROM blind_attempts WHERE practice_id = ? AND attempt = ?
    ''', (practice_id, attempt)).fetchone()
    if row is None:
        return None
    return BlindAttemptRecord(
        row['practice_id'], row['attempt'], FitClass(row['choice']), row['release_id'],
        row['revision_id'], FitClass(row['expected']), bool(row['correct']),
    )


def list_blind_attempts(connection, practice_id):
    rows = connection.execute('''
        SELECT * FROM blind_attempts WHERE practice_id = ? ORDER BY attempt
    ''', (practice_id,))
    return tuple(
        BlindAttemptRecord(
            row['practice_id'], row['attempt'], FitClass(row['choice']), row['release_id'],
            row['revision_id'], FitClass(row['expected']), bool(row['correct']),
        )
        for row in rows
    )


def retake_is_open(connection, practice_id):
    row = connection.execute('SELECT opened FROM blind_retakes WHERE practice_id = ?', (practice_id,)).fetchone()
    return row is not None and bool(row['opened'])


def open_retake(connection, practice_id):
    connection.execute('INSERT INTO blind_retakes (practice_id, opened) VALUES (?, 1)', (practice_id,))
    return RetakeRecord(practice_id, True)


def get_retake(connection, practice_id):
    row = connection.execute('SELECT opened FROM blind_retakes WHERE practice_id = ?', (practice_id,)).fetchone()
    return RetakeRecord(practice_id, bool(row['opened'])) if row else None


def insert_delivery(connection, practice_id, attempt, status):
    cursor = connection.execute('''
        INSERT INTO grade_deliveries (practice_id, attempt, status) VALUES (?, ?, ?)
    ''', (practice_id, attempt, status))
    return DeliveryRecord(cursor.lastrowid, practice_id, attempt, status)


def list_deliveries(connection, practice_id, attempt):
    rows = connection.execute('''
        SELECT * FROM grade_deliveries WHERE practice_id = ? AND attempt = ? ORDER BY id
    ''', (practice_id, attempt))
    return tuple(DeliveryRecord(row['id'], row['practice_id'], row['attempt'], row['status']) for row in rows)


def update_delivery_status(connection, delivery_id, status):
    connection.execute('UPDATE grade_deliveries SET status = ? WHERE id = ?', (status, delivery_id))
