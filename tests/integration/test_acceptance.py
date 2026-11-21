"""Acceptance checks against the live Pueue daemon. Trivial jobs only.

Run with:  .venv\\Scripts\\python -m pytest tests/integration -q -s

Every job is submitted through the real `tq` console script with TQ_CONFIG
pointing at a temporary config (thresholds 0), so nothing here depends on
the machine's real free RAM or VRAM. Jobs submitted here are cancelled or
left finished; nothing else in the queue is touched.
"""

from __future__ import annotations

import copy
import json
import os
import shutil
import subprocess
import sys
import textwrap
import time
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
import yaml

from conftest import BASE_CONFIG, deep_update

pytestmark = pytest.mark.integration

TQ = shutil.which("tq") or "tq"
PROJECT = "tq-acceptance"


@pytest.fixture
def env(tmp_path: Path) -> dict[str, str]:
    return make_env(tmp_path, {})


def make_env(tmp_path: Path, overrides: dict[str, Any], name: str = "config.yaml") -> dict[str, str]:
    data = deep_update(copy.deepcopy(BASE_CONFIG), overrides)
    path = tmp_path / name
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    env = dict(os.environ)
    env["TQ_CONFIG"] = str(path)
    return env


def tq(env: dict[str, str], *args: str, cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run([TQ, *args], env=env, cwd=cwd, capture_output=True, text=True, timeout=60)


def submit(env: dict[str, str], lane: str, *command: str, cwd: Path | None = None) -> int:
    done = tq(env, "submit", "--lane", lane, "--project", PROJECT, "--", *command, cwd=cwd)
    assert done.returncode == 0, done.stderr
    return int(done.stdout.strip())


def wait_result(env: dict[str, str], job_id: int, timeout: float = 90) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        done = tq(env, "result", str(job_id), "--json")
        if done.returncode == 0:
            return json.loads(done.stdout)  # type: ignore[no-any-return]
        assert done.returncode == 5, (done.returncode, done.stderr)
        time.sleep(1)
    raise AssertionError(f"job {job_id} did not finish in {timeout}s")


def py(code: str) -> tuple[str, ...]:
    return (sys.executable, "-c", code)


def test_1_gpu_lane_is_serial(env: dict[str, str]) -> None:
    ids = [submit(env, "gpu", *py(f"import time; print('job {n}'); time.sleep(3)")) for n in range(3)]
    results = [wait_result(env, job_id) for job_id in ids]
    spans = sorted(
        (datetime.fromisoformat(r["started_at"]), datetime.fromisoformat(r["ended_at"]), r["job_id"])
        for r in results
    )
    print()
    for start, end, job_id in spans:
        print(f"  job {job_id}: start {start:%H:%M:%S.%f} end {end:%H:%M:%S.%f}")
    assert all(r["outcome"] == "passed" for r in results)
    for (_, earlier_end, _), (later_start, _, _) in zip(spans, spans[1:]):
        assert later_start >= earlier_end, "gpu lane jobs overlapped"


def test_2_failing_job(env: dict[str, str]) -> None:
    job_id = submit(env, "cpu", *py("import sys; print('about to fail'); sys.exit(3)"))
    result = wait_result(env, job_id)
    assert result["outcome"] == "failed" and result["exit_code"] == 3
    assert "about to fail" in result["output_tail"]
    rows = json.loads(tq(env, "status", "--project", PROJECT, "--json").stdout)
    row = next(r for r in rows if r["job_id"] == job_id)
    assert row["state"] == "failed" and row["exit_code"] == 3
    summary = tq(env, "result", str(job_id)).stdout
    print("\n" + summary)
    assert "3" in summary and "about to fail" in summary
    assert "about to fail" in tq(env, "log", str(job_id)).stdout


def test_3_pytest_failure_is_named(env: dict[str, str], tmp_path: Path) -> None:
    project = tmp_path / "fakeproj"
    project.mkdir()
    (project / "test_tiny.py").write_text(
        textwrap.dedent(
            """
            def test_fine():
                assert True

            def test_broken():
                assert 1 == 2
            """
        ),
        encoding="utf-8",
    )
    job_id = submit(env, "cpu", sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider",
                    "test_tiny.py", cwd=project)
    result = wait_result(env, job_id)
    print("\n" + json.dumps(result, indent=1))
    assert result["is_pytest"] is True
    assert result["failed_tests"] == ["test_tiny.py::test_broken"]
    assert Path(result["cwd"]) == project


def test_4_submit_is_fast_when_lane_is_busy(env: dict[str, str]) -> None:
    blocker = submit(env, "cpu", *py("import time; time.sleep(20)"))
    try:
        started = time.monotonic()
        queued = submit(env, "cpu", *py("print('later')"))
        elapsed = time.monotonic() - started
        print(f"\n  tq submit returned in {elapsed:.2f}s while the lane was busy")
        assert elapsed < 3
        assert tq(env, "result", str(queued)).returncode == 5  # still waiting behind the blocker
    finally:
        tq(env, "cancel", str(queued))
        tq(env, "cancel", str(blocker))
    assert wait_result(env, blocker)["outcome"] == "cancelled"
    assert wait_result(env, queued)["outcome"] == "cancelled"


def test_5_resources_never_freed(tmp_path: Path) -> None:
    env = make_env(
        tmp_path,
        {
            "resources": {"min_free_ram_mb": 999_999_999, "poll_interval_seconds": 1},
            "lanes": {"cpu": {"wait_timeout_seconds": 3}},
        },
    )
    marker = tmp_path / "started.txt"
    job_id = submit(env, "cpu", *py(f"open(r'{marker}', 'w').close()"))
    result = wait_result(env, job_id)
    print("\n" + tq(env, "result", str(job_id)).stdout)
    assert result["outcome"] == "resources_timeout"
    assert result["exit_code"] == 75
    assert result["message"].startswith("resources never freed")
    assert not marker.exists()


def test_cancel_running_job_stops_the_command(env: dict[str, str], tmp_path: Path) -> None:
    marker = tmp_path / "survived.txt"
    code = f"import time; time.sleep(8); open(r'{marker}', 'w').close()"
    job_id = submit(env, "cpu", *py(code))
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        rows = json.loads(tq(env, "status", "--project", PROJECT, "--json").stdout)
        if any(r["job_id"] == job_id and r["state"] == "running" for r in rows):
            break
        time.sleep(0.5)
    assert tq(env, "cancel", str(job_id)).returncode == 0
    assert wait_result(env, job_id)["outcome"] == "cancelled"
    time.sleep(10)
    assert not marker.exists(), "the command kept running after tq cancel"
