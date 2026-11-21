"""Contract: the launcher is idempotent (section 6, launcher.py). Pueue is faked."""

from __future__ import annotations

from typing import Any, Callable

import pytest

from testqueue import launcher, pueue_api


class FakeDaemon:
    def __init__(self, running: bool, groups: dict[str, int], comes_up: bool = True) -> None:
        self.running = running
        self.comes_up = comes_up
        self.group_map = dict(groups)
        self.starts = 0
        self.ensure_calls: list[tuple[str, int]] = []

    def daemon_running(self) -> bool:
        return self.running

    def start_daemon(self) -> None:
        self.starts += 1
        if self.comes_up:
            self.running = True

    def ensure_group(self, name: str, parallel: int) -> None:
        self.ensure_calls.append((name, parallel))
        self.group_map[name] = parallel

    def groups(self) -> dict[str, int]:
        return dict(self.group_map)


def install(monkeypatch: pytest.MonkeyPatch, daemon: FakeDaemon) -> None:
    for name in ("daemon_running", "start_daemon", "ensure_group", "groups"):
        monkeypatch.setattr(pueue_api, name, getattr(daemon, name))
    monkeypatch.setattr(launcher.time, "sleep", lambda seconds: None)


@pytest.fixture
def cfg(make_cfg: Callable[..., Any], monkeypatch: pytest.MonkeyPatch) -> Any:
    cfg = make_cfg({"lanes": {"cpu": {"parallel": 3}}, "daemon": {"start_timeout_seconds": 1}})
    monkeypatch.setenv("TQ_CONFIG", str(cfg.source_path))
    return cfg


def test_starts_daemon_when_down(cfg: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    daemon = FakeDaemon(running=False, groups={"default": 1})
    install(monkeypatch, daemon)
    assert launcher.main(["--no-watch"]) == 0
    assert daemon.starts == 1
    assert daemon.group_map["gpu"] == 1
    assert daemon.group_map["cpu"] == 3


def test_second_run_starts_nothing(cfg: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    daemon = FakeDaemon(running=False, groups={"default": 1})
    install(monkeypatch, daemon)
    assert launcher.main(["--no-watch"]) == 0
    assert launcher.main(["--no-watch"]) == 0
    assert daemon.starts == 1
    assert daemon.group_map == {"default": 1, "gpu": 1, "cpu": 3}


def test_ensure_running_reports_whether_it_started(cfg: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    daemon = FakeDaemon(running=False, groups={})
    install(monkeypatch, daemon)
    assert launcher.ensure_running(cfg) is True
    assert launcher.ensure_running(cfg) is False
    assert daemon.starts == 1


def test_lanes_follow_config(cfg: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    daemon = FakeDaemon(running=True, groups={"default": 1, "gpu": 1, "cpu": 1})
    install(monkeypatch, daemon)
    launcher.ensure_lanes(cfg)
    assert daemon.group_map["cpu"] == 3
    assert daemon.group_map["default"] == 1  # other groups untouched
    assert {name for name, _ in daemon.ensure_calls} <= {"gpu", "cpu"}


def test_daemon_that_never_answers_exit_3(cfg: Any, monkeypatch: pytest.MonkeyPatch,
                                          capsys: pytest.CaptureFixture[str]) -> None:
    daemon = FakeDaemon(running=False, groups={}, comes_up=False)
    install(monkeypatch, daemon)
    ticks = iter(range(0, 1000))
    monkeypatch.setattr(launcher.time, "monotonic", lambda: float(next(ticks)))
    assert launcher.main(["--no-watch"]) == 3
    assert daemon.starts == 1
    assert "tq:" in capsys.readouterr().err


def test_watch_hands_over_to_status(cfg: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    daemon = FakeDaemon(running=True, groups={"default": 1})
    install(monkeypatch, daemon)
    seen: list[list[str]] = []

    def fake_cli_main(argv: list[str]) -> int:
        seen.append(argv)
        return 0

    from testqueue import cli

    monkeypatch.setattr(cli, "main", fake_cli_main)
    assert launcher.main([]) == 0
    assert seen == [["status", "--watch"]]
