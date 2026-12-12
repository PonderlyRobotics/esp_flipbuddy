"""LittleFS sync and slot confirm decisions for boot.py."""

from boot import static_writes


def test_static_writes_skips_bytes_that_already_match():
    payload = (("settings.py", b"new"), ("main.py", b"py"))
    current = {"settings.py": b"new", "main.py": b"old"}
    assert static_writes(current, payload) == [("main.py", b"py")]


def test_static_writes_includes_a_missing_file():
    payload = (("settings.py", b"new"),)
    assert static_writes({}, payload) == [("settings.py", b"new")]


def test_static_writes_keeps_settings_before_main():
    payload = (("settings.py", b"s"), ("main.py", b"m"))
    names = [name for name, _data in static_writes({}, payload)]
    assert names == ["settings.py", "main.py"]


def test_failed_stage_keeps_the_previous_files(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "settings.py").write_bytes(b"old-settings")
    (tmp_path / "main.py").write_bytes(b"old-main")
    import boot

    seen = {"n": 0}
    real_open = open

    def boom(path, mode="r", *args, **kwargs):
        if str(path).endswith(".new") and "w" in mode:
            seen["n"] += 1
            if seen["n"] == 2:
                raise OSError("full")
        return real_open(path, mode, *args, **kwargs)

    monkeypatch.setattr("builtins.open", boom)
    payload = (("settings.py", b"new-settings"), ("main.py", b"new-main"))
    assert boot.commit_payload(payload) is False
    assert (tmp_path / "settings.py").read_bytes() == b"old-settings"
    assert (tmp_path / "main.py").read_bytes() == b"old-main"
    assert list(tmp_path.glob("*.new")) == []
    assert list(tmp_path.glob("*.bak")) == []


def test_failed_live_rename_keeps_the_previous_files(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "settings.py").write_bytes(b"old-settings")
    (tmp_path / "main.py").write_bytes(b"old-main")
    import os

    import boot

    real_rename = os.rename

    def rename(src, dst):
        if str(src).endswith(".new") and str(dst) == "main.py":
            raise OSError("rename")
        return real_rename(src, dst)

    monkeypatch.setattr(os, "rename", rename)
    payload = (("settings.py", b"new-settings"), ("main.py", b"new-main"))
    assert boot.commit_payload(payload) is False
    assert (tmp_path / "settings.py").read_bytes() == b"old-settings"
    assert (tmp_path / "main.py").read_bytes() == b"old-main"
    assert list(tmp_path.glob("*.new")) == []
    assert list(tmp_path.glob("*.bak")) == []


def test_commit_replaces_every_pending_file(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "settings.py").write_bytes(b"old-settings")
    (tmp_path / "main.py").write_bytes(b"old-main")
    import boot

    payload = (("settings.py", b"new-settings"), ("main.py", b"new-main"))
    assert boot.commit_payload(payload) is True
    assert (tmp_path / "settings.py").read_bytes() == b"new-settings"
    assert (tmp_path / "main.py").read_bytes() == b"new-main"
    assert list(tmp_path.glob("*.new")) == []
    assert list(tmp_path.glob("*.bak")) == []


def test_slot_stays_unconfirmed_only_when_a_payload_did_not_sync():
    from boot import should_confirm

    assert should_confirm(True, False) is False
    assert should_confirm(True, True) is True
    assert should_confirm(False, True) is True
    assert should_confirm(False, False) is True
