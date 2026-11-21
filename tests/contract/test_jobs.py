"""Contract: job spec files and the result-file schema (sections 4 and 5)."""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any

import pytest

from testqueue import jobs

RESULT_KEYS = {
    "schema_version": int,
    "job_id": int,
    "project": str,
    "lane": str,
    "command": list,
    "command_line": str,
    "shell": bool,
    "cwd": str,
    "submitted_at": (str, type(None)),
    "started_at": (str, type(None)),
    "ended_at": str,
    "duration_seconds": (int, float),
    "wait_seconds": (int, float),
    "exit_code": (int, type(None)),
    "passed": bool,
    "outcome": str,
    "message": str,
    "free_ram_mb": (int, type(None)),
    "free_vram_mb": (int, type(None)),
    "is_pytest": bool,
    "failed_tests": list,
    "output_tail": list,
}


def make_spec(job_id: int = 7, **changes: Any) -> Any:
    spec = {
        "job_id": job_id,
        "token": jobs.new_token(),
        "project": "demo",
        "lane": "cpu",
        "command": ["python", "-c", "print(1)"],
        "shell": False,
        "cwd": "C:\\work",
        "submitted_at": jobs.now_iso(),
        "phase": "submitted",
    }
    spec.update(changes)
    return spec


def make_result(job_id: int = 7, **changes: Any) -> Any:
    result = {
        "schema_version": 1,
        "job_id": job_id,
        "project": "demo",
        "lane": "cpu",
        "command": ["python", "-c", "print(1)"],
        "command_line": "python -c print(1)",
        "shell": False,
        "cwd": "C:\\work",
        "submitted_at": jobs.now_iso(),
        "started_at": jobs.now_iso(),
        "ended_at": jobs.now_iso(),
        "duration_seconds": 0.5,
        "wait_seconds": 0.0,
        "exit_code": 0,
        "passed": True,
        "outcome": "passed",
        "message": "",
        "free_ram_mb": 1000,
        "free_vram_mb": None,
        "is_pytest": False,
        "failed_tests": [],
        "output_tail": ["1"],
    }
    result.update(changes)
    return result


def test_outcomes_constant() -> None:
    assert set(jobs.OUTCOMES) == {
        "passed",
        "failed",
        "resources_timeout",
        "cancelled",
        "runner_error",
    }


def test_now_iso_has_offset() -> None:
    parsed = datetime.fromisoformat(jobs.now_iso())
    assert parsed.tzinfo is not None


def test_tokens_are_unique_and_filename_safe() -> None:
    a, b = jobs.new_token(), jobs.new_token()
    assert a != b
    assert a.isalnum()


def test_command_line_display() -> None:
    assert jobs.command_line(["pytest", "-x", "tests"], False) == "pytest -x tests"
    assert jobs.command_line(["pytest -x && echo done"], True) == "pytest -x && echo done"
    shown = jobs.command_line(["python", "-c", "print('a b')"], False)
    assert shown.startswith("python -c ")
    assert "print('a b')" in shown


def test_paths(cfg: Any) -> None:
    assert jobs.spec_path(cfg, 12) == cfg.jobs_dir / "12.json"
    assert jobs.result_path(cfg, 12) == cfg.results_dir / "12.json"


def test_spec_round_trip_and_token(cfg: Any) -> None:
    spec = make_spec(job_id=3)
    path = jobs.write_spec(cfg, spec)
    assert path == cfg.jobs_dir / "3.json"
    assert jobs.read_spec(cfg, 3) == spec
    assert jobs.resolve_token(cfg, spec["token"]) == 3
    assert (cfg.jobs_dir / "tokens" / spec["token"]).is_file()


def test_read_spec_missing_is_none(cfg: Any) -> None:
    assert jobs.read_spec(cfg, 999) is None


def test_resolve_unknown_token_raises(cfg: Any) -> None:
    with pytest.raises(jobs.JobFileError):
        jobs.resolve_token(cfg, "deadbeef")


def test_remove_token(cfg: Any) -> None:
    spec = make_spec(job_id=4)
    jobs.write_spec(cfg, spec)
    jobs.remove_token(cfg, spec["token"])
    jobs.remove_token(cfg, spec["token"])  # second call is a no-op
    with pytest.raises(jobs.JobFileError):
        jobs.resolve_token(cfg, spec["token"])
    assert jobs.read_spec(cfg, 4) is not None


def test_set_phase(cfg: Any) -> None:
    jobs.write_spec(cfg, make_spec(job_id=5))
    jobs.set_phase(cfg, 5, "waiting_resources")
    spec = jobs.read_spec(cfg, 5)
    assert spec is not None and spec["phase"] == "waiting_resources"


def test_result_round_trip(cfg: Any) -> None:
    result = make_result(job_id=9)
    path = jobs.write_result(cfg, result)
    assert path == cfg.results_dir / "9.json"
    assert jobs.read_result(cfg, 9) == result
    on_disk = json.loads(path.read_text(encoding="utf-8"))
    assert set(on_disk) == set(RESULT_KEYS)
    for key, kind in RESULT_KEYS.items():
        assert isinstance(on_disk[key], kind), key


def test_result_write_leaves_no_temp_files(cfg: Any) -> None:
    jobs.write_result(cfg, make_result(job_id=9))
    assert [p.name for p in cfg.results_dir.iterdir()] == ["9.json"]


def test_read_result_missing_is_none(cfg: Any) -> None:
    assert jobs.read_result(cfg, 12345) is None


def test_delete_result(cfg: Any) -> None:
    jobs.write_result(cfg, make_result(job_id=2))
    jobs.delete_result(cfg, 2)
    jobs.delete_result(cfg, 2)  # no error when absent
    assert jobs.read_result(cfg, 2) is None


def test_validate_accepts_good_result() -> None:
    jobs.validate_result(make_result())
    jobs.validate_result(
        make_result(outcome="cancelled", passed=False, exit_code=None, started_at=None)
    )


@pytest.mark.parametrize("key", sorted(RESULT_KEYS))
def test_validate_rejects_missing_key(key: str) -> None:
    result = make_result()
    del result[key]
    with pytest.raises(ValueError, match=key):
        jobs.validate_result(result)


@pytest.mark.parametrize(
    "changes,named",
    [
        ({"outcome": "exploded"}, "outcome"),
        ({"lane": "tpu"}, "lane"),
        ({"job_id": "7"}, "job_id"),
        ({"failed_tests": "test_a"}, "failed_tests"),
        ({"output_tail": [1, 2]}, "output_tail"),
        ({"passed": True, "outcome": "failed"}, "passed"),
        ({"schema_version": 2}, "schema_version"),
        ({"extra_key": 1}, "extra_key"),
    ],
)
def test_validate_rejects_bad_values(changes: dict[str, Any], named: str) -> None:
    with pytest.raises(ValueError, match=named):
        jobs.validate_result(make_result(**changes))


def test_write_result_validates(cfg: Any) -> None:
    with pytest.raises(ValueError):
        jobs.write_result(cfg, make_result(outcome="exploded"))
    assert jobs.read_result(cfg, 7) is None
