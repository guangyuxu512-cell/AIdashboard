from types import SimpleNamespace

import pytest

from siyu_guard import autostart


def test_periodic_recovery_creates_limited_interactive_task_without_overwriting(monkeypatch):
    calls = []
    monkeypatch.setattr(autostart, "value_name", lambda: "SiyuWatchdog-test")
    monkeypatch.setattr(autostart, "peer_command", lambda _: ["C:/guard.exe", "--sentinel"])
    def run(command, **_):
        calls.append(command)
        return SimpleNamespace(returncode=1 if "/Query" in command else 0, stdout=b"")
    monkeypatch.setattr(autostart.subprocess, "run", run)
    autostart.enable_periodic_recovery()
    assert calls[1][1:] == ["/Create", "/TN", "SiyuWatchdog-test-Recovery", "/SC", "MINUTE", "/MO", "2",
                            "/TR", "C:/guard.exe --sentinel", "/RL", "LIMITED", "/IT"]
    assert "/F" not in calls[1]


def test_periodic_recovery_refuses_to_replace_a_different_existing_task(monkeypatch):
    monkeypatch.setattr(autostart, "value_name", lambda: "SiyuWatchdog-test")
    monkeypatch.setattr(autostart, "peer_command", lambda _: ["C:/guard.exe", "--sentinel"])
    xml = b"""<Task><Principals><Principal><RunLevel>LeastPrivilege</RunLevel><LogonType>InteractiveToken</LogonType>
    </Principal></Principals><Triggers><TimeTrigger><Repetition><Interval>PT2M</Interval></Repetition></TimeTrigger></Triggers>
    <Actions><Exec><Command>C:/other.exe</Command><Arguments>--sentinel</Arguments></Exec></Actions></Task>"""
    calls = []
    monkeypatch.setattr(autostart.subprocess, "run", lambda command, **_: calls.append(command) or SimpleNamespace(returncode=0, stdout=xml))
    with pytest.raises(RuntimeError):
        autostart.enable_periodic_recovery()
    assert len(calls) == 1 and "/Query" in calls[0]


def test_periodic_recovery_accepts_windows_default_limited_run_level(monkeypatch):
    monkeypatch.setattr(autostart, "value_name", lambda: "SiyuWatchdog-test")
    monkeypatch.setattr(autostart, "peer_command", lambda _: ["C:/guard.exe", "--sentinel"])
    xml = b"""<Task><Principals><Principal><LogonType>InteractiveToken</LogonType></Principal></Principals>
    <Triggers><TimeTrigger><Repetition><Interval>PT2M</Interval></Repetition></TimeTrigger></Triggers>
    <Actions><Exec><Command>C:/guard.exe</Command><Arguments>--sentinel</Arguments></Exec></Actions></Task>"""
    calls = []
    monkeypatch.setattr(autostart.subprocess, "run", lambda command, **_: calls.append(command) or SimpleNamespace(returncode=0, stdout=xml))
    autostart.enable_periodic_recovery()
    assert len(calls) == 1
