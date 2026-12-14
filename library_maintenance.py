"""Process-local coordination for the administrative library wipe.

This is not a distributed lock: deployments with multiple bot processes need
external coordination before performing a destructive wipe.
"""

_wiping = False
_repairing = False


def is_wiping():
    return _wiping


def try_begin_wipe():
    global _wiping
    if _wiping or _repairing:
        return False
    _wiping = True
    return True


def end_wipe():
    global _wiping
    _wiping = False


def is_repairing():
    return _repairing


def try_begin_repair():
    global _repairing
    if _repairing or _wiping:
        return False
    _repairing = True
    return True


def end_repair():
    global _repairing
    _repairing = False
