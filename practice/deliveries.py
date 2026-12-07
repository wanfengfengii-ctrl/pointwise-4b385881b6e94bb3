from practice.records import insert_delivery, list_deliveries, update_delivery_status

PENDING = 'pending'
WRITTEN = 'written'
ABORTED = 'aborted'
UNCERTAIN = 'uncertain'

# 教师复盘展示与补答资格裁决共用的判定次序：在途最优先，
# 其次是已确认写出，再次是写出不明，最后才是已断开和未领取。
_VERDICT_ORDER = (PENDING, WRITTEN, UNCERTAIN, ABORTED)
_VERDICT_LABELS = {
    PENDING: '待核',
    WRITTEN: '已写出',
    UNCERTAIN: '写出不明',
    ABORTED: '已断开',
}


def begin_delivery(connection, practice_id, attempt):
    return insert_delivery(connection, practice_id, attempt, PENDING)


def finalize_delivery(connection, delivery_id, outcome):
    status = {
        'written': WRITTEN,
        'aborted': ABORTED,
        'uncertain': UNCERTAIN,
    }[outcome]
    update_delivery_status(connection, delivery_id, status)


def delivery_verdict(connection, practice_id, attempt):
    statuses = [record.status for record in list_deliveries(connection, practice_id, attempt)]
    for status in _VERDICT_ORDER:
        if status in statuses:
            return status
    return None


def delivery_label(status):
    if status is None:
        return '未领取'
    return _VERDICT_LABELS[status]


def has_pending_delivery(connection, practice_id, attempt):
    return delivery_verdict(connection, practice_id, attempt) == PENDING


def delivery_blocks_retake(connection, practice_id, attempt):
    """已写出或写出不明永久挡住补答；在途请求先按待核挡住，断开确认后放行。"""
    return delivery_verdict(connection, practice_id, attempt) in (PENDING, WRITTEN, UNCERTAIN)
