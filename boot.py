# Frozen boot hook. Runs before filesystem main.py. Return normally.
# This generation does not replace main.py. SoftAP (RTC FBAP1) returns first.
# _OTA_FILES stays an empty tuple in git. Nothing is embedded.

_AP_BOOT_MARK = b"FBAP1"
_OTA_FILES = ()


def static_writes(current, payload):
    """Names whose bytes differ from the payload, in payload order."""
    pending = []
    for name, data in payload:
        if current.get(name) != data:
            pending.append((name, data))
    return pending


def _softap_handoff():
    try:
        from machine import RTC

        mem = RTC().memory()
    except Exception:
        return False
    return bool(mem) and len(mem) >= 5 and mem[:5] == _AP_BOOT_MARK


def _confirm_slot():
    try:
        import esp32

        esp32.Partition.mark_app_valid_cancel_rollback()
    except Exception:
        return


def _stored(name):
    """Bytes on disk, or empty when the name is missing."""
    try:
        with open(name, "rb") as handle:
            return handle.read()
    except Exception:
        return b""


def should_confirm(has_payload, synced):
    """False only when a payload is present and it did not sync.

    An empty payload still confirms, so a USB image with nothing embedded
    does not boot-loop.
    """
    if has_payload and not synced:
        return False
    return True


def _discard(path):
    import os

    try:
        os.remove(path)
    except OSError:
        return


def _restore(name, bak):
    """Put bak on the live path before the new bytes are removed."""
    import os

    temp = name + ".new"
    if not bak:
        try:
            os.stat(temp)
        except OSError:
            _discard(name)
        return
    parked = False
    try:
        os.rename(name, temp)
        parked = True
    except OSError:
        parked = False
    try:
        os.rename(bak, name)
    except OSError:
        if parked:
            try:
                os.rename(temp, name)
            except OSError:
                return
        return
    if parked:
        _discard(temp)


def commit_payload(payload):
    """Write every pending file, or leave the previous bytes in place."""
    import os

    pending = []
    for name, data in payload:
        if _stored(name) != data:
            pending.append((name, data))
    if not pending:
        return True
    staged = []
    try:
        for name, data in pending:
            temp = name + ".new"
            with open(temp, "wb") as handle:
                handle.write(data)
            staged.append(temp)
    except Exception:
        for temp in staged:
            _discard(temp)
        return False
    renamed = []
    try:
        for name, _data in pending:
            bak = None
            try:
                os.rename(name, name + ".bak")
                bak = name + ".bak"
            except OSError:
                bak = None
            renamed.append((name, bak))
            os.rename(name + ".new", name)
    except Exception:
        for name, bak in reversed(renamed):
            _restore(name, bak)
        for name, _data in pending:
            _discard(name + ".new")
        return False
    for _name, bak in renamed:
        if bak:
            _discard(bak)
    return True


def _sync_static():
    if not _OTA_FILES:
        return True
    return commit_payload(_OTA_FILES)


if not _softap_handoff():
    synced = True
    if _OTA_FILES:
        synced = _sync_static()
    if should_confirm(bool(_OTA_FILES), synced):
        _confirm_slot()
    elif _OTA_FILES:
        try:
            import machine

            machine.reset()
        except Exception:
            pass
