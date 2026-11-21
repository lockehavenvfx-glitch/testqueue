"""Contract: the tq CLI surface and exit codes (sections 1 and 2).

Pueue is faked by monkeypatching functions on the `testqueue.pueue_api`
module, so cli.py must call them as `pueue_api.<name>(...)`.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any, Callable

import pytest

from testqueue import cli, jobs, pueue_api


class FakePueue:
    """In-memory stand-in for the daemon."""

    def __init__(self) -> None:
        self.tasks: dict[int, dict[str, Any]] = {}
        self.calls: list[tuple[Any, ...]] = []
        self.logs: dict[int, str] = {}
        self.next_id = 0
        self.down = False

    def _check(self) -> None:
        if self.down:
            raise pueue_api.DaemonUnreachable("daemon down")

    def task(self, task_id: int, group: str = "cpu", label: str = "demo", state: str = "queued",
             result: str | None = None, exit_code: int | None = None) -> None:
        done = state == "done"
        self.tasks[task_id] = {
            "id": task_id, "group": group, "label": label,
            "command": "& 'python' -m testqueue.runner tok", "path": "C:\\work",
            "state": state, "result": result, "exit_code": exit_code,
            "enqueued_at": None if state == "stashed" else "2026-11-21T09:00:00-08:00",
            "start": "2026-11-21T09:00:01-08:00" if state in ("running", "done") else None,
            "end": "2026-11-21T09:00:05-08:00" if done else None,
        }
        self.next_id = max(self.next_id, task_id + 1)

    # --- pueue_api surface ---
    def daemon_running(self) -> bool:
        return not self.down

    def add_stashed(self, group: str, label: str, cwd: Path, command: str) -> int:
        self._check()
        task_id = self.next_id
        self.calls.append(("add_stashed", group, label, Path(cwd), command))
        self.task(task_id, group=group, label=label, state="stashed")
        return task_id

    def enqueue(self, task_id: int) -> None:
        self._check()
        self.calls.append(("enqueue", task_id))
        self.tasks[task_id]["state"] = "queued"

    def status(self) -> dict[int, Any]:
        self._check()
        return {k: dict(v) for k, v in self.tasks.items()}

    def log_text(self, task_id: int) -> str:
        self._check()
        if task_id not in self.tasks:
            raise pueue_api.PueueError(f"no task {task_id}")
        return self.logs.get(task_id, "")

    def kill(self, task_id: int) -> None:
        self._check()
        self.calls.append(("kill", task_id))
        self.tasks[task_id].update(state="done", result="failed", exit_code=1)

    def remove(self, task_id: int) -> None:
        self._check()
        self.calls.append(("remove", task_id))
        del self.tasks[task_id]


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch) -> FakePueue:
    fake = FakePueue()
    for name in ("daemon_running", "add_stashed", "enqueue", "status", "log_text", "kill", "remove"):
        monkeypatch.setattr(pueue_api, name, getattr(fake, name))
    return fake


@pytest.fixture
def cfg(make_cfg: Callable[..., Any], monkeypatch: pytest.MonkeyPatch) -> Any:
    cfg = make_cfg({"status": {"max_finished": 2}})
    monkeypatch.setenv("TQ_CONFIG", str(cfg.source_path))
    return cfg


def spec_for(cfg: Any, job_id: int, *, project: str = "demo", lane: str = "cpu",
             command: list[str] | None = None, phase: str = "submitted") -> None:
    jobs.write_spec(
        cfg,
        {
            "job_id": job_id, "token": jobs.new_token(), "project": project, "lane": lane,
            "command": command or ["pytest", "-x", f"tests_{job_id}"], "shell": False,
            "cwd": "C:\\work", "submitted_at": jobs.now_iso(), "phase": phase,
        },
    )


def result_for(cfg: Any, job_id: int, **changes: Any) -> None:
    result: dict[str, Any] = {
        "schema_version": 1, "job_id": job_id, "project": "demo", "lane": "cpu",
        "command": ["pytest", "-x"], "command_line": "pytest -x", "shell": False,
        "cwd": "C:\\work", "submitted_at": jobs.now_iso(), "started_at": jobs.now_iso(),
        "ended_at": jobs.now_iso(), "duration_seconds": 4.2, "wait_seconds": 0.0,
        "exit_code": 1, "passed": False, "outcome": "failed", "message": "",
        "free_ram_mb": 5000, "free_vram_mb": None, "is_pytest": True,
        "failed_tests": ["tests/test_a.py::test_two"],
        "output_tail": ["E   assert 1 == 2", "1 failed, 1 passed in 0.03s"],
    }
    result.update(changes)
    jobs.write_result(cfg, result)  # type: ignore[arg-type]


# ---------------------------------------------------------------- submit


def test_submit_prints_only_the_id(cfg: Any, fake: FakePueue, capsys: pytest.CaptureFixture[str],
                                   tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    workdir = tmp_path / "proj dir"
    workdir.mkdir()
    monkeypatch.chdir(workdir)
    fake.task(4, state="done", result="success", exit_code=0)  # next id will be 5

    code = cli.main(["submit", "--lane", "gpu", "--project", "my-proj", "--", "pytest", "-x", "tests"])

    assert code == 0
    assert capsys.readouterr().out == "5\n"
    names = [call[0] for call in fake.calls]
    assert names == ["add_stashed", "enqueue"]
    _, group, label, cwd, command = fake.calls[0]
    assert (group, label) == ("gpu", "my-proj")
    assert cwd == workdir
    assert fake.calls[1] == ("enqueue", 5)

    spec = jobs.read_spec(cfg, 5)
    assert spec is not None
    assert spec["command"] == ["pytest", "-x", "tests"]
    assert spec["shell"] is False
    assert spec["project"] == "my-proj" and spec["lane"] == "gpu"
    assert Path(spec["cwd"]) == workdir
    assert spec["phase"] == "submitted"
    assert jobs.resolve_token(cfg, spec["token"]) == 5
    assert command == pueue_api.runner_command(sys.executable, spec["token"])


def test_submit_spec_exists_before_enqueue(cfg: Any, fake: FakePueue,
                                           monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[bool] = []
    original = fake.enqueue

    def checking_enqueue(task_id: int) -> None:
        seen.append(jobs.read_spec(cfg, task_id) is not None)
        original(task_id)

    monkeypatch.setattr(pueue_api, "enqueue", checking_enqueue)
    assert cli.main(["submit", "--lane", "cpu", "--project", "p", "--", "echo", "hi"]) == 0
    assert seen == [True]


def test_submit_clears_stale_result_for_reused_id(cfg: Any, fake: FakePueue) -> None:
    result_for(cfg, 0)
    assert cli.main(["submit", "--lane", "cpu", "--project", "p", "--", "echo", "hi"]) == 0
    assert jobs.read_result(cfg, 0) is None


def test_submit_shell_joins_command(cfg: Any, fake: FakePueue) -> None:
    code = cli.main(["submit", "--lane", "cpu", "--project", "p", "--shell", "--",
                     "pytest", "-x", "&&", "echo", "done"])
    assert code == 0
    spec = jobs.read_spec(cfg, 0)
    assert spec is not None
    assert spec["shell"] is True
    assert spec["command"] == ["pytest -x && echo done"]


def test_submit_keeps_dashed_arguments(cfg: Any, fake: FakePueue) -> None:
    cli.main(["submit", "--lane", "cpu", "--project", "p", "--",
              "python", "-m", "pytest", "--lane", "x", "--", "-k", "a"])
    spec = jobs.read_spec(cfg, 0)
    assert spec is not None
    assert spec["command"] == ["python", "-m", "pytest", "--lane", "x", "--", "-k", "a"]


@pytest.mark.parametrize(
    "argv",
    [
        ["submit", "--project", "p", "--", "echo"],                      # no lane
        ["submit", "--lane", "cpu", "--", "echo"],                       # no project
        ["submit", "--lane", "tpu", "--project", "p", "--", "echo"],     # bad lane
        ["submit", "--lane", "cpu", "--project", "bad name", "--", "echo"],
        ["submit", "--lane", "cpu", "--project", "p"],                   # no command
        ["submit", "--lane", "cpu", "--project", "p", "--"],             # empty command
        ["result"],
        ["result", "abc"],
        ["cancel"],
        ["log"],
        ["frobnicate"],
        [],
    ],
)
def test_usage_errors_exit_2(cfg: Any, fake: FakePueue, argv: list[str]) -> None:
    try:
        code = cli.main(argv)
    except SystemExit as exc:  # argparse may exit by itself
        code = exc.code  # type: ignore[assignment]
    assert code == 2
    assert fake.calls == []


def test_daemon_down_exit_3(cfg: Any, fake: FakePueue, capsys: pytest.CaptureFixture[str]) -> None:
    fake.down = True
    for argv in (["submit", "--lane", "cpu", "--project", "p", "--", "echo"], ["status"],
                 ["cancel", "1"], ["log", "1"]):
        assert cli.main(argv) == 3
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "tq:" in captured.err and "Test Queue" in captured.err


def test_bad_config_exit_2(fake: FakePueue, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                           capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setenv("TQ_CONFIG", str(tmp_path / "missing.yaml"))
    assert cli.main(["status"]) == 2
    assert "tq:" in capsys.readouterr().err


# ---------------------------------------------------------------- status


def populate(cfg: Any, fake: FakePueue) -> None:
    fake.task(1, group="gpu", label="alpha", state="done", result="success", exit_code=0)
    fake.task(2, group="cpu", label="beta", state="done", result="failed", exit_code=3)
    fake.task(3, group="gpu", label="alpha", state="running")
    fake.task(4, group="gpu", label="beta", state="running")
    fake.task(5, group="cpu", label="alpha", state="queued")
    fake.task(6, group="cpu", label="beta", state="done", result="failed", exit_code=1)
    fake.task(7, group="default", label="other", state="queued")  # not ours
    for job_id, project, lane in ((1, "alpha", "gpu"), (2, "beta", "cpu"), (3, "alpha", "gpu"),
                                  (4, "beta", "gpu"), (5, "alpha", "cpu"), (6, "beta", "cpu")):
        spec_for(cfg, job_id, project=project, lane=lane,
                 phase="waiting_resources" if job_id == 4 else "running")
    result_for(cfg, 6, outcome="cancelled", exit_code=None, project="beta")


def test_status_json(cfg: Any, fake: FakePueue, capsys: pytest.CaptureFixture[str]) -> None:
    populate(cfg, fake)
    assert cli.main(["status", "--json"]) == 0
    rows = json.loads(capsys.readouterr().out)
    assert [row["job_id"] for row in sorted(rows, key=lambda r: r["job_id"])] == [1, 2, 3, 4, 5, 6]
    by_id = {row["job_id"]: row for row in rows}
    for row in rows:
        assert set(row) == {"job_id", "lane", "project", "state", "exit_code", "command_line",
                            "cwd", "started_at", "ended_at"}
    assert {i: by_id[i]["state"] for i in by_id} == {
        1: "passed", 2: "failed", 3: "running", 4: "waiting", 5: "queued", 6: "cancelled",
    }
    assert by_id[2]["exit_code"] == 3
    assert by_id[1]["lane"] == "gpu" and by_id[1]["project"] == "alpha"
    assert by_id[3]["command_line"] == "pytest -x tests_3"
    assert by_id[5]["started_at"] is None and by_id[3]["ended_at"] is None


def test_status_project_filter(cfg: Any, fake: FakePueue, capsys: pytest.CaptureFixture[str]) -> None:
    populate(cfg, fake)
    assert cli.main(["status", "--project", "alpha", "--json"]) == 0
    rows = json.loads(capsys.readouterr().out)
    assert sorted(row["job_id"] for row in rows) == [1, 3, 5]


def test_status_text(cfg: Any, fake: FakePueue, capsys: pytest.CaptureFixture[str]) -> None:
    populate(cfg, fake)
    assert cli.main(["status"]) == 0
    out = capsys.readouterr().out
    for word in ("running", "waiting", "queued", "failed", "cancelled"):
        assert word in out
    assert "pytest -x tests_3" in out
    assert "testqueue.runner" not in out  # the wrapper command is never shown
    assert "other" not in out  # tasks outside our lanes are hidden
    # max_finished is 2: the oldest finished job (1) is dropped from the text view
    assert "tests_6" in out and "tests_2" in out and "tests_1" not in out


def test_status_all_shows_every_finished_job(cfg: Any, fake: FakePueue,
                                             capsys: pytest.CaptureFixture[str]) -> None:
    populate(cfg, fake)
    assert cli.main(["status", "--all"]) == 0
    assert "tests_1" in capsys.readouterr().out


def test_status_empty_queue(cfg: Any, fake: FakePueue, capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["status"]) == 0
    assert capsys.readouterr().out.strip() != ""


# ---------------------------------------------------------------- result


def test_result_summary_is_short(cfg: Any, fake: FakePueue, capsys: pytest.CaptureFixture[str]) -> None:
    fake.task(2, state="done", result="failed", exit_code=1)
    result_for(cfg, 2)
    assert cli.main(["result", "2"]) == 0  # exit 0 even though the job failed
    out = capsys.readouterr().out
    assert "failed" in out
    assert "tests/test_a.py::test_two" in out
    assert "1 failed, 1 passed in 0.03s" in out
    assert "pytest -x" in out
    assert len(out.splitlines()) <= cfg.log_tail_lines + 15


def test_result_json_is_the_file(cfg: Any, fake: FakePueue, capsys: pytest.CaptureFixture[str]) -> None:
    result_for(cfg, 2)
    assert cli.main(["result", "2", "--json"]) == 0
    assert json.loads(capsys.readouterr().out) == jobs.read_result(cfg, 2)


def test_result_works_without_daemon_when_file_exists(cfg: Any, fake: FakePueue) -> None:
    result_for(cfg, 2)
    fake.down = True
    assert cli.main(["result", "2"]) == 0


@pytest.mark.parametrize("state", ["stashed", "queued", "running"])
def test_result_not_ready_exit_5(cfg: Any, fake: FakePueue, state: str,
                                 capsys: pytest.CaptureFixture[str]) -> None:
    fake.task(3, state=state)
    spec_for(cfg, 3)
    assert cli.main(["result", "3"]) == 5
    captured = capsys.readouterr()
    assert "3" in captured.out + captured.err


def test_result_unknown_exit_4(cfg: Any, fake: FakePueue) -> None:
    assert cli.main(["result", "404"]) == 4


def test_result_synthesized_when_runner_died(cfg: Any, fake: FakePueue,
                                             capsys: pytest.CaptureFixture[str]) -> None:
    fake.task(8, group="gpu", label="alpha", state="done", result="failed", exit_code=1)
    fake.logs[8] = "partial output\nthen nothing\n"
    spec_for(cfg, 8, project="alpha", lane="gpu")
    assert cli.main(["result", "8"]) == 0
    result = jobs.read_result(cfg, 8)
    assert result is not None
    jobs.validate_result(result)
    assert result["outcome"] == "runner_error" and result["passed"] is False
    assert result["project"] == "alpha" and result["lane"] == "gpu"
    assert result["output_tail"][-1] == "then nothing"
    assert "runner_error" in capsys.readouterr().out


# ---------------------------------------------------------------- log


def test_log_prints_full_output(cfg: Any, fake: FakePueue, capsys: pytest.CaptureFixture[str]) -> None:
    fake.task(2, state="done", result="success", exit_code=0)
    fake.logs[2] = "\n".join(f"line {i}" for i in range(500)) + "\n"
    assert cli.main(["log", "2"]) == 0
    out = capsys.readouterr().out
    assert "line 0" in out and "line 499" in out


def test_log_unknown_exit_4(cfg: Any, fake: FakePueue) -> None:
    assert cli.main(["log", "404"]) == 4


# ---------------------------------------------------------------- cancel


def test_cancel_queued_removes_and_records(cfg: Any, fake: FakePueue) -> None:
    fake.task(5, group="cpu", label="alpha", state="queued")
    spec_for(cfg, 5, project="alpha")
    assert cli.main(["cancel", "5"]) == 0
    assert fake.calls == [("remove", 5)]
    result = jobs.read_result(cfg, 5)
    assert result is not None
    jobs.validate_result(result)
    assert result["outcome"] == "cancelled"
    assert result["exit_code"] is None and result["passed"] is False
    assert result["project"] == "alpha"


def test_cancel_running_kills_and_records(cfg: Any, fake: FakePueue) -> None:
    fake.task(3, group="gpu", label="alpha", state="running")
    spec_for(cfg, 3, project="alpha", lane="gpu")
    assert cli.main(["cancel", "3"]) == 0
    assert fake.calls == [("kill", 3)]
    result = jobs.read_result(cfg, 3)
    assert result is not None and result["outcome"] == "cancelled"
    assert result["lane"] == "gpu"


def test_cancel_finished_changes_nothing(cfg: Any, fake: FakePueue) -> None:
    fake.task(2, state="done", result="failed", exit_code=1)
    result_for(cfg, 2)
    before = jobs.read_result(cfg, 2)
    assert cli.main(["cancel", "2"]) == 0
    assert fake.calls == []
    assert jobs.read_result(cfg, 2) == before


def test_cancel_unknown_exit_4(cfg: Any, fake: FakePueue) -> None:
    assert cli.main(["cancel", "404"]) == 4
    assert fake.calls == []


def test_cancel_ignores_tasks_outside_our_lanes(cfg: Any, fake: FakePueue) -> None:
    fake.task(7, group="default", label="other", state="running")
    assert cli.main(["cancel", "7"]) == 4
    assert fake.calls == []


# ---------------------------------------------------------------- misc


def test_version(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        cli.main(["--version"])
    assert exc.value.code == 0
    assert capsys.readouterr().out.strip() != ""


def test_submit_does_not_wait(cfg: Any, fake: FakePueue) -> None:
    """submit must never call status/log or anything that waits on the job."""
    def boom(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("submit must not poll the queue")

    import testqueue.pueue_api as api
    saved = api.status
    api.status = boom  # type: ignore[assignment]
    try:
        assert cli.main(["submit", "--lane", "cpu", "--project", "p", "--", "echo", "hi"]) == 0
    finally:
        api.status = saved
    assert os.environ.get("TQ_CONFIG")
