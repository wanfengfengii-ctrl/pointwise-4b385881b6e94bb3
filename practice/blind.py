from dataclasses import dataclass

from editions.snapshots import require_released_candidate
from feedback.grading import grade_answer
from feedback.reasons import FitReason, build_fit_reason
from practice import deliveries
from practice.records import (
    BLIND_RETAKE_MODE,
    ORIGINAL_ATTEMPT,
    RETAKE_ATTEMPT,
    BlindAttemptRecord,
    PracticeSession,
    get_blind_attempt,
    get_retake,
    insert_blind_attempt,
    open_retake,
    require_session,
    retake_is_open,
)
from specimens.fit_rules import FitClass


class BlindFormatError(ValueError):
    """表单字段缺失或格式错误，对应 422。"""


class BlindConflict(RuntimeError):
    """答次有效但没有办理资格，对应 409。"""


@dataclass(frozen=True)
class BlindAnswerReceipt:
    session: PracticeSession
    attempt: int
    attempt_record: BlindAttemptRecord
    replayed: bool


@dataclass(frozen=True)
class BlindGrade:
    session: PracticeSession
    attempt: int
    attempt_record: BlindAttemptRecord
    reason: FitReason


def parse_attempt(raw, *, required_attempt=None):
    text = (raw or '').strip()
    if not text:
        raise BlindFormatError('请填写答次。')
    if not text.isascii() or not text.isdecimal():
        raise BlindFormatError('答次须为 1 或 2 的整数。')
    attempt = int(text)
    if attempt not in (ORIGINAL_ATTEMPT, RETAKE_ATTEMPT):
        raise BlindFormatError('答次只允许 1 或 2。')
    if required_attempt is not None and attempt != required_attempt:
        raise BlindFormatError(f'该表单只受理答次 {required_attempt}。')
    return attempt


def require_blind_session(connection, practice_id):
    session = require_session(connection, practice_id)
    if session.mode != BLIND_RETAKE_MODE:
        raise BlindConflict('该练习不是盲补答练习。')
    return session


def _retake_open(connection, session):
    return retake_is_open(connection, session.id)


def submit_blind_answer(connection, practice_id, raw_attempt, raw_choice):
    session = require_blind_session(connection, practice_id)
    # 字段格式（422）先于资格冲突（409）裁决。
    attempt = parse_attempt(raw_attempt)
    try:
        choice = FitClass((raw_choice or '').strip())
    except ValueError as error:
        raise BlindFormatError('请选择低于区间、区间内或高于区间。') from error
    retake_open = _retake_open(connection, session)
    if attempt == RETAKE_ATTEMPT and not retake_open:
        raise BlindConflict('补答尚未开放，答次 2 暂不能作答。')
    if attempt == ORIGINAL_ATTEMPT and retake_open:
        raise BlindConflict('补答开放后，原答次不再接受新作答。')
    existing = get_blind_attempt(connection, session.id, attempt)
    if existing is not None:
        # 每答次只认一次作答：同答案重交复领原回执，换答案拒绝。
        if existing.choice is not choice:
            raise BlindConflict(f'答次 {attempt} 已固定实答，不能改报另一答案。')
        return BlindAnswerReceipt(session, attempt, existing, True)
    release, candidate = require_released_candidate(connection, session.release_id, session.specimen_id)
    decision = grade_answer(release, candidate, choice)
    record = insert_blind_attempt(connection, session, attempt, choice, decision)
    return BlindAnswerReceipt(session, attempt, record, False)


def claim_blind_grade(connection, practice_id, raw_attempt):
    session = require_blind_session(connection, practice_id)
    attempt = parse_attempt(raw_attempt)
    retake_open = _retake_open(connection, session)
    if attempt == RETAKE_ATTEMPT and not retake_open:
        raise BlindConflict('补答尚未开放，答次 2 暂不能领取判据。')
    if attempt == ORIGINAL_ATTEMPT and retake_open:
        raise BlindConflict('补答已开放，原答次判据不再发出。')
    record = get_blind_attempt(connection, session.id, attempt)
    if record is None:
        raise BlindConflict(f'答次 {attempt} 尚未作答，没有可领取的判据。')
    if deliveries.has_pending_delivery(connection, session.id, attempt):
        raise BlindConflict(f'答次 {attempt} 的判据领取仍在待核，请等本次写出有结论后再领取。')
    delivery = deliveries.begin_delivery(connection, session.id, attempt)
    _, candidate = require_released_candidate(connection, session.release_id, session.specimen_id)
    reason = build_fit_reason(candidate)
    return BlindGrade(session, attempt, record, reason), delivery.id


def request_retake(connection, practice_id, raw_attempt):
    session = require_blind_session(connection, practice_id)
    attempt = parse_attempt(raw_attempt, required_attempt=ORIGINAL_ATTEMPT)
    if get_retake(connection, session.id) is not None:
        raise BlindConflict('本场练习的盲补答已经开放，每场只可补答一次。')
    original = get_blind_attempt(connection, session.id, attempt)
    if original is None:
        raise BlindConflict('原答次尚未作答，不能申请盲补答。')
    # 仅待核、已写出、写出不明挡住补答；正文前已确认断开不挡。
    if deliveries.delivery_blocks_retake(connection, session.id, attempt):
        verdict = deliveries.delivery_verdict(connection, session.id, attempt)
        raise BlindConflict(f'原答次判据交付裁决为「{deliveries.delivery_label(verdict)}」，不能开放补答。')
    return open_retake(connection, session.id)
