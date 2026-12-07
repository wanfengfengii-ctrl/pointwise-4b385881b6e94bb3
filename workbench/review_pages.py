from feedback.reasons import format_fit_reason
from feedback.reviews import UnknownReview, read_blind_review, read_review
from practice import blind
from practice.blind import BlindConflict, BlindFormatError
from practice.records import BLIND_RETAKE_MODE, ORIGINAL_ATTEMPT, get_session
from workbench.navigation import (
    PageResponse,
    definition_list,
    error_page,
    escape_text,
    form_action,
    render_hint_history,
    render_page,
)


def show_review(connection, practice_id):
    try:
        session = get_session(connection, practice_id)
        if session is None:
            raise UnknownReview('找不到该练习的复盘记录。')
    except UnknownReview as error:
        return error_page(404, error)
    if session.mode == BLIND_RETAKE_MODE:
        return show_blind_review(connection, practice_id)
    try:
        record = read_review(connection, practice_id)
    except UnknownReview as error:
        return error_page(404, error)
    return render_review(record)


def render_review(record):
    if record.answer is None:
        judgment = '<section><h2>首次作答</h2><p id="answer-state">待答</p></section>'
    else:
        decision = record.decision
        judgment = '<section class="receipt"><h2>首次作答</h2>' + definition_list((
            ('first-answer', '首次实答', record.answer.choice.label),
            ('correct', '判定', '正确' if decision.correct else '错误'),
            ('expected-fit', '标准分类', decision.expected.label),
            ('fit-reason', '原版计算判据', format_fit_reason(record.reason)),
        )) + '</section>'
    release_url = form_action('releases', record.release.id)
    return render_page(f'练习 {record.session.id} 复盘', (
        definition_list((
            ('practice-id', '练习号', record.session.id), ('release-id', '原发行', record.release.id),
            ('specimen-id', '实际试件', record.candidate.specimen_id),
            ('revision-id', '原测量修订', record.candidate.revision_id),
        )) + f'<p><a href="{release_url}">查阅原题版</a></p>'
        + render_hint_history((receipt.card_id, receipt.text) for receipt in record.hints)
        + judgment
    ))


def _attempt_review_section(item, attempt):
    record = item.record
    name = '原答次' if attempt == ORIGINAL_ATTEMPT else '补答次'
    return '<section class="receipt"><h2>' + name + '</h2>' + definition_list((
        (f'attempt-{attempt}', '答次', attempt),
        (f'attempt-{attempt}-answer', '实交分类', record.choice.label),
        (f'attempt-{attempt}-correct', '判定', '正确' if record.correct else '错误'),
        (f'attempt-{attempt}-expected', '标准分类', record.expected.label),
        (f'attempt-{attempt}-revision', '原测量修订', record.revision_id),
        (f'attempt-{attempt}-reason', '计算判据', format_fit_reason(item.reason)),
        (f'attempt-{attempt}-delivery', '判据交付裁决', item.delivery_label),
    )) + '</section>'


def _retake_section(record, *, error=None, status_label=None):
    action = form_action('reviews', record.session.id, 'retake')
    notice = f'<p role="alert" class="notice">{escape_text(error)}</p>' if error else ''
    if record.retake is not None:
        state = '<p id="retake-state">补答已开放（答次 2）。</p>'
    else:
        state = '<p id="retake-state">补答未开放。</p>'
    return (
        '<section><h2>盲补答申请</h2>' + state
        + (f'<p id="retake-verdict">原答次判据交付裁决：{escape_text(status_label)}</p>' if status_label else '')
        + notice
        + f'<form method="post" action="{action}"><input type="hidden" name="attempt" value="{ORIGINAL_ATTEMPT}">'
        '<button>凭原答次申请盲补答</button></form></section>'
    )


def render_blind_review(record, *, error=None):
    sections = []
    if not record.attempts:
        sections.append('<section><h2>原答次</h2><p id="answer-state">待答</p></section>')
    original_verdict = None
    for item in record.attempts:
        sections.append(_attempt_review_section(item, item.record.attempt))
        if item.record.attempt == ORIGINAL_ATTEMPT:
            original_verdict = item.delivery_label
    release_url = form_action('releases', record.release.id)
    learner_url = form_action('practice', record.session.id)
    header = definition_list((
        ('practice-id', '练习号', record.session.id), ('release-id', '原发行', record.release.id),
        ('specimen-id', '实际试件', record.candidate.specimen_id),
        ('revision-id', '原测量修订', record.candidate.revision_id),
        ('practice-mode', '练习模式', '盲补答'),
    ))
    return render_page(f'盲补答练习 {record.session.id} 复盘', (
        header
        + f'<p><a href="{release_url}">查阅冻结题版</a> · <a href="{learner_url}">学员入口</a></p>'
        + render_hint_history((receipt.card_id, receipt.text) for receipt in record.hints)
        + ''.join(sections)
        + _retake_section(record, error=error, status_label=original_verdict)
    ), 409 if error else 200)


def show_blind_review(connection, practice_id, *, error=None, status=200):
    try:
        record = read_blind_review(connection, practice_id)
    except UnknownReview as missing:
        return error_page(404, missing)
    page = render_blind_review(record, error=error)
    if status != 200:
        return PageResponse(status, page.body)
    return page


def submit_retake_form(connection, practice_id, form):
    session = get_session(connection, practice_id)
    if session is None:
        return error_page(404, '找不到该练习的复盘记录。')
    if session.mode != BLIND_RETAKE_MODE:
        return error_page(409, '普通练习不办理盲补答。')
    try:
        blind.request_retake(connection, practice_id, form.get('attempt', ''))
    except BlindFormatError as error:
        return show_blind_review(connection, practice_id, error=error, status=422)
    except BlindConflict as error:
        return show_blind_review(connection, practice_id, error=error, status=409)
    record = read_blind_review(connection, practice_id)
    page = render_blind_review(record)
    return PageResponse(201, page.body)
