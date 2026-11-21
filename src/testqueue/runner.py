"""Job runner: runs inside a Pueue slot, waits for resources, runs and tees the command.

Invoked as ``python -m testqueue.runner <token>``. Never talks to Pueue.
"""

from __future__ import annotations

import collections
import ctypes
import os
import shutil
import subprocess
import sys
import time
from ctypes import wintypes
from typing import BinaryIO, Callable

from testqueue import exit_codes, guard, jobs, pytest_parse
from testqueue.config import Config, ConfigError, load_config

_READ_CHUNK_BYTES = 65536
_MAX_PARTIAL_LINE_BYTES = 65536  # cap on an unterminated line kept for the tail
_LOG_PREFIX = "[tq] "

# Windows Job Object constants (winnt.h)
_JOB_OBJECT_EXTENDED_LIMIT_INFORMATION_CLASS = 9
_JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x2000
_PROCESS_SET_QUOTA = 0x0100
_PROCESS_TERMINATE = 0x0001


class _IoCounters(ctypes.Structure):
    _fields_ = [
        ("ReadOperationCount", ctypes.c_ulonglong),
        ("WriteOperationCount", ctypes.c_ulonglong),
        ("OtherOperationCount", ctypes.c_ulonglong),
        ("ReadTransferCount", ctypes.c_ulonglong),
        ("WriteTransferCount", ctypes.c_ulonglong),
        ("OtherTransferCount", ctypes.c_ulonglong),
    ]


class _BasicLimitInformation(ctypes.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", ctypes.c_longlong),
        ("PerJobUserTimeLimit", ctypes.c_longlong),
        ("LimitFlags", wintypes.DWORD),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", wintypes.DWORD),
        ("Affinity", ctypes.c_size_t),
        ("PriorityClass", wintypes.DWORD),
        ("SchedulingClass", wintypes.DWORD),
    ]


class _ExtendedLimitInformation(ctypes.Structure):
    _fields_ = [
        ("BasicLimitInformation", _BasicLimitInformation),
        ("IoInfo", _IoCounters),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]


def _kernel32() -> ctypes.WinDLL:
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    k32.CreateJobObjectW.restype = wintypes.HANDLE
    k32.SetInformationJobObject.argtypes = [
        wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD
    ]
    k32.SetInformationJobObject.restype = wintypes.BOOL
    k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k32.OpenProcess.restype = wintypes.HANDLE
    k32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    k32.AssignProcessToJobObject.restype = wintypes.BOOL
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    k32.CloseHandle.restype = wintypes.BOOL
    return k32


def _contain_in_job(pid: int) -> tuple[int | None, str]:
    """Put the process in a kill-on-close Job Object.

    Returns (job handle, "") on success, else (None, why). The handle stays open
    for as long as the runner lives; when the runner dies (e.g. Pueue kill) the
    OS closes it and terminates the child and everything it started.
    """
    if sys.platform != "win32":
        return None, "job objects are Windows-only"
    k32 = _kernel32()
    job = k32.CreateJobObjectW(None, None)
    if not job:
        return None, f"CreateJobObjectW failed (error {ctypes.get_last_error()})"
    info = _ExtendedLimitInformation()
    info.BasicLimitInformation.LimitFlags = _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    ok = k32.SetInformationJobObject(
        job, _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION_CLASS, ctypes.byref(info),
        ctypes.sizeof(info),
    )
    if not ok:
        error = ctypes.get_last_error()
        k32.CloseHandle(job)
        return None, f"SetInformationJobObject failed (error {error})"
    process = k32.OpenProcess(_PROCESS_SET_QUOTA | _PROCESS_TERMINATE, False, pid)
    if not process:
        error = ctypes.get_last_error()
        k32.CloseHandle(job)
        return None, f"OpenProcess failed (error {error})"
    ok = k32.AssignProcessToJobObject(job, process)
    error = ctypes.get_last_error()
    k32.CloseHandle(process)
    if not ok:
        k32.CloseHandle(job)
        return None, f"AssignProcessToJobObject failed (error {error})"
    return int(job), ""


def _close_job(job: int | None) -> None:
    """Close the job handle; any process still in the child's tree is terminated."""
    if job is not None and sys.platform == "win32":
        _kernel32().CloseHandle(job)


def _say(out: BinaryIO, text: str) -> None:
    out.write(f"{_LOG_PREFIX}{text}\n".encode("utf-8", errors="replace"))
    out.flush()


def _decode_line(raw: bytes) -> str:
    return raw.rstrip(b"\r\n").decode("utf-8", errors="replace")


def _start(spec: jobs.JobSpec) -> subprocess.Popen[bytes]:
    """Start the command; raises FileNotFoundError / OSError if it cannot start."""
    command = spec["command"]
    env = dict(os.environ)
    env["PYTHONUNBUFFERED"] = "1"
    if spec["shell"]:
        args: str | list[str] = " ".join(command)
    else:
        if not command:
            raise FileNotFoundError("the job has an empty command")
        program = shutil.which(command[0])
        if program is None:
            raise FileNotFoundError(f"program {command[0]!r} not found on PATH")
        args = [program, *command[1:]]
    return subprocess.Popen(
        args,
        shell=spec["shell"],
        cwd=spec["cwd"],
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        bufsize=0,
    )


def _tee(
    proc: subprocess.Popen[bytes], out: BinaryIO, cfg: Config, scan_pytest: bool
) -> tuple[list[str], list[str]]:
    """Copy child output to `out` as it arrives; return (tail lines, failed tests)."""
    assert proc.stdout is not None
    tail: collections.deque[str] = collections.deque(maxlen=cfg.log_tail_lines)
    failed: dict[str, None] = {}
    partial = b""

    def take(raw: bytes) -> None:
        line = _decode_line(raw)
        tail.append(line)
        if scan_pytest:
            node = pytest_parse.failed_test_from_line(line)
            if node is not None:
                failed.setdefault(node, None)

    while True:
        chunk = proc.stdout.read(_READ_CHUNK_BYTES)
        if not chunk:
            break
        out.write(chunk)
        out.flush()
        pieces = (partial + chunk).split(b"\n")
        partial = pieces.pop()
        for raw in pieces:
            take(raw)
        if len(partial) > _MAX_PARTIAL_LINE_BYTES:
            partial = partial[-_MAX_PARTIAL_LINE_BYTES:]
    if partial:
        take(partial)
    return list(tail), list(failed)


def _make_result(
    spec: jobs.JobSpec,
    started_at: str | None,
    t0: float | None,
    wait_seconds: float = 0.0,
    free_ram_mb: int | None = None,
    free_vram_mb: int | None = None,
    *,
    exit_code: int | None,
    outcome: str,
    message: str,
    failed_tests: list[str] | None = None,
    output_tail: list[str] | None = None,
) -> jobs.JobResult:
    """A complete result; ended_at and duration are taken now."""
    duration = 0.0 if t0 is None else max(0.0, time.monotonic() - t0)
    return jobs.JobResult(
        schema_version=jobs.SCHEMA_VERSION,
        job_id=spec["job_id"],
        project=spec["project"],
        lane=spec["lane"],
        command=list(spec["command"]),
        command_line=jobs.command_line(spec["command"], spec["shell"]),
        shell=spec["shell"],
        cwd=spec["cwd"],
        submitted_at=spec.get("submitted_at"),
        started_at=started_at,
        ended_at=jobs.now_iso(),
        duration_seconds=duration,
        wait_seconds=wait_seconds,
        exit_code=exit_code,
        passed=outcome == "passed",
        outcome=outcome,
        message=message,
        free_ram_mb=free_ram_mb,
        free_vram_mb=free_vram_mb,
        is_pytest=pytest_parse.is_pytest_command(spec["command"]),
        failed_tests=failed_tests if failed_tests is not None else [],
        output_tail=output_tail if output_tail is not None else [],
    )


def _execute(
    spec: jobs.JobSpec,
    cfg: Config,
    out: BinaryIO,
    started_at: str,
    t0: float,
    ram_probe: Callable[[], int],
    vram_probe: Callable[[], int | None],
    sleep: Callable[[float], None],
) -> jobs.JobResult:
    job_id = spec["job_id"]
    jobs.set_phase(cfg, job_id, "waiting_resources")
    outcome = guard.wait_for_resources(
        spec["lane"], cfg,
        ram_probe=ram_probe, vram_probe=vram_probe, sleep=sleep,
        on_wait=lambda reason: _say(out, reason),
    )
    if not outcome["ok"]:
        _say(out, outcome["reason"])
        return _make_result(
            spec, started_at, t0, outcome["waited_seconds"],
            outcome["free_ram_mb"], outcome["free_vram_mb"],
            exit_code=exit_codes.RESOURCES_TIMEOUT, outcome="resources_timeout",
            message=outcome["reason"],
        )
    if outcome["waited_seconds"] > 0:
        _say(out, f"resources free after {outcome['waited_seconds']:.0f}s, starting the command")

    jobs.set_phase(cfg, job_id, "running")
    try:
        proc = _start(spec)
    except OSError as exc:
        message = f"command could not start: {exc}"
        _say(out, message)
        return _make_result(
            spec, started_at, t0, outcome["waited_seconds"],
            outcome["free_ram_mb"], outcome["free_vram_mb"],
            exit_code=exit_codes.COMMAND_NOT_FOUND, outcome="failed", message=message,
        )

    job, why = _contain_in_job(proc.pid)
    if job is None and sys.platform == "win32":
        _say(out, f"note: child not contained in a job object ({why}); "
                  "a killed runner may leave it running")
    try:
        tail, failed = _tee(proc, out, cfg, pytest_parse.is_pytest_command(spec["command"]))
        exit_code = proc.wait()
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
        _close_job(job)
        if proc.stdout is not None:
            proc.stdout.close()

    passed = exit_code == 0
    return _make_result(
        spec, started_at, t0, outcome["waited_seconds"],
        outcome["free_ram_mb"], outcome["free_vram_mb"],
        exit_code=exit_code,
        outcome="passed" if passed else "failed",
        message="" if passed else f"command exited with code {exit_code}",
        failed_tests=failed,
        output_tail=tail,
    )


def run_job(
    token: str,
    cfg: Config,
    *,
    ram_probe: Callable[[], int] = guard.free_ram_mb,
    vram_probe: Callable[[], int | None] = guard.free_vram_mb,
    sleep: Callable[[float], None] = time.sleep,
    out: BinaryIO | None = None,
) -> int:
    """Run the job behind `token`; return the Pueue task's exit code."""
    sink: BinaryIO = out if out is not None else sys.stdout.buffer
    started_at = jobs.now_iso()
    t0 = time.monotonic()
    job_id: int | None = None
    spec: jobs.JobSpec | None = None
    result: jobs.JobResult | None = None
    code = exit_codes.RUNNER_ERROR
    try:
        job_id = jobs.resolve_token(cfg, token)
        spec = jobs.read_spec(cfg, job_id)
        if spec is None:
            raise jobs.JobFileError(f"no job spec {jobs.spec_path(cfg, job_id)} for job {job_id}")
        result = _execute(spec, cfg, sink, started_at, t0, ram_probe, vram_probe, sleep)
        exit_code = result["exit_code"]
        code = exit_code if exit_code is not None else exit_codes.RUNNER_ERROR
    except Exception as exc:  # noqa: BLE001 - entry-level catch; reported below
        where = f"job {job_id}" if job_id is not None else f"token {token}"
        print(f"tq: runner error for {where}: {exc}", file=sys.stderr)
        code = exit_codes.RUNNER_ERROR
        if spec is not None:
            result = _make_result(
                spec, started_at, t0,
                exit_code=exit_codes.RUNNER_ERROR, outcome="runner_error",
                message=f"runner error: {exc}".replace("\n", " "),
            )
        else:
            result = None

    if result is not None:
        try:
            jobs.write_result(cfg, result)
        except Exception as exc:  # noqa: BLE001 - must not mask the job's outcome silently
            print(f"tq: runner could not write the result for job {job_id}: {exc}",
                  file=sys.stderr)
            code = exit_codes.RUNNER_ERROR
    if job_id is not None and spec is not None:
        try:
            jobs.set_phase(cfg, job_id, "finished")
            jobs.remove_token(cfg, token)
        except Exception as exc:  # noqa: BLE001
            print(f"tq: runner could not finalize job {job_id}: {exc}", file=sys.stderr)
    return code


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 1:
        print("tq: usage: python -m testqueue.runner <token>", file=sys.stderr)
        return exit_codes.USAGE_OR_CONFIG
    try:
        cfg = load_config()
    except ConfigError as exc:
        print(f"tq: {exc}", file=sys.stderr)
        return exit_codes.USAGE_OR_CONFIG
    return run_job(args[0], cfg)


if __name__ == "__main__":
    sys.exit(main())
