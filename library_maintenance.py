"""Process-local reservation for the administrative library repair."""

_repairing = False


def is_repairing():
    return _repairing


def try_begin_repair():
    global _repairing
    if _repairing:
        return False
    _repairing = True
    return True


def end_repair():
    global _repairing
    _repairing = False
