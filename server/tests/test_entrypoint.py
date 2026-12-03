"""Entry-point behaviour: arg parsing and the Windows-tray decision (§3.1)."""

from __future__ import annotations

from types import SimpleNamespace

import pivot.__main__ as entry


def test_tray_flags_parse():
    assert entry._parse_args([]).tray is None  # unset -> platform default
    assert entry._parse_args(["--tray"]).tray is True
    assert entry._parse_args(["--no-tray"]).tray is False


def test_use_tray_never_on_non_windows(monkeypatch):
    monkeypatch.setattr(entry.sys, "platform", "linux")
    assert entry._use_tray(None) is False
    assert entry._use_tray(True) is False  # explicit request still can't on linux
    assert entry._use_tray(False) is False


def test_use_tray_explicit_wins_on_windows(monkeypatch):
    monkeypatch.setattr(entry.sys, "platform", "win32")
    assert entry._use_tray(True) is True
    assert entry._use_tray(False) is False


def test_use_tray_default_follows_frozen_on_windows(monkeypatch):
    monkeypatch.setattr(entry.sys, "platform", "win32")
    monkeypatch.setattr(entry.sys, "frozen", True, raising=False)
    assert entry._use_tray(None) is True  # packaged exe -> tray
    monkeypatch.setattr(entry.sys, "frozen", False, raising=False)
    assert entry._use_tray(None) is False  # dev run -> console


def test_relaunch_after_flag_parses():
    assert entry._parse_args([]).relaunch_after is None
    assert entry._parse_args(["--relaunch-after", "1234"]).relaunch_after == 1234


def test_rollback_flag_parses():
    # Absent -> None; bare flag -> "" (roll back to most recent); with a tag.
    assert entry._parse_args([]).rollback is None
    assert entry._parse_args(["--rollback"]).rollback == ""
    assert entry._parse_args(["--rollback", "1.1.0"]).rollback == "1.1.0"


def test_settings_from_args_frozen_uses_absolute_paths(monkeypatch, tmp_path):
    """Frozen exe must use exe-relative absolute paths regardless of cwd."""
    fake_exe = tmp_path / "PIVOT-Tactical.exe"
    fake_exe.touch()
    monkeypatch.setattr(entry.sys, "frozen", True, raising=False)
    monkeypatch.setattr(entry.sys, "executable", str(fake_exe))

    args = entry._parse_args([])
    settings = entry._settings_from_args(args)

    assert settings.data_dir == tmp_path / "data"
    assert settings.versions_dir == tmp_path / "versions"


def test_settings_from_args_frozen_explicit_data_dir_wins(monkeypatch, tmp_path):
    """--data-dir still overrides the frozen default."""
    fake_exe = tmp_path / "PIVOT-Tactical.exe"
    fake_exe.touch()
    monkeypatch.setattr(entry.sys, "frozen", True, raising=False)
    monkeypatch.setattr(entry.sys, "executable", str(fake_exe))

    custom = tmp_path / "custom_data"
    args = entry._parse_args(["--data-dir", str(custom)])
    settings = entry._settings_from_args(args)

    assert settings.data_dir == custom


def test_settings_from_args_frozen_env_dirs_win(monkeypatch, tmp_path):
    """PIVOT_DATA_DIR / PIVOT_VERSIONS_DIR (the Linux systemd unit) override the
    frozen install-root defaults."""
    fake_exe = tmp_path / "PIVOT-Tactical.exe"
    fake_exe.touch()
    monkeypatch.setattr(entry.sys, "frozen", True, raising=False)
    monkeypatch.setattr(entry.sys, "executable", str(fake_exe))
    monkeypatch.setenv("PIVOT_DATA_DIR", str(tmp_path / "var_data"))
    monkeypatch.setenv("PIVOT_VERSIONS_DIR", str(tmp_path / "var_versions"))

    settings = entry._settings_from_args(entry._parse_args([]))

    assert settings.data_dir == tmp_path / "var_data"
    assert settings.versions_dir == tmp_path / "var_versions"


def test_relaunch_after_brings_app_back_even_if_apply_fails(monkeypatch, tmp_path):
    """The detached relauncher must wait, then start the app — and still start it
    if applying a staged update raises — while logging to a file rather than a
    dead console (which previously killed it before it relaunched)."""
    from pivot.config import Settings
    from pivot.runtime import lifecycle

    settings = Settings(data_dir=tmp_path / "data", versions_dir=tmp_path / "versions")
    calls = {"waited": None, "spawned": 0}
    monkeypatch.setattr(
        lifecycle, "wait_for_exit", lambda pid, **k: calls.__setitem__("waited", pid)
    )
    monkeypatch.setattr(
        lifecycle, "spawn_app", lambda exe=None: calls.__setitem__("spawned", calls["spawned"] + 1)
    )

    # A staged update is pending, but applying it blows up.
    from pivot.updates.manager import UpdateManager

    mgr = UpdateManager("1.0.0", versions_dir=settings.versions_dir)
    mgr.write_pending_marker(mgr.pending_marker_path, "1.1.0", settings.versions_dir / "app-1.1.0")

    def boom(_s):
        raise RuntimeError("bad swap")

    monkeypatch.setattr(entry, "_apply_staged", boom)

    rc = entry._relaunch_after(4321, settings)

    assert rc == 0
    assert calls["waited"] == 4321
    assert calls["spawned"] == 1  # app brought back despite the failure
    assert (tmp_path / "data" / "relaunch.log").exists()  # work is captured, not lost


def test_apply_staged_for_relaunch_noop_without_marker(monkeypatch, tmp_path):
    """A plain restart (nothing staged) must not apply — and must never elevate."""
    from pivot.config import Settings

    settings = Settings(data_dir=tmp_path / "data", versions_dir=tmp_path / "versions")
    called = {"apply": 0}
    monkeypatch.setattr(entry, "_apply_staged", lambda _s: called.__setitem__("apply", 1))

    entry._apply_staged_for_relaunch(settings)  # no pending marker

    assert called["apply"] == 0


def test_apply_staged_for_relaunch_applies_in_process_when_not_frozen(monkeypatch, tmp_path):
    """On a dev/Linux run a pending update applies directly, with no UAC dance."""
    from pivot.config import Settings
    from pivot.updates.manager import UpdateManager

    settings = Settings(data_dir=tmp_path / "data", versions_dir=tmp_path / "versions")
    mgr = UpdateManager("1.0.0", versions_dir=settings.versions_dir)
    mgr.write_pending_marker(mgr.pending_marker_path, "1.1.0", settings.versions_dir / "app-1.1.0")
    called = {"apply": 0}
    monkeypatch.setattr(entry, "_apply_staged", lambda _s: called.__setitem__("apply", 1))
    monkeypatch.setattr(entry.sys, "frozen", False, raising=False)

    entry._apply_staged_for_relaunch(settings)

    assert called["apply"] == 1


def test_restart_mode_detection(monkeypatch):
    from pivot.runtime import lifecycle

    # Explicit override always wins.
    monkeypatch.setenv("PIVOT_RESTART_MODE", "systemd")
    assert lifecycle.restart_mode() == "systemd"
    monkeypatch.delenv("PIVOT_RESTART_MODE", raising=False)

    # systemd sets INVOCATION_ID for the unit.
    monkeypatch.setenv("INVOCATION_ID", "abc123")
    assert lifecycle.restart_mode() == "systemd"
    monkeypatch.delenv("INVOCATION_ID", raising=False)

    # Frozen exe with no supervisor -> spawn a relauncher.
    monkeypatch.setattr(lifecycle.sys, "frozen", True, raising=False)
    assert lifecycle.restart_mode() == "relaunch"
    # Plain source/dev run -> re-exec in place.
    monkeypatch.setattr(lifecycle.sys, "frozen", False, raising=False)
    assert lifecycle.restart_mode() == "exec"


def test_relaunch_after_brings_app_back_even_if_apply_for_relaunch_fails(monkeypatch, tmp_path):
    """The detached relauncher must still start the app if applying a staged update via _apply_staged_for_relaunch raises an Exception."""
    from pivot.config import Settings
    from pivot.runtime import lifecycle

    settings = Settings(data_dir=tmp_path / "data", versions_dir=tmp_path / "versions")
    calls = {"waited": None, "spawned": 0}
    monkeypatch.setattr(
        lifecycle, "wait_for_exit", lambda pid, **k: calls.__setitem__("waited", pid)
    )
    monkeypatch.setattr(
        lifecycle, "spawn_app", lambda exe=None: calls.__setitem__("spawned", calls["spawned"] + 1)
    )

    def boom(_s):
        raise RuntimeError("apply for relaunch failed")

    monkeypatch.setattr(entry, "_apply_staged_for_relaunch", boom)

    rc = entry._relaunch_after(4321, settings)

    assert rc == 0
    assert calls["waited"] == 4321
    assert calls["spawned"] == 1


def test_lan_ip_success(monkeypatch):
    from unittest.mock import MagicMock

    mock_socket_instance = MagicMock()
    mock_socket_instance.getsockname.return_value = ("192.168.1.50", 12345)
    mock_socket = MagicMock(return_value=mock_socket_instance)
    monkeypatch.setattr(entry.socket, "socket", mock_socket)

    ip = entry._lan_ip()

    assert ip == "192.168.1.50"
    mock_socket_instance.connect.assert_called_once_with(("8.8.8.8", 80))
    mock_socket_instance.getsockname.assert_called_once()
    mock_socket_instance.close.assert_called_once()


def test_lan_ip_fallback_on_oserror(monkeypatch):
    from unittest.mock import MagicMock

    mock_socket_instance = MagicMock()
    mock_socket_instance.connect.side_effect = OSError("Network is unreachable")
    mock_socket = MagicMock(return_value=mock_socket_instance)
    monkeypatch.setattr(entry.socket, "socket", mock_socket)

    ip = entry._lan_ip()

    assert ip == "127.0.0.1"
    mock_socket_instance.connect.assert_called_once_with(("8.8.8.8", 80))


def test_spawn_relauncher_works_outside_the_versions_tree(monkeypatch, tmp_path):
    """The relaunch helper must not have its CWD inside ``versions/``.

    Windows locks a process's current directory, and this helper is the one that
    unlinks ``versions/current`` to flip versions. Launched from a shortcut whose
    WorkingDir pointed into ``current``, it inherited that CWD and held open the
    very link it had to remove — the install/update then failed to activate.
    """
    from pathlib import Path

    from pivot.runtime import lifecycle

    captured = {}

    def fake_popen(argv, **kwargs):
        captured.update(kwargs)
        captured["argv"] = argv
        return object()

    fake_exe = tmp_path / "pivot.exe"
    fake_exe.touch()

    monkeypatch.setattr(lifecycle.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(lifecycle, "_relauncher_exe", lambda settings: str(fake_exe))
    monkeypatch.setattr(lifecycle, "install_root", lambda: Path("/opt/pivot"))

    lifecycle.spawn_relauncher()

    assert captured["cwd"] == str(Path("/opt/pivot"))
    assert "versions" not in Path(captured["cwd"]).parts
    assert captured["executable"] == str(fake_exe.resolve())


def test_spawn_app_validates_target_and_passes_executable(monkeypatch, tmp_path):
    """spawn_app resolves and validates target path, passing executable explicitly."""
    import pytest
    from pivot.runtime import lifecycle

    with pytest.raises(ValueError, match="Invalid executable path"):
        lifecycle.spawn_app(str(tmp_path / "nonexistent.exe"))

    fake_exe = tmp_path / "app.exe"
    fake_exe.touch()

    captured = {}

    def fake_popen(argv, **kwargs):
        captured.update(kwargs)
        captured["argv"] = argv
        return object()

    monkeypatch.setattr(lifecycle.subprocess, "Popen", fake_popen)

    lifecycle.spawn_app(str(fake_exe))

    assert captured["executable"] == str(fake_exe.resolve())
    assert captured["argv"] == [str(fake_exe.resolve())]


def test_publish_install_mutex_is_a_noop_off_windows(monkeypatch):
    """The installer's AppMutex is Windows-only; elsewhere it must do nothing."""
    from pivot.runtime import lifecycle

    monkeypatch.setattr(lifecycle.sys, "platform", "linux")
    monkeypatch.setattr(lifecycle, "_mutex_handle", None)

    lifecycle.publish_install_mutex()

    assert lifecycle._mutex_handle is None


def test_install_mutex_name_matches_the_installer_script():
    """A name that drifts from pivot.iss silently disables Setup's check."""
    from pathlib import Path

    from pivot.runtime import lifecycle

    iss = Path(__file__).resolve().parents[2] / "packaging" / "pivot.iss"
    assert f"AppMutex={lifecycle._SINGLE_INSTANCE_MUTEX}" in iss.read_text()


def test_installer_launches_the_real_version_folder_not_the_link():
    r"""Setup's own launch must not resolve through ``versions\current``.

    Setup is a hardened installer process and will not traverse a junction
    written by a non-elevated user, so a [Run] entry pointing through ``current``
    dies with "CreateProcess failed; code 2" on a link that is perfectly healthy
    for the Start-menu shortcuts and for PIVOT itself. The shortcuts must keep
    using the link (they have to track version flips); Setup must not.
    """
    from pathlib import Path

    lines = (
        (Path(__file__).resolve().parents[2] / "packaging" / "pivot.iss").read_text().splitlines()
    )
    start = lines.index("[Run]")
    section = []
    for line in lines[start + 1 :]:
        if line.startswith("["):
            break
        section.append(line)

    entries = [line for line in section if line.startswith("Filename:")]
    assert entries, "no [Run] entries found in pivot.iss"
    for entry in entries:
        assert r"versions\current" not in entry, entry


def test_install_is_writable_for_a_per_user_install(tmp_path):
    """The default install lives somewhere the user can write — no UAC needed."""
    from pivot.runtime.lifecycle import install_is_writable

    versions = tmp_path / "versions"
    assert install_is_writable(versions) is True
    # The probe must not survive: a stray entry here is picked up by version
    # discovery walks.
    assert list(versions.iterdir()) == []


def test_install_is_writable_is_false_when_the_tree_cannot_be_created(tmp_path):
    """An unwritable install (Program Files) is what justifies elevating."""
    from pivot.runtime.lifecycle import install_is_writable

    # A file where the versions dir should be: mkdir and probe both fail, the
    # same shape as a directory the process has no write access to.
    blocker = tmp_path / "versions"
    blocker.write_text("not a directory")

    assert install_is_writable(blocker) is False


def test_relaunch_apply_does_not_elevate_a_writable_install(tmp_path, monkeypatch):
    """The reported bug: a per-user install prompted for admin credentials.

    Nothing about a LocalAppData install needs elevation — the installer creates
    that junction unelevated — so the UAC path must not be reached just because
    we happen not to be admin.
    """
    import sys

    import pivot.__main__ as entry
    from pivot.runtime import lifecycle

    settings = entry.Settings(data_dir=tmp_path / "data", versions_dir=tmp_path / "versions")

    class FakeManager:
        pending_marker_path = tmp_path / "pending.json"

        def __init__(self, *a, **k):
            pass

        def read_pending_marker(self, _path):
            return {"target": "1.2.3"}

    elevated_calls = []
    monkeypatch.setattr("pivot.updates.manager.UpdateManager", FakeManager)
    monkeypatch.setattr(lifecycle, "is_elevated", lambda: False)
    monkeypatch.setattr(
        lifecycle, "run_elevated_apply", lambda exe, **k: elevated_calls.append(exe) or 0
    )
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(sys, "frozen", True, raising=False)

    applied = []
    monkeypatch.setattr(entry, "_apply_staged", lambda s: applied.append(s))

    entry._apply_staged_for_relaunch(settings)

    assert elevated_calls == [], "writable per-user install must not raise a UAC prompt"
    assert len(applied) == 1, "the flip should be applied in-process instead"


def test_app_exe_survives_an_untraversable_current_link(monkeypatch):
    """WinError 448 on `current` must not stop the relaunch.

    Reported from a real relaunch.log: an elevated apply created the junction as
    Administrator, so the non-elevated helper reading it back got
    ERROR_UNTRUSTED_MOUNT_POINT. The raise escaped app_exe and killed the
    helper — PIVOT closed on "restart to update" and never came back.
    """
    import sys

    from pivot.runtime import lifecycle

    class FakePath:
        """Stands in for the link probe raising instead of answering False."""

        def __init__(self, value):
            self._value = str(value)

        @property
        def name(self):
            return "PIVOT-Tactical.exe"

        def __truediv__(self, other):
            return FakePath(f"{self._value}/{other}")

        def exists(self):
            raise OSError(
                "[WinError 448] The path cannot be traversed because it "
                "contains an untrusted mount point"
            )

    monkeypatch.setattr(lifecycle, "Path", FakePath)

    settings = SimpleNamespace(versions_dir="/anywhere")
    # Must return something runnable rather than propagate.
    assert lifecycle.app_exe(settings) == sys.executable


def test_dispatch_cli_actions(monkeypatch, tmp_path):
    """Verify CLI action dispatching for version, apply_staged, rollback, relaunch_after, and fallback."""
    from pivot.config import Settings

    settings = Settings(data_dir=tmp_path / "data", versions_dir=tmp_path / "versions")

    args = entry._parse_args(["--version"])
    assert entry._dispatch_cli_actions(args, settings) == 0

    monkeypatch.setattr(entry, "_apply_staged", lambda _s: 0)
    args = entry._parse_args(["--apply-staged"])
    assert entry._dispatch_cli_actions(args, settings) == 0

    monkeypatch.setattr(entry, "_rollback", lambda _s, tag: 0 if tag == "1.0.0" else 1)
    args = entry._parse_args(["--rollback", "1.0.0"])
    assert entry._dispatch_cli_actions(args, settings) == 0

    monkeypatch.setattr(entry, "_relaunch_after", lambda pid, _s: 0 if pid == 1234 else 1)
    args = entry._parse_args(["--relaunch-after", "1234"])
    assert entry._dispatch_cli_actions(args, settings) == 0

    args = entry._parse_args([])
    assert entry._dispatch_cli_actions(args, settings) is None


def test_main_version_flag(capsys):
    """Verify main returns 0 on --version."""
    rc = entry.main(["--version"])
    assert rc == 0
    captured = capsys.readouterr()
    assert "PIVOT" in captured.out


def test_main_start_server_called(monkeypatch):
    """Verify main calls _start_server when no early-exit flags are present."""
    called = []
    monkeypatch.setattr(entry, "_start_server", lambda settings, tray: called.append((settings, tray)))

    rc = entry.main([])
    assert rc == 0
    assert len(called) == 1
