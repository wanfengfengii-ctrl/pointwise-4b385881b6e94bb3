from editions.snapshots import find_candidate, get_release
from practice.records import NORMAL_MODE, PRACTICE_MODES, insert_session


class UnknownRelease(LookupError):
    pass


class CandidateOutsideRelease(ValueError):
    pass


class InvalidPracticeMode(ValueError):
    pass


def parse_practice_mode(raw):
    if raw is None or raw == '':
        return NORMAL_MODE
    if raw not in PRACTICE_MODES:
        raise InvalidPracticeMode('开练模式只可留空或填写 blind-retake。')
    return raw


def open_practice(connection, release_id, specimen_id, mode=NORMAL_MODE):
    release = get_release(connection, release_id)
    if release is None:
        raise UnknownRelease('找不到该发行版。')
    if find_candidate(release, specimen_id) is None:
        raise CandidateOutsideRelease('该试件不在所选发行版的候选中。')
    if mode not in PRACTICE_MODES:
        raise InvalidPracticeMode('开练模式无效。')
    return insert_session(connection, release.id, specimen_id, mode)
