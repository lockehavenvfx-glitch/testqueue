"""The `tq` command (docs/CONTRACTS.md sections 1 and 2).

Pueue is called only as `pueue_api.<name>(...)` so tests can monkeypatch it.
Keep top-level imports cheap: `tq submit` must return in about a second.
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Mapping, TypedDict, cast

from testqueue import __version__, exit_codes, jobs, pueue_api
from testqueue.config import LANES, Config, ConfigError, load_config
from testqueue.jobs import JobFileError, JobResult, JobSpec

_PROJECT_RE = re.compile(r"[A-Za-z0-9._-]+")
_ISO_FRACTION_RE = re.compile(r"(\.\d{6})\d+")
_DAEMON_DOWN = (
    'Pueue daemon is not running. Start it with the "Test Queue" desktop shortcut '
    "or scripts\\launch_testqueue.cmd"
)
_UNKNOWN_COMMAND = "(unknown command)"
_ACTIVE_STATES: tuple[str, ...] = ("running", "waiting", "queued")
_FINISHED_STATES: tuple[str, ...] = ("passed", "failed", "cancelled")
_QUEUED_PUEUE_STATES: tuple[str, ...] = ("stashed", "queued", "locked", "paused")
_REMOVABLE_PUEUE_STATES: tuple[str, ...] = ("stashed", "queued", "locked")
_MAX_FAILED_TESTS_SHOWN = 4
_DEFAULT_TERMINAL_SIZE = (100, 24)
_ENABLE_VT_PROCESSING = 0x0004
_STD_OUTPUT_HANDLE = -11


class StatusRow(TypedDict):
    job_id: int
    lane: str
    project: str
    state: str
    exit_code: int | None
    command_line: str
    cwd: str
    started_at: str | None
    ended_at: str | None


class _UsageError(Exception):
    """Bad arguments found after argparse (exit 2)."""


class _UnknownJob(Exception):
    """No such job in our lanes (exit 4)."""


# ---------------------------------------------------------------- helpers


def _out(text: str) -> None:
    sys.stdout.write(text)
    sys.stdout.flush()


def _parse_iso(value: str | None) -> datetime | None:
    """Parse an ISO 8601 / RFC 3339 timestamp (Pueue may give nanoseconds or 'Z')."""
    if not value:
        return None
    text = _ISO_FRACTION_RE.sub(r"\1", value.strip().replace("Z", "+00:00"))
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.astimezone()
    return parsed


def _clock(value: str | None) -> str:
    parsed = _parse_iso(value)
    return parsed.astimezone().strftime("%H:%M:%S") if parsed else ""


def _local_datetime(value: str | None) -> str:
    parsed = _parse_iso(value)
    return parsed.astimezone().strftime("%Y-%m-%d %H:%M:%S") if parsed else "-"


def _seconds_between(start: str | None, end: str | None) -> float:
    a, b = _parse_iso(start), _parse_iso(end)
    if a is None or b is None:
        return 0.0
    return max(0.0, (b - a).total_seconds())


def _fmt_duration(seconds: float) -> str:
    if seconds < 60:
        return f"{seconds:.1f}s" if seconds < 10 else f"{seconds:.0f}s"
    whole = int(seconds)
    if whole < 3600:
        return f"{whole // 60}m{whole % 60:02d}s"
    return f"{whole // 3600}h{whole % 3600 // 60:02d}m"


def _truncate(text: str, width: int) -> str:
    if width <= 0:
        return ""
    if len(text) <= width:
        return text
    return text[: max(0, width - 3)] + "..." if width > 3 else text[:width]


def _terminal_width() -> int:
    return shutil.get_terminal_size(_DEFAULT_TERMINAL_SIZE).columns


def _make_streams_safe() -> None:
    """Never raise UnicodeEncodeError on a legacy code page pipe."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None and getattr(stream, "errors", "strict") == "strict":
            try:
                reconfigure(errors="replace")
            except ValueError as exc:  # stream already in use in an incompatible way
                sys.stderr.write(f"tq: note: cannot reconfigure output encoding: {exc}\n")


def _read_spec_safe(cfg: Config, job_id: int) -> JobSpec | None:
    """The spec, or None when missing or corrupt (display paths only)."""
    try:
        return jobs.read_spec(cfg, job_id)
    except JobFileError:
        return None


def _read_result_safe(cfg: Config, job_id: int) -> JobResult | None:
    try:
        return jobs.read_result(cfg, job_id)
    except JobFileError:
        return None


def _our_task(tasks: Mapping[int, pueue_api.TaskInfo], job_id: int) -> pueue_api.TaskInfo | None:
    task = tasks.get(job_id)
    if task is None or task["group"] not in LANES:
        return None
    return task


# ---------------------------------------------------------------- argparse


def _project(value: str) -> str:
    if not _PROJECT_RE.fullmatch(value):
        raise argparse.ArgumentTypeError(
            f"invalid project name {value!r}: use letters, digits, '.', '_' or '-'"
        )
    return value


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="tq", description="Shared test queue (a thin wrapper over Pueue)."
    )
    parser.add_argument("--version", action="version", version=f"tq {__version__}")
    sub = parser.add_subparsers(dest="cmd", metavar="COMMAND")
    sub.required = True

    p = sub.add_parser("submit", help="queue a command; prints the job ID",
                       usage="tq submit --lane {gpu,cpu} --project NAME [--shell] -- COMMAND...")
    p.add_argument("--lane", required=True, choices=LANES)
    p.add_argument("--project", required=True, type=_project)
    p.add_argument("--shell", action="store_true", help="run the joined words through cmd.exe")

    p = sub.add_parser("status", help="show the queue")
    p.add_argument("--project", type=_project)
    p.add_argument("--json", action="store_true")
    p.add_argument("--all", action="store_true", help="show every finished job")
    p.add_argument("--watch", action="store_true", help="redraw until Ctrl+C")

    p = sub.add_parser("result", help="show a job's result")
    p.add_argument("job_id", type=int)
    p.add_argument("--json", action="store_true")

    p = sub.add_parser("log", help="print a job's full output")
    p.add_argument("job_id", type=int)

    p = sub.add_parser("cancel", help="remove a queued job or kill a running one")
    p.add_argument("job_id", type=int)
    return parser


def _parse(argv: list[str]) -> tuple[argparse.Namespace, list[str] | None]:
    """Split at the first `--` (the submit command is taken verbatim), then argparse."""
    command: list[str] | None = None
    head = argv
    if "--" in argv:
        index = argv.index("--")
        head, command = argv[:index], argv[index + 1:]
    parser = _build_parser()
    args = parser.parse_args(head)
    if args.cmd == "submit":
        if command is None:
            parser.error("submit needs the command after --, e.g. tq submit ... -- pytest -x")
        if not command:
            parser.error("submit: the command after -- is empty")
    elif command is not None:
        parser.error(f"{args.cmd} takes no arguments after --")
    return args, command


# ---------------------------------------------------------------- submit


def _cmd_submit(cfg: Config, lane: str, project: str, shell: bool, command: list[str]) -> int:
    argv = [" ".join(command)] if shell else list(command)
    cwd = Path.cwd()
    token = jobs.new_token()
    task_id = pueue_api.add_stashed(
        lane, project, cwd, pueue_api.runner_command(sys.executable, token)
    )
    try:
        jobs.write_spec(
            cfg,
            JobSpec(
                job_id=task_id, token=token, project=project, lane=lane, command=argv,
                shell=shell, cwd=str(cwd), submitted_at=jobs.now_iso(), phase="submitted",
            ),
        )
        jobs.delete_result(cfg, task_id)
    except Exception:
        # Do not leave a stashed task without a spec behind.
        pueue_api.remove(task_id)
        raise
    pueue_api.enqueue(task_id)
    _out(f"{task_id}\n")
    return exit_codes.OK


# ---------------------------------------------------------------- status


def _job_state(cfg: Config, task: pueue_api.TaskInfo, spec: JobSpec | None
               ) -> tuple[str, int | None]:
    state = task["state"]
    if state in _QUEUED_PUEUE_STATES:
        return "queued", None
    if state == "running":
        if spec is not None and spec.get("phase") == "waiting_resources":
            return "waiting", None
        return "running", None
    # done
    if task["result"] == "success":
        return "passed", task["exit_code"]
    result = _read_result_safe(cfg, task["id"])
    if result is not None and result.get("outcome") == "cancelled":
        return "cancelled", result.get("exit_code")
    if result is not None and result.get("outcome") == "passed":
        return "passed", result.get("exit_code")
    exit_code = task["exit_code"]
    if result is not None and result.get("exit_code") is not None:
        exit_code = result["exit_code"]
    return "failed", exit_code


def _status_rows(cfg: Config, project: str | None) -> list[StatusRow]:
    tasks = pueue_api.status()
    rows: list[StatusRow] = []
    for task_id in sorted(tasks):
        task = tasks[task_id]
        if task["group"] not in LANES:
            continue
        if project is not None and task["label"] != project:
            continue
        spec = _read_spec_safe(cfg, task_id)
        state, exit_code = _job_state(cfg, task, spec)
        rows.append(
            StatusRow(
                job_id=task_id,
                lane=spec["lane"] if spec else task["group"],
                project=spec["project"] if spec else task["label"],
                state=state,
                exit_code=exit_code,
                command_line=(
                    jobs.command_line(spec["command"], spec["shell"]) if spec
                    else _UNKNOWN_COMMAND
                ),
                cwd=spec["cwd"] if spec else task["path"],
                started_at=task["start"],
                ended_at=task["end"],
            )
        )
    return rows


def _end_key(row: StatusRow) -> tuple[float, int]:
    ended = _parse_iso(row["ended_at"])
    return (ended.timestamp() if ended else 0.0, row["job_id"])


def _render_status(rows: list[StatusRow], cfg: Config, show_all: bool, width: int) -> list[str]:
    counts = {state: 0 for state in (*_ACTIVE_STATES, *_FINISHED_STATES)}
    for row in rows:
        counts[row["state"]] += 1
    header = "  ".join(f"{state} {counts[state]}" for state in counts)
    lines = [_truncate(f"tq  {header}", width)]

    active = sorted(
        (r for r in rows if r["state"] in _ACTIVE_STATES),
        key=lambda r: (_ACTIVE_STATES.index(r["state"]), r["job_id"]),
    )
    finished = sorted((r for r in rows if r["state"] in _FINISHED_STATES), key=_end_key,
                      reverse=True)
    hidden = 0
    if not show_all and len(finished) > cfg.status_max_finished:
        hidden = len(finished) - cfg.status_max_finished
        finished = finished[: cfg.status_max_finished]
    shown = active + finished
    if not shown:
        lines.append("(no jobs)")
        return lines

    id_w = max(2, *(len(str(r["job_id"])) for r in shown))
    proj_w = min(20, max(7, *(len(r["project"]) for r in shown)))
    now = datetime.now(timezone.utc).isoformat()
    lines.append(_truncate(
        f"{'ID':>{id_w}} {'LANE':<4} {'PROJECT':<{proj_w}} {'STATE':<9} {'EXIT':>4} "
        f"{'START':<8} {'TIME':>6}  COMMAND", width))
    for row in shown:
        if row["state"] in ("running", "waiting"):
            took = _fmt_duration(_seconds_between(row["started_at"], now))
        elif row["state"] in _FINISHED_STATES and row["started_at"]:
            took = _fmt_duration(_seconds_between(row["started_at"], row["ended_at"]))
        else:
            took = ""
        exit_text = "" if row["exit_code"] is None else str(row["exit_code"])
        prefix = (
            f"{row['job_id']:>{id_w}} {row['lane']:<4} "
            f"{_truncate(row['project'], proj_w):<{proj_w}} {row['state']:<9} {exit_text:>4} "
            f"{_clock(row['started_at']):<8} {took:>6}  "
        )
        lines.append(_truncate(prefix + row["command_line"], width))
    if hidden:
        lines.append(f"({hidden} older finished job(s) hidden; tq status --all shows them)")
    return lines


def _cmd_status(cfg: Config, project: str | None, as_json: bool, show_all: bool) -> int:
    rows = _status_rows(cfg, project)
    if as_json:
        _out(json.dumps(rows, indent=2) + "\n")
        return exit_codes.OK
    # One column spare so a full-width line never wraps in conhost.
    lines = _render_status(rows, cfg, show_all, _terminal_width() - 1)
    _out("\n".join(lines) + "\n")
    return exit_codes.OK


def _enable_vt_mode() -> None:
    """Turn on ANSI escape handling in a Windows console (no-op elsewhere)."""
    if sys.platform != "win32":
        return
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    handle = kernel32.GetStdHandle(_STD_OUTPUT_HANDLE)
    mode = wintypes.DWORD()
    if kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
        kernel32.SetConsoleMode(handle, mode.value | _ENABLE_VT_PROCESSING)


def _cmd_watch(cfg: Config, project: str | None, show_all: bool) -> int:
    _enable_vt_mode()
    _out("\x1b[2J\x1b[?25l")  # clear once, hide the cursor
    try:
        while True:
            width = _terminal_width() - 1
            try:
                lines = _render_status(_status_rows(cfg, project), cfg, show_all, width)
            except pueue_api.DaemonUnreachable:
                lines = [_DAEMON_DOWN, "Retrying..."]
            except (pueue_api.PueueError, JobFileError) as exc:
                lines = [f"tq: {exc}", "Retrying..."]
            stamp = datetime.now().strftime("%H:%M:%S")
            lines += [
                "",
                f"Refreshed {stamp}, every {cfg.status_refresh_seconds:g}s. "
                "Ctrl+C to close (the queue keeps running).",
            ]
            frame = "".join(_truncate(line, width) + "\x1b[K\n" for line in lines)
            _out("\x1b[H" + frame + "\x1b[J")
            time.sleep(cfg.status_refresh_seconds)
    except KeyboardInterrupt:
        pass
    finally:
        _out("\x1b[?25h")
    _out("\n")
    return exit_codes.OK


# ---------------------------------------------------------------- result


def _base_result(cfg: Config, job_id: int, spec: JobSpec | None,
                 task: pueue_api.TaskInfo | None) -> JobResult:
    """A result skeleton from the spec when it exists, else from Pueue's task info."""
    if spec is not None:
        project, lane = spec["project"], spec["lane"]
        command, shell, cwd = list(spec["command"]), bool(spec["shell"]), spec["cwd"]
        command_line = jobs.command_line(command, shell)
        submitted_at: str | None = spec["submitted_at"]
    else:
        project = task["label"] if task else ""
        lane = task["group"] if task and task["group"] in LANES else LANES[0]
        command, shell, cwd = [], False, task["path"] if task else ""
        command_line = _UNKNOWN_COMMAND
        submitted_at = task["enqueued_at"] if task else None
    started_at = task["start"] if task else None
    ended_at = (task["end"] if task else None) or jobs.now_iso()
    return JobResult(
        schema_version=jobs.SCHEMA_VERSION, job_id=job_id, project=project, lane=lane,
        command=command, command_line=command_line, shell=shell, cwd=cwd,
        submitted_at=submitted_at, started_at=started_at, ended_at=ended_at,
        duration_seconds=_seconds_between(started_at, ended_at), wait_seconds=0.0,
        exit_code=None, passed=False, outcome="cancelled", message="",
        free_ram_mb=None, free_vram_mb=None, is_pytest=False, failed_tests=[], output_tail=[],
    )


def _synthesize_result(cfg: Config, job_id: int, spec: JobSpec | None,
                       task: pueue_api.TaskInfo) -> JobResult:
    """The runner left no result file: build a runner_error result from Pueue."""
    from testqueue import pytest_parse

    result = _base_result(cfg, job_id, spec, task)
    try:
        lines = pueue_api.log_text(job_id).splitlines()
        log_note = ""
    except pueue_api.DaemonUnreachable:
        raise
    except pueue_api.PueueError as exc:
        lines = []
        log_note = f"; log unavailable: {exc}"
    pueue_result = task["result"] or "unknown"
    exit_code = task["exit_code"]
    result["outcome"] = "runner_error"
    # exit_code is None only for cancelled; use the runner-error code when Pueue has none.
    result["exit_code"] = exit_code if exit_code is not None else exit_codes.RUNNER_ERROR
    exit_note = f", exit {exit_code}" if exit_code is not None else ""
    result["message"] = (
        f"runner wrote no result (Pueue result: {pueue_result}{exit_note}); "
        f"it crashed or was killed outside tq{log_note}"
    )
    result["is_pytest"] = pytest_parse.is_pytest_command(result["command"])
    if result["is_pytest"]:
        result["failed_tests"] = pytest_parse.collect_failed_tests(lines)
    result["output_tail"] = lines[-cfg.log_tail_lines:]
    return result


def _render_result(result: JobResult) -> list[str]:
    exit_text = "-" if result["exit_code"] is None else str(result["exit_code"])
    lines = [
        f"job {result['job_id']}  project {result['project']}  lane {result['lane']}  "
        f"outcome {result['outcome']}  exit code {exit_text}",
    ]
    ended = _local_datetime(result["ended_at"])
    times = (
        f"started {_local_datetime(result['started_at'])}  ended {ended}  "
        f"duration {_fmt_duration(float(result['duration_seconds']))}"
    )
    if result["wait_seconds"] > 0:
        times += f"  waited {_fmt_duration(float(result['wait_seconds']))}"
    lines.append(times)
    lines.append(f"command {result['command_line']}")
    lines.append(f"cwd     {result['cwd']}")
    if result["message"]:
        lines.append(f"message {result['message']}")
    failed = result["failed_tests"]
    if failed:
        lines.append(f"failed tests ({len(failed)}):")
        lines += [f"  {name}" for name in failed[:_MAX_FAILED_TESTS_SHOWN]]
        if len(failed) > _MAX_FAILED_TESTS_SHOWN:
            lines.append(
                f"  ... {len(failed) - _MAX_FAILED_TESTS_SHOWN} more (tq result "
                f"{result['job_id']} --json)"
            )
    tail = result["output_tail"]
    if tail:
        lines.append(f"--- output, last {len(tail)} line(s) (tq log {result['job_id']}) ---")
        lines += tail
    else:
        lines.append("--- no output ---")
    return lines


def _print_result(result: JobResult, as_json: bool, cfg: Config) -> None:
    if as_json:
        _out(jobs.result_path(cfg, result["job_id"]).read_text(encoding="utf-8"))
    else:
        _out("\n".join(_render_result(result)) + "\n")


def _cmd_result(cfg: Config, job_id: int, as_json: bool) -> int:
    result = jobs.read_result(cfg, job_id)
    if result is not None:
        _print_result(result, as_json, cfg)
        return exit_codes.OK
    task = _our_task(pueue_api.status(), job_id)
    if task is None:
        raise _UnknownJob(f"no job {job_id} (not in Pueue's gpu/cpu lanes and no result file)")
    if task["state"] != "done":
        spec = _read_spec_safe(cfg, job_id)
        state, _ = _job_state(cfg, task, spec)
        _out(f"job {job_id} is {state}; no result yet (try again later, or tq log {job_id})\n")
        return exit_codes.NOT_FINISHED
    synthesized = _synthesize_result(cfg, job_id, _read_spec_safe(cfg, job_id), task)
    jobs.write_result(cfg, synthesized)
    _print_result(synthesized, as_json, cfg)
    return exit_codes.OK


# ---------------------------------------------------------------- log / cancel


def _cmd_log(job_id: int) -> int:
    if _our_task(pueue_api.status(), job_id) is None:
        raise _UnknownJob(f"no job {job_id} in Pueue's gpu/cpu lanes")
    text = pueue_api.log_text(job_id)
    _out(text if not text or text.endswith("\n") else text + "\n")
    return exit_codes.OK


def _cmd_cancel(cfg: Config, job_id: int) -> int:
    task = _our_task(pueue_api.status(), job_id)
    if task is None:
        raise _UnknownJob(f"no job {job_id} in Pueue's gpu/cpu lanes")
    if task["state"] == "done":
        _out(f"job {job_id} already finished; nothing to cancel\n")
        return exit_codes.OK
    if task["state"] in _REMOVABLE_PUEUE_STATES:
        pueue_api.remove(job_id)
        action = "removed from the queue"
    else:
        pueue_api.kill(job_id)
        action = "killed"
    spec = _read_spec_safe(cfg, job_id)
    if _read_result_safe(cfg, job_id) is None:
        result = _base_result(cfg, job_id, spec, task)
        result["ended_at"] = jobs.now_iso()
        result["duration_seconds"] = _seconds_between(result["started_at"], result["ended_at"])
        result["message"] = f"cancelled with tq cancel ({action})"
        jobs.write_result(cfg, result)
    if spec is not None:
        jobs.set_phase(cfg, job_id, "finished")
        jobs.remove_token(cfg, spec["token"])
    _out(f"job {job_id} cancelled ({action})\n")
    return exit_codes.OK


# ---------------------------------------------------------------- entry point


def _dispatch(args: argparse.Namespace, command: list[str] | None) -> int:
    cfg = load_config()
    if args.cmd == "submit":
        return _cmd_submit(cfg, args.lane, args.project, args.shell, cast(list[str], command))
    if args.cmd == "status":
        if args.watch:
            return _cmd_watch(cfg, args.project, args.all)
        return _cmd_status(cfg, args.project, args.json, args.all)
    if args.cmd == "result":
        return _cmd_result(cfg, args.job_id, args.json)
    if args.cmd == "log":
        return _cmd_log(args.job_id)
    if args.cmd == "cancel":
        return _cmd_cancel(cfg, args.job_id)
    raise _UsageError(f"unknown command {args.cmd!r}")


def _fail(message: str, code: int) -> int:
    sys.stderr.write(f"tq: {message}\n")
    sys.stderr.flush()
    return code


def main(argv: list[str] | None = None) -> int:
    _make_streams_safe()
    try:
        args, command = _parse(sys.argv[1:] if argv is None else list(argv))
    except SystemExit as exc:
        if exc.code in (0, None):
            raise  # --help / --version
        return exit_codes.USAGE_OR_CONFIG
    try:
        return _dispatch(args, command)
    except _UsageError as exc:
        return _fail(str(exc), exit_codes.USAGE_OR_CONFIG)
    except ConfigError as exc:
        return _fail(str(exc), exit_codes.USAGE_OR_CONFIG)
    except pueue_api.DaemonUnreachable:
        return _fail(_DAEMON_DOWN, exit_codes.DAEMON_UNREACHABLE)
    except _UnknownJob as exc:
        return _fail(str(exc), exit_codes.UNKNOWN_JOB)
    except (pueue_api.PueueError, JobFileError) as exc:
        return _fail(str(exc), exit_codes.INTERNAL_ERROR)
    except KeyboardInterrupt:
        return _fail("interrupted", exit_codes.INTERNAL_ERROR)
    except Exception as exc:  # noqa: BLE001 - entry point: one line, no traceback
        return _fail(f"internal error: {type(exc).__name__}: {exc}", exit_codes.INTERNAL_ERROR)


if __name__ == "__main__":
    sys.exit(main())
