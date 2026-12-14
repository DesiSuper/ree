"""Process-local coordination for the administrative library wipe.

This is not a distributed lock: deployments with multiple bot processes need
external coordination before performing a destructive wipe.
"""

_wiping = False


def is_wiping():
    return _wiping


def try_begin_wipe():
    global _wiping
    if _wiping:
        return False
    _wiping = True
    return True


def end_wipe():
    global _wiping
    _wiping = False
