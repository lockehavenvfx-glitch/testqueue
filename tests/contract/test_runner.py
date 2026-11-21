"""Contract: the job runner (section 6, runner.py). Real tiny subprocesses, fake probes."""

from __future__ import annotations

import io
import sys
import textwrap
from pathlib import Path
from typing import Any, Callable

from testqueue import exit_codes, jobs, runner

PLENTY = 10**9


def submit_spec(cfg: Any, command: list[str], *, job_id: int = 1, lane: str = "cpu",
                shell: bool = False, cwd: Path | None = None) -> str:
    token = jobs.new_token()
    jobs.write_spec(
        cfg,
        {
            "job_id": job_id,
            "token": token,
            "project": "demo",
            "lane": lane,
            "command": command,
            "shell": shell,
            "cwd": str(cwd or cfg.source_path.parent),
            "submitted_at": jobs.now_iso(),
            "phase": "submitted",
        },
    )
    return token


def run(cfg: Any, token: str, **kwargs: Any) -> tuple[int, str]:
    out = io.BytesIO()
    kwargs.setdefault("ram_probe", lambda: PLENTY)
    kwargs.setdefault("vram_probe", lambda: PLENTY)
    kwargs.setdefault("sleep", lambda seconds: None)
    code = runner.run_job(token, cfg, out=out, **kwargs)
    return code, out.getvalue().decode("utf-8", errors="replace")


def py(code: str) -> list[str]:
    return [sys.executable, "-c", code]


def test_passing_job(cfg: Any) -> None:
    token = submit_spec(cfg, py("print('hello from job')"))
    code, output = run(cfg, token)
    assert code == 0
    assert "hello from job" in output
    result = jobs.read_result(cfg, 1)
    assert result is not None
    jobs.validate_result(result)
    assert result["outcome"] == "passed" and result["passed"] is True
    assert result["exit_code"] == 0
    assert result["project"] == "demo" and result["lane"] == "cpu"
    assert result["output_tail"] == ["hello from job"]
    assert result["is_pytest"] is False and result["failed_tests"] == []
    assert result["started_at"] is not None
    assert result["duration_seconds"] >= 0
    assert result["wait_seconds"] == 0
    assert result["free_ram_mb"] == PLENTY
    assert result["free_vram_mb"] is None


def test_failing_job_keeps_exit_code_and_stderr(cfg: Any) -> None:
    token = submit_spec(
        cfg, py("import sys; print('to stdout'); print('to stderr', file=sys.stderr); sys.exit(3)")
    )
    code, output = run(cfg, token)
    assert code == 3
    assert "to stdout" in output and "to stderr" in output
    result = jobs.read_result(cfg, 1)
    assert result is not None
    assert result["outcome"] == "failed" and result["passed"] is False
    assert result["exit_code"] == 3
    assert "to stderr" in result["output_tail"]


def test_tail_is_limited_but_log_is_complete(make_cfg: Callable[..., Any]) -> None:
    cfg = make_cfg({"result": {"log_tail_lines": 5}})
    token = submit_spec(cfg, py("print('\\n'.join(f'line {i}' for i in range(50)))"))
    code, output = run(cfg, token)
    assert code == 0
    assert "line 0" in output and "line 49" in output
    result = jobs.read_result(cfg, 1)
    assert result is not None
    assert result["output_tail"] == [f"line {i}" for i in range(45, 50)]


def test_runs_in_spec_cwd(cfg: Any, tmp_path: Path) -> None:
    workdir = tmp_path / "some project"
    workdir.mkdir()
    token = submit_spec(cfg, py("import os; print(os.getcwd())"), cwd=workdir)
    code, output = run(cfg, token)
    assert code == 0
    assert str(workdir) in output
    result = jobs.read_result(cfg, 1)
    assert result is not None and result["cwd"] == str(workdir)


def test_shell_command(cfg: Any) -> None:
    token = submit_spec(cfg, ["echo first&& echo second"], shell=True)
    code, output = run(cfg, token)
    assert code == 0
    assert "first" in output and "second" in output
    result = jobs.read_result(cfg, 1)
    assert result is not None
    assert result["shell"] is True
    assert result["command_line"] == "echo first&& echo second"


def test_stdin_is_closed(cfg: Any) -> None:
    token = submit_spec(cfg, py("import sys; print('read', repr(sys.stdin.read()))"))
    code, output = run(cfg, token)
    assert code == 0
    assert "read ''" in output


def test_resources_timeout_never_starts_command(make_cfg: Callable[..., Any], tmp_path: Path) -> None:
    cfg = make_cfg(
        {
            "resources": {"min_free_ram_mb": 999999999, "poll_interval_seconds": 1},
            "lanes": {"cpu": {"wait_timeout_seconds": 0}},
        }
    )
    marker = tmp_path / "started.txt"
    token = submit_spec(cfg, py(f"open(r'{marker}', 'w').close()"))
    code, output = run(cfg, token, ram_probe=lambda: 512)
    assert code == exit_codes.RESOURCES_TIMEOUT == 75
    assert not marker.exists()
    assert "resources never freed" in output
    result = jobs.read_result(cfg, 1)
    assert result is not None
    jobs.validate_result(result)
    assert result["outcome"] == "resources_timeout" and result["passed"] is False
    assert result["exit_code"] == 75
    assert result["message"].startswith("resources never freed")
    assert result["free_ram_mb"] == 512


def test_gpu_lane_checks_vram(make_cfg: Callable[..., Any]) -> None:
    cfg = make_cfg(
        {
            "resources": {"min_free_vram_mb": 4000},
            "lanes": {"gpu": {"wait_timeout_seconds": 0}},
        }
    )
    token = submit_spec(cfg, py("print('should not run')"), lane="gpu")
    code, output = run(cfg, token, vram_probe=lambda: 134)
    assert code == 75
    assert "should not run" not in output
    result = jobs.read_result(cfg, 1)
    assert result is not None
    assert result["free_vram_mb"] == 134
    assert "VRAM" in result["message"]


def test_wait_then_run_reports_wait_in_log(make_cfg: Callable[..., Any]) -> None:
    cfg = make_cfg(
        {
            "resources": {"min_free_ram_mb": 1000, "poll_interval_seconds": 1},
            "lanes": {"cpu": {"wait_timeout_seconds": 600}},
        }
    )
    readings = iter([10, 10, 5000])
    token = submit_spec(cfg, py("print('ran after wait')"))
    code, output = run(cfg, token, ram_probe=lambda: next(readings))
    assert code == 0
    assert "RAM" in output  # the wait is visible in the log
    assert "ran after wait" in output
    result = jobs.read_result(cfg, 1)
    assert result is not None and result["outcome"] == "passed"


def test_command_not_found(cfg: Any) -> None:
    token = submit_spec(cfg, ["tq-no-such-program-xyz", "--flag"])
    code, _ = run(cfg, token)
    assert code == exit_codes.COMMAND_NOT_FOUND == 127
    result = jobs.read_result(cfg, 1)
    assert result is not None
    assert result["outcome"] == "failed"
    assert result["exit_code"] == 127
    assert "tq-no-such-program-xyz" in result["message"]


def test_phase_and_token_after_finish(cfg: Any) -> None:
    token = submit_spec(cfg, py("print(1)"))
    run(cfg, token)
    spec = jobs.read_spec(cfg, 1)
    assert spec is not None and spec["phase"] == "finished"
    assert not (cfg.jobs_dir / "tokens" / token).exists()


def test_unknown_token_is_runner_error(cfg: Any) -> None:
    code, _ = run(cfg, "no-such-token")
    assert code == exit_codes.RUNNER_ERROR == 70


def test_pytest_failed_tests_are_listed(cfg: Any, tmp_path: Path) -> None:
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
    token = submit_spec(
        cfg,
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "test_tiny.py"],
        cwd=project,
    )
    code, _ = run(cfg, token)
    assert code == 1
    result = jobs.read_result(cfg, 1)
    assert result is not None
    assert result["is_pytest"] is True
    assert result["failed_tests"] == ["test_tiny.py::test_broken"]
    assert result["outcome"] == "failed"


def test_main_usage_error() -> None:
    assert runner.main([]) == exit_codes.USAGE_OR_CONFIG
