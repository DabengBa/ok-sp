"""Runtime-only switch for explicit manager CLI already in an active child session."""

_SAVED_CHILD_MODE='saved_child_mode'
_MISSING=object()


def active_child_session(api=None):
    """True only when this process is certainly in an active Windows child session."""
    if api is None:
        try:
            from child_desktop import windows
            api=windows()
        except Exception:
            return False
    try:
        detected=api.in_child_session()
    except Exception:
        return False
    if isinstance(detected,(tuple,list)):
        if not detected:return False
        flag=detected[0]
    elif isinstance(detected,bool):
        flag=detected
    else:
        return False
    if flag is not True:return False
    try:
        session=api.current_session_id()
        if type(session) is not int or session<=0:return False
        return api.session_state(session)=='Active'
    except Exception:
        return False


def persisted_child_mode(panel):
    """Child mode Panel.save_config must persist, preserving the saved value."""
    saved=getattr(panel,_SAVED_CHILD_MODE,_MISSING)
    if saved is not _MISSING:return bool(saved)
    return bool(getattr(panel,'child_mode',False))


def run_managed(panel, request, *, api=None):
    """Call for an explicit manager CLI after loading the panel settings.

    Returns True only when runtime child_mode becomes False while the original
    True stays in panel.saved_child_mode for Panel.save_config. Uncertain
    sessions, the main desktop, ordinary RDP and --check-config are untouched.
    """
    if (request is None or getattr(request,'check_config',False)
            or not getattr(request,'task',None)):return False
    if getattr(panel,'child_mode',None) is not True:return False
    if not active_child_session(api):return False
    panel.saved_child_mode=True
    panel.child_mode=False
    return True


def restore(panel):
    """Undo the runtime switch for a manager process that stays open."""
    if getattr(panel,'child_mode',None) is not False:return False
    saved=getattr(panel,_SAVED_CHILD_MODE,_MISSING)
    if saved is _MISSING:return False
    panel.child_mode=bool(saved)
    try:delattr(panel,_SAVED_CHILD_MODE)
    except AttributeError:pass
    return True
