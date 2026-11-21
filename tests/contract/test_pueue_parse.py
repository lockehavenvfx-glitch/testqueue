"""Contract: parsing real Pueue 4.0.5 JSON (captured on this machine, envs stripped)."""

from __future__ import annotations

from pathlib import Path

import pytest

from testqueue import pueue_api

FIXTURES = Path(__file__).parent / "fixtures"
TASK_KEYS = {
    "id",
    "group",
    "label",
    "command",
    "path",
    "state",
    "result",
    "exit_code",
    "enqueued_at",
    "start",
    "end",
}


@pytest.fixture
def tasks() -> dict[int, pueue_api.TaskInfo]:
    text = (FIXTURES / "pueue_status_sample.json").read_text(encoding="utf-8")
    return pueue_api.parse_status_json(text)


def test_all_tasks_parsed_with_int_keys(tasks: dict[int, pueue_api.TaskInfo]) -> None:
    assert sorted(tasks) == [0, 1, 2, 3, 4, 5]
    for task_id, task in tasks.items():
        assert set(task) == TASK_KEYS
        assert task["id"] == task_id
        assert task["group"] == "tqprobe"


def test_success(tasks: dict[int, pueue_api.TaskInfo]) -> None:
    task = tasks[0]
    assert (task["state"], task["result"], task["exit_code"]) == ("done", "success", 0)
    assert task["label"] == "projA"
    assert task["command"] == "echo ok"
    assert task["start"] and task["end"] and task["enqueued_at"]


def test_failed_with_exit_code(tasks: dict[int, pueue_api.TaskInfo]) -> None:
    task = tasks[1]
    assert (task["state"], task["result"], task["exit_code"]) == ("done", "failed", 3)
    assert task["label"] == "projB"


def test_running(tasks: dict[int, pueue_api.TaskInfo]) -> None:
    task = tasks[3]
    assert task["state"] == "running"
    assert task["result"] is None and task["exit_code"] is None
    assert task["start"] is not None and task["end"] is None


def test_queued(tasks: dict[int, pueue_api.TaskInfo]) -> None:
    task = tasks[4]
    assert task["state"] == "queued"
    assert task["start"] is None and task["end"] is None
    assert task["enqueued_at"] is not None


def test_stashed(tasks: dict[int, pueue_api.TaskInfo]) -> None:
    task = tasks[5]
    assert task["state"] == "stashed"
    assert task["start"] is None and task["enqueued_at"] is None


def test_string_results_are_lowercased() -> None:
    text = (
        '{"tasks":{"8":{"id":8,"command":"x","path":"C:\\\\","group":"gpu","label":null,'
        '"status":{"Done":{"enqueued_at":"a","start":"b","end":"c","result":"Killed"}}}},'
        '"groups":{}}'
    )
    task = pueue_api.parse_status_json(text)[8]
    assert (task["state"], task["result"], task["exit_code"]) == ("done", "killed", None)
    assert task["label"] == ""


def test_bad_json_raises_pueue_error() -> None:
    with pytest.raises(pueue_api.PueueError):
        pueue_api.parse_status_json("not json")


def test_parse_groups() -> None:
    text = (
        '{"default":{"status":"Running","parallel_tasks":1},'
        '"cpu":{"status":"Running","parallel_tasks":3}}'
    )
    assert pueue_api.parse_groups_json(text) == {"default": 1, "cpu": 3}


def test_runner_command_is_powershell_safe() -> None:
    cmd = pueue_api.runner_command(r"C:\Program Files\Py thon\python.exe", "abc123")
    assert cmd.startswith("& '")
    assert r"'C:\Program Files\Py thon\python.exe'" in cmd
    assert cmd.endswith("-m testqueue.runner abc123")


def test_daemon_unreachable_is_a_pueue_error() -> None:
    assert issubclass(pueue_api.DaemonUnreachable, pueue_api.PueueError)


def test_installed_pueue_is_found() -> None:
    assert Path(pueue_api.pueue_exe()).name.lower().startswith("pueue")
