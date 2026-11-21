"""The only module that runs the `pueue` / `pueued` executables (Pueue 4.0.5)."""

from __future__ import annotations

import functools
import json
import re
import shutil
import subprocess
from pathlib import Path
from typing import TypedDict

# Fixed subprocess limits, not user tunables: no client call should take this long.
_CALL_TIMEOUT_SECONDS = 30.0
_LOG_TIMEOUT_SECONDS = 120.0  # `log --full` can be large
_DAEMONIZE_TIMEOUT_SECONDS = 10.0  # `pueued -d` spawns the real daemon and exits
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_NEW_GROUP = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
_BREAKAWAY = getattr(subprocess, "CREATE_BREAKAWAY_FROM_JOB", 0)
_ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
# Client stderr when it cannot reach the daemon (exit code 1), e.g.
# "Failed to initialize client." / "Failed to connect to the daemon on 127.0.0.1:6924".
_UNREACHABLE_MARKERS = ("failed to initialize client", "failed to connect to the daemon")
_DAEMON_HINT = "Pueue daemon is not running; start it with `pueued -d`"


class PueueError(Exception):
    """A pueue command failed or returned output we cannot use."""


class DaemonUnreachable(PueueError):
    """The pueue client could not connect to the daemon."""


class TaskInfo(TypedDict):
    id: int
    group: str
    label: str
    command: str
    path: str
    state: str
    result: str | None
    exit_code: int | None
    enqueued_at: str | None
    start: str | None
    end: str | None


@functools.lru_cache(maxsize=None)
def pueue_exe(name: str = "pueue") -> str:
    """Locate `pueue` or `pueued`: PATH first, then ~/.local/bin."""
    found = shutil.which(name)
    if found:
        return found
    fallback = Path.home() / ".local" / "bin" / f"{name}.exe"
    if fallback.is_file():
        return str(fallback)
    raise PueueError(f"{name} executable not found on PATH or in {fallback.parent}; install Pueue")


def _single_key(value: object) -> tuple[str, object]:
    """Split a serde enum value: "Variant" or {"Variant": payload}."""
    if isinstance(value, str):
        return value, None
    if isinstance(value, dict) and len(value) == 1:
        key, payload = next(iter(value.items()))
        return str(key), payload
    raise PueueError(f"unexpected Pueue enum value: {value!r}")


def _opt_str(value: object) -> str | None:
    return value if isinstance(value, str) else None


def _parse_task(raw: object) -> TaskInfo:
    if not isinstance(raw, dict):
        raise PueueError(f"unexpected Pueue task entry: {type(raw).__name__}")
    variant, payload = _single_key(raw.get("status"))
    fields = payload if isinstance(payload, dict) else {}
    result: str | None = None
    exit_code: int | None = None
    state = variant.lower()
    if state == "done":
        res_name, res_payload = _single_key(fields.get("result"))
        result = res_name.lower()
        if result == "success":
            exit_code = 0
        elif result == "failed" and isinstance(res_payload, int):
            exit_code = res_payload
    label = raw.get("label")
    return TaskInfo(
        id=int(raw["id"]),
        group=str(raw.get("group", "")),
        label=label if isinstance(label, str) else "",
        command=str(raw.get("command", "")),
        path=str(raw.get("path", "")),
        state=state,
        result=result,
        exit_code=exit_code,
        enqueued_at=_opt_str(fields.get("enqueued_at")),
        start=_opt_str(fields.get("start")),
        end=_opt_str(fields.get("end")),
    )


def _load_json(text: str, what: str) -> object:
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        raise PueueError(f"could not parse {what} JSON from pueue: {exc}") from exc


def parse_status_json(text: str) -> dict[int, TaskInfo]:
    """Parse `pueue status --json` into TaskInfo keyed by task id."""
    data = _load_json(text, "status")
    if not isinstance(data, dict) or not isinstance(data.get("tasks"), dict):
        raise PueueError("pueue status JSON has no 'tasks' object")
    try:
        tasks = [_parse_task(raw) for raw in data["tasks"].values()]
    except (KeyError, TypeError, ValueError) as exc:
        raise PueueError(f"malformed task in pueue status JSON: {exc!r}") from exc
    return {task["id"]: task for task in tasks}


def parse_groups_json(text: str) -> dict[str, int]:
    """Parse `pueue group --json` into name -> parallel_tasks."""
    data = _load_json(text, "group")
    if not isinstance(data, dict):
        raise PueueError("pueue group JSON is not an object")
    out: dict[str, int] = {}
    for name, info in data.items():
        if not isinstance(info, dict) or not isinstance(info.get("parallel_tasks"), int):
            raise PueueError(f"pueue group JSON entry for {name!r} has no parallel_tasks")
        out[str(name)] = info["parallel_tasks"]
    return out


def runner_command(python_exe: str, token: str) -> str:
    """Task command for Pueue's PowerShell 5 shell: & '<exe>' -m testqueue.runner <token>."""
    quoted = python_exe.replace("'", "''")
    return f"& '{quoted}' -m testqueue.runner {token}"


def _run(args: list[str], timeout_seconds: float = _CALL_TIMEOUT_SECONDS) -> str:
    """Run `pueue --color never <args>`; return stdout or raise PueueError/DaemonUnreachable."""
    cmd = [pueue_exe(), "--color", "never", *args]
    try:
        proc = subprocess.run(
            cmd,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_seconds,
            creationflags=_NO_WINDOW,
        )
    except subprocess.TimeoutExpired as exc:
        raise PueueError(
            f"`pueue {' '.join(args)}` timed out after {timeout_seconds:g}s; "
            "check that the Pueue daemon is responsive"
        ) from exc
    except OSError as exc:
        raise PueueError(f"could not run pueue: {exc}") from exc
    if proc.returncode != 0:
        err = _ANSI_RE.sub("", proc.stderr or "").strip()
        if any(marker in err.lower() for marker in _UNREACHABLE_MARKERS):
            raise DaemonUnreachable(_DAEMON_HINT)
        first = next((line.strip() for line in err.splitlines() if line.strip()), "")
        raise PueueError(
            f"`pueue {' '.join(args)}` failed (exit {proc.returncode}): {first or 'no message'}"
        )
    return proc.stdout


def daemon_running() -> bool:
    try:
        _run(["group", "--json"])
    except DaemonUnreachable:
        return False
    return True


def start_daemon() -> None:
    """Start `pueued -d`, which spawns the detached daemon and exits; return at once."""
    exe = pueue_exe("pueued")
    base = _NO_WINDOW | _NEW_GROUP
    try:
        # Break away from the caller's job object (if allowed) so the daemon outlives it.
        proc = subprocess.Popen(
            [exe, "-d"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=base | _BREAKAWAY,
            close_fds=True,
        )
    except PermissionError:
        try:
            proc = subprocess.Popen(
                [exe, "-d"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=base,
                close_fds=True,
            )
        except OSError as exc:
            raise PueueError(f"could not start pueued: {exc}") from exc
    except OSError as exc:
        raise PueueError(f"could not start pueued: {exc}") from exc
    try:
        proc.wait(timeout=_DAEMONIZE_TIMEOUT_SECONDS)
    except subprocess.TimeoutExpired:
        pass  # still running is fine: the caller polls daemon_running()


def status() -> dict[int, TaskInfo]:
    return parse_status_json(_run(["status", "--json"]))


def groups() -> dict[str, int]:
    return parse_groups_json(_run(["group", "--json"]))


def ensure_group(name: str, parallel: int) -> None:
    """Create the group if missing, else set its parallelism only if it differs."""
    current = groups()
    if name not in current:
        try:
            _run(["group", "add", name, "--parallel", str(parallel)])
            return
        except DaemonUnreachable:
            raise
        except PueueError:
            current = groups()  # lost a race with another creator?
            if name not in current:
                raise
    if current[name] != parallel:
        _run(["parallel", str(parallel), "--group", name])


def add_stashed(group: str, label: str, cwd: Path, command: str) -> int:
    out = _run(
        [
            "add",
            "--group", group,
            "--label", label,
            "--working-directory", str(cwd),
            "--stashed",
            "--print-task-id",
            "--",
            command,
        ]
    )
    try:
        return int(out.strip())
    except ValueError as exc:
        raise PueueError(f"pueue add did not print a task id: {out.strip()[:200]!r}") from exc


def enqueue(task_id: int) -> None:
    _run(["enqueue", str(task_id)])


def log_text(task_id: int) -> str:
    """The task's complete output; PueueError if the task does not exist."""
    data = _load_json(_run(["log", str(task_id), "--json", "--full"], _LOG_TIMEOUT_SECONDS), "log")
    entry = data.get(str(task_id)) if isinstance(data, dict) else None
    if not isinstance(entry, dict):
        raise PueueError(f"Pueue has no task {task_id}")
    output = entry.get("output")
    return output if isinstance(output, str) else ""


def kill(task_id: int) -> None:
    _run(["kill", str(task_id)])


def remove(task_id: int) -> None:
    _run(["remove", str(task_id)])
