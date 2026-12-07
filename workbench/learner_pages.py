from editions.snapshots import require_released_candidate
from feedback.reasons import format_fit_reason
from practice import blind
from practice.answers import InvalidAnswer, read_answer_result, submit_answer
from practice.blind import BlindConflict, BlindFormatError
from practice.deliveries import delivery_label, delivery_verdict
from practice.hints import UnknownHint, receive_hint
from practice.records import (
    BLIND_RETAKE_MODE,
    ORIGINAL_ATTEMPT,
    RETAKE_ATTEMPT,
    UnknownPractice,
    get_blind_attempt,
    list_hint_receipts,
    require_session,
    retake_is_open,
)
from specimens.fit_rules import FitClass
from workbench.navigation import (
    PageResponse,
    definition_list,
    error_page,
    escape_text,
    form_action,
    render_hint_history,
    render_page,
)


def _answer_section(session, result):
    if result is not None:
        return '<section class="receipt"><h2>首次判定</h2>' + definition_list((
            ('specimen-id', '实际试件', session.specimen_id),
            ('first-answer', '首次实答', result.answer.choice.label),
            ('correct', '判定', '正确' if result.decision.correct else '错误'),
            ('expected-fit', '标准分类', result.decision.expected.label),
            ('revision-id', '原测量修订', result.reason.revision_id),
            ('fit-reason', '计算判据', format_fit_reason(result.reason)),
        )) + '</section>'
    options = ''.join(f'<label class="choice"><input type="radio" name="choice" value="{fit.value}" required> '
                      f'{escape_text(fit.label)}</label>' for fit in FitClass)
    return ('<section><h2>首次作答</h2><p id="answer-state">待答</p>'
            f'<form method="post" action="{form_action("practice", session.id, "answer")}">'
            f'<fieldset><legend>判断接合间隙</legend>{options}</fieldset><button>提交首次分类</button>'
            '</form></section>')


def _card_section(session, cards):
    action = form_action('practice', session.id, 'hint')
    forms = ''.join(
        f'<form method="post" action="{action}"><input type="hidden" name="card_id" '
        f'value="{escape_text(card.id)}"><button>{escape_text(card.label)}</button></form>' for card in cards
    )
    return f'<section><h2>领取事实提示</h2><div class="card-actions">{forms}</div></section>'


def render_practice_page(session, cards, history, answer, *, hint=None, error=None, status=200):
    result = ''
    if hint is not None:
        result = (f'<p class="receipt" role="status"><strong>本次实发</strong> '
                  f'<output id="hint-text" data-value="{hint.card.value}">{escape_text(hint.receipt.text)}</output></p>')
    notice = f'<p role="alert" class="notice">{escape_text(error)}</p>' if error else ''
    return render_page(f'辨识练习 {session.id}', (
        definition_list((('practice-id', '练习号', session.id), ('release-id', '题版号', session.release_id)))
        + notice + result + _card_section(session, cards)
        + render_hint_history((receipt.card_id, receipt.text) for receipt in history)
        + _answer_section(session, answer)
    ), status, teacher=False)


def _choice_options(selected=None):
    return ''.join(
        f'<label class="choice"><input type="radio" name="choice" value="{fit.value}" required'
        f'{(" checked" if selected is fit else "")}> {escape_text(fit.label)}</label>'
        for fit in FitClass
    )


def _blind_answer_form(session, attempt, *, answered):
    action = form_action('practice', session.id, 'answer')
    if answered:
        return (
            f'<section><h2>答次 {attempt}</h2>'
            f'<p id="attempt-{attempt}-state">已交卷，等待显式领取判据。</p>'
            f'<form method="post" action="{action}">'
            f'<input type="hidden" name="attempt" value="{attempt}">'
            '<fieldset><legend>判断接合间隙</legend>'
            f'{_choice_options()}</fieldset><button>复领本答次回执</button></form></section>'
        )
    title = '原答次作答' if attempt == ORIGINAL_ATTEMPT else '盲补答作答'
    button = '提交原答次分类' if attempt == ORIGINAL_ATTEMPT else '提交补答分类'
    return (
        f'<section><h2>{title}</h2><p id="attempt-{attempt}-state">待答</p>'
        f'<form method="post" action="{action}">'
        f'<input type="hidden" name="attempt" value="{attempt}">'
        f'<fieldset><legend>判断接合间隙</legend>{_choice_options()}</fieldset>'
        f'<button>{button}</button></form></section>'
    )


def _blind_grade_form(session, attempt):
    action = form_action('practice', session.id, 'grade')
    return (
        f'<form method="post" action="{action}"><input type="hidden" name="attempt" value="{attempt}">'
        f'<button>领取答次 {attempt} 判据</button></form>'
    )


def _blind_attempt_sections(connection, session):
    sections = []
    for attempt in (ORIGINAL_ATTEMPT, RETAKE_ATTEMPT):
        if attempt == RETAKE_ATTEMPT and not retake_is_open(connection, session.id):
            continue
        record = get_blind_attempt(connection, session.id, attempt)
        heading = '原答次' if attempt == ORIGINAL_ATTEMPT else '补答次'
        if record is None:
            sections.append(_blind_answer_form(session, attempt, answered=False))
            continue
        verdict = delivery_verdict(connection, session.id, attempt)
        sections.append(
            f'<section class="receipt"><h2>{heading}回执</h2>'
            + definition_list((
                ('practice-id', '练习号', session.id),
                (f'attempt-{attempt}', '答次', attempt),
                (f'attempt-{attempt}-answer', '实交分类', record.choice.label),
                (f'attempt-{attempt}-delivery', '判据交付', delivery_label(verdict)),
            ))
            + _blind_grade_form(session, attempt) + '</section>'
        )
    return ''.join(sections)


def render_blind_practice_page(connection, session, cards, history, *, hint=None, receipt=None,
                               error=None, status=200):
    result = ''
    if hint is not None:
        result = (f'<p class="receipt" role="status"><strong>本次实发</strong> '
                  f'<output id="hint-text" data-value="{hint.card.value}">{escape_text(hint.receipt.text)}</output></p>')
    if receipt is not None:
        result += (
            f'<p class="receipt" role="status"><strong>答次回执</strong> '
            f'练习号 <output id="practice-id">{receipt.session.id}</output> · '
            f'答次 <output id="receipt-attempt">{receipt.attempt}</output> · '
            f'实交分类 <output id="receipt-answer">{escape_text(receipt.attempt_record.choice.label)}</output></p>'
        )
    notice = f'<p role="alert" class="notice">{escape_text(error)}</p>' if error else ''
    return render_page(f'盲补答练习 {session.id}', (
        definition_list((
            ('practice-id', '练习号', session.id), ('release-id', '题版号', session.release_id),
            ('practice-mode', '练习模式', '盲补答'),
        ))
        + notice + result + _card_section(session, cards)
        + render_hint_history((item.card_id, item.text) for item in history)
        + _blind_attempt_sections(connection, session)
    ), status, teacher=False)


def _current_blind_page(connection, session, *, hint=None, receipt=None, error=None, status=200):
    _, candidate = require_released_candidate(connection, session.release_id, session.specimen_id)
    history = hint.history if hint is not None else list_hint_receipts(connection, session.id)
    return render_blind_practice_page(
        connection, session, candidate.cards, history, hint=hint, receipt=receipt, error=error, status=status,
    )


def _current_page(connection, session, *, hint=None, answer=None, error=None, status=200):
    _, candidate = require_released_candidate(connection, session.release_id, session.specimen_id)
    history = hint.history if hint is not None else list_hint_receipts(connection, session.id)
    if answer is None:
        answer = read_answer_result(connection, session)
    return render_practice_page(session, candidate.cards, history, answer, hint=hint, error=error, status=status)


def show_practice(connection, practice_id):
    try:
        session = require_session(connection, practice_id)
    except UnknownPractice as error:
        return error_page(404, error, teacher=False)
    if session.mode == BLIND_RETAKE_MODE:
        return _current_blind_page(connection, session)
    return _current_page(connection, session)


def submit_hint_form(connection, practice_id, form):
    try:
        hint = receive_hint(connection, practice_id, form.get('card_id', ''))
    except (UnknownPractice, UnknownHint) as error:
        return error_page(404, error, teacher=False)
    session = hint.session
    if session.mode == BLIND_RETAKE_MODE:
        return _current_blind_page(connection, session, hint=hint)
    return _current_page(connection, session, hint=hint)


def submit_answer_form(connection, practice_id, form):
    try:
        session = require_session(connection, practice_id)
    except UnknownPractice as error:
        return error_page(404, error, teacher=False)
    if session.mode == BLIND_RETAKE_MODE:
        try:
            receipt = blind.submit_blind_answer(
                connection, practice_id, form.get('attempt', ''), form.get('choice', ''),
            )
        except BlindFormatError as error:
            return _current_blind_page(connection, session, error=error, status=422)
        except BlindConflict as error:
            return _current_blind_page(connection, session, error=error, status=409)
        return _current_blind_page(connection, session, receipt=receipt)
    try:
        answer = submit_answer(connection, practice_id, form.get('choice', ''))
    except InvalidAnswer as error:
        return _current_page(connection, require_session(connection, practice_id), error=error, status=422)
    return _current_page(connection, answer.session, answer=answer)


def _render_grade_page(grade):
    record = grade.attempt_record
    heading = '原答次判据' if grade.attempt == ORIGINAL_ATTEMPT else '补答次判据'
    return render_page(f'答次 {grade.attempt} 判据', (
        '<section class="receipt"><h2>' + heading + '</h2>' + definition_list((
            ('practice-id', '练习号', grade.session.id),
            (f'attempt-{grade.attempt}', '答次', grade.attempt),
            (f'attempt-{grade.attempt}-answer', '实交分类', record.choice.label),
            ('correct', '判定', '正确' if record.correct else '错误'),
            ('expected-fit', '标准分类', record.expected.label),
            ('revision-id', '原测量修订', grade.reason.revision_id),
            ('fit-reason', '计算判据', format_fit_reason(grade.reason)),
        )) + f'<p><a href="{form_action("practice", grade.session.id)}">返回学员页</a></p></section>'
    ), teacher=False)


def submit_grade_form(connection, practice_id, form):
    try:
        session = require_session(connection, practice_id)
    except UnknownPractice as error:
        return error_page(404, error, teacher=False)
    try:
        grade, delivery_id = blind.claim_blind_grade(connection, practice_id, form.get('attempt', ''))
    except UnknownPractice as error:
        return error_page(404, error, teacher=False)
    except BlindFormatError as error:
        return _current_blind_page(connection, session, error=error, status=422)
    except BlindConflict as error:
        return _current_blind_page(connection, session, error=error, status=409)
    page = _render_grade_page(grade)
    return PageResponse(page.status, page.body, page.content_type, delivery_id=delivery_id)
