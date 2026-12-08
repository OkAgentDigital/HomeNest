"""Tests for DesktopSessionRunner unprivileged session management."""

import json
import os
import subprocess
import sys
import time
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from uhome_server.services.session_runner import (
    DesktopSessionRunner,
    DisplayEnvironmentError,
    DuplicateSessionError,
)


def test_command_vector_generation():
    runner = DesktopSessionRunner()
    steam_cmd = runner.build_command_vector("steam-console")
    assert steam_cmd == ["steam", "-tenfoot"]

    steam_extra = runner.build_command_vector("steam-console", ["-gamepadui"])
    assert steam_extra == ["steam", "-tenfoot", "-gamepadui"]

    thin_cmd = runner.build_command_vector("thin-gui")
    assert thin_cmd == ["python3", "-m", "uhome_server.thin_pages"]

    with pytest.raises(ValueError, match="Unknown presentation type"):
        runner.build_command_vector("unsupported")


def test_display_environment_check(monkeypatch):
    runner = DesktopSessionRunner()

    # Neither set
    monkeypatch.delenv("DISPLAY", raising=False)
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    with pytest.raises(DisplayEnvironmentError):
        runner.check_display_environment(require_display=True)

    status = runner.check_display_environment(require_display=False)
    assert status["has_display"] is False
    assert status["session_type"] == "headless"

    # X11 display set
    monkeypatch.setenv("DISPLAY", ":0")
    status_x11 = runner.check_display_environment(require_display=True)
    assert status_x11["has_display"] is True
    assert status_x11["session_type"] == "x11"

    # Wayland display set
    monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-0")
    status_wayland = runner.check_display_environment(require_display=True)
    assert status_wayland["has_display"] is True
    assert status_wayland["session_type"] == "wayland"


def test_session_lifecycle_with_mock_process(tmp_path: Path, monkeypatch):
    mock_proc = MagicMock()
    mock_proc.pid = 4242
    mock_proc.wait.return_value = 0
    # A faithful "still running" handle: poll() returns None until the session ends.
    mock_proc.poll.return_value = None

    # Never signal a real PID from a unit test.
    monkeypatch.setattr("uhome_server.services.session_runner.os.kill", lambda *a, **kw: None)

    mock_spawner = MagicMock(return_value=mock_proc)
    runner = DesktopSessionRunner(
        state_dir=tmp_path / "sessions",
        process_spawner=mock_spawner,
        is_alive_checker=lambda pid: pid == 4242,
    )

    assert runner.current_focus == "uhome-console"
    assert runner.active_session is None

    # 1. Launch session
    handle = runner.launch_session("steam-console")
    assert handle.pid == 4242
    assert handle.presentation_type == "steam-console"
    assert runner.current_focus == "steam-console"

    # Spawner called without shell
    mock_spawner.assert_called_once()
    call_args, call_kwargs = mock_spawner.call_args
    assert call_args[0] == ["steam", "-tenfoot"]
    assert call_kwargs.get("shell") is False
    assert call_kwargs["env"]["HOMENOOK_PRESENTATION"] == "steam-console"

    # 2. Prevent duplicate concurrent session
    with pytest.raises(DuplicateSessionError):
        runner.launch_session("thin-gui")

    # 3. Terminate session restores focus to console
    # Monkeypatch os.kill so we don't kill a real process
    terminated = runner.terminate_session()
    assert terminated["status"] == "terminated"
    assert terminated["focus"] == "uhome-console"
    assert runner.current_focus == "uhome-console"

    # 4. Verify telemetry events log
    log_file = tmp_path / "sessions" / "session_events.jsonl"
    assert log_file.exists()
    events = [
        json.loads(line) for line in log_file.read_text(encoding="utf-8").splitlines() if line
    ]
    event_names = [e["event"] for e in events]
    assert "session_started" in event_names
    assert "session_terminated" in event_names
    assert "focus_restored" in event_names


def test_dead_pid_detection_restores_focus(tmp_path: Path):
    mock_proc = MagicMock()
    mock_proc.pid = 99999999  # Non-existent PID
    # The handle itself never reports an exit; only PID liveness can.
    mock_proc.poll.return_value = None

    runner = DesktopSessionRunner(
        state_dir=tmp_path / "sessions", process_spawner=lambda *a, **kw: mock_proc
    )
    runner.launch_session("steam-console")

    # Active session should notice dead PID on check and restore focus
    session = runner.active_session
    assert session.status == "exited"
    assert runner.current_focus == "uhome-console"


# ── Real child-process exit and error recovery (P1-2) ─────────────────────
#
# These spawn genuine POSIX children (`sys.executable -c ...`) instead of
# mocks, so exit codes, zombie PID handling and focus restoration are observed
# rather than assumed. The command vector is replaced by a stub spawner: this is
# a session-runner fixture, not a Steam launch.


def _child_exiting_with(code: int):
    """A spawner that starts a real child which exits with ``code``."""

    def spawn(_cmd, **_kwargs):
        return subprocess.Popen(
            [sys.executable, "-c", f"import sys; sys.exit({code})"],
            shell=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

    return spawn


def _child_sleeping(seconds: float):
    """A spawner that starts a real child which stays alive for ``seconds``."""

    def spawn(_cmd, **_kwargs):
        return subprocess.Popen(
            [sys.executable, "-c", f"import time; time.sleep({seconds})"],
            shell=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

    return spawn


def _await_exit(handle, timeout: float = 10.0) -> int | None:
    return handle.process.wait(timeout=timeout)


def test_real_child_exit_zero_restores_console_focus(tmp_path: Path):
    runner = DesktopSessionRunner(
        state_dir=tmp_path / "sessions", process_spawner=_child_exiting_with(0)
    )
    handle = runner.launch_session("steam-console")
    assert handle.status == "running"
    assert runner.current_focus == "steam-console"

    assert _await_exit(handle) == 0

    # The child is a zombie until polled: the runner must still observe the exit.
    session = runner.active_session
    assert session is not None
    assert session.status == "exited"
    assert session.exit_code == 0
    assert runner.current_focus == "uhome-console"

    events = [
        json.loads(line)
        for line in (tmp_path / "sessions" / "session_events.jsonl")
        .read_text(encoding="utf-8")
        .splitlines()
        if line
    ]
    names = [event["event"] for event in events]
    assert "session_exited" in names
    assert "focus_restored" in names


def test_real_child_non_zero_exit_is_a_failure_and_allows_relaunch(tmp_path: Path):
    runner = DesktopSessionRunner(
        state_dir=tmp_path / "sessions", process_spawner=_child_exiting_with(3)
    )
    handle = runner.launch_session("steam-console")
    assert _await_exit(handle) == 3

    session = runner.active_session
    assert session is not None
    assert session.status == "failed"
    assert session.exit_code == 3
    assert runner.current_focus == "uhome-console"

    # Error recovery: a failed session must not lock the runner out of a relaunch.
    relaunched = runner.launch_session(
        "steam-console", env_overrides={"HOMENOOK_TEST_RELAUNCH": "1"}
    )
    assert relaunched.session_id != handle.session_id
    assert relaunched.env == {"HOMENOOK_TEST_RELAUNCH": "1"}
    _await_exit(relaunched)


def test_dead_pid_without_a_handle_exits_without_raising(tmp_path: Path):
    """A session adopted from persisted state has no Popen handle at all."""

    fake = MagicMock()
    fake.pid = 99999999
    runner = DesktopSessionRunner(
        state_dir=tmp_path / "sessions",
        process_spawner=lambda *a, **kw: fake,
        is_alive_checker=lambda pid: False,
    )
    handle = runner.launch_session("thin-gui")
    handle.process = None  # adopted, not spawned by this process

    session = runner.active_session
    assert session is not None
    assert session.status == "exited"
    assert session.exit_code is None
    assert runner.current_focus == "uhome-console"


def test_duplicate_launch_rejected_while_the_child_runs(tmp_path: Path):
    runner = DesktopSessionRunner(
        state_dir=tmp_path / "sessions", process_spawner=_child_sleeping(30)
    )
    handle = runner.launch_session("steam-console")
    try:
        assert handle.process.poll() is None
        with pytest.raises(DuplicateSessionError):
            runner.launch_session("steam-console")
    finally:
        terminated = runner.terminate_session()
        assert terminated["status"] == "terminated"
        assert terminated["focus"] == "uhome-console"


def test_launch_requires_a_display_when_asked(tmp_path: Path, monkeypatch):
    monkeypatch.delenv("DISPLAY", raising=False)
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    runner = DesktopSessionRunner(
        state_dir=tmp_path / "sessions", process_spawner=_child_exiting_with(0)
    )

    with pytest.raises(DisplayEnvironmentError):
        runner.launch_session("steam-console", require_display=True)
    assert runner.active_session is None
    assert runner.current_focus == "uhome-console"

