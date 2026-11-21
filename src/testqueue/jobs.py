"""Job spec, token and result files (docs/CONTRACTS.md sections 4 and 5)."""

from __future__ import annotations

import json
import os
import subprocess
import uuid
from datetime import datetime
from pathlib import Path
from typing import Mapping, TypedDict, cast

from testqueue.config import LANES, Config

OUTCOMES: tuple[str, ...] = ("passed", "failed", "resources_timeout", "cancelled", "runner_error")
SCHEMA_VERSION = 1
RESOURCES_TIMEOUT_EXIT_CODE = 75
RESOURCES_TIMEOUT_PREFIX = "resources never freed"


class JobFileError(Exception):
    """A job spec, token or result file is missing or corrupt."""


class JobSpec(TypedDict):
    job_id: int
    token: str
    project: str
    lane: str
    command: list[str]
    shell: bool
    cwd: str
    submitted_at: str
    phase: str


class JobResult(TypedDict):
    schema_version: int
    job_id: int
    project: str
    lane: str
    command: list[str]
    command_line: str
    shell: bool
    cwd: str
    submitted_at: str | None
    started_at: str | None
    ended_at: str
    duration_seconds: float
    wait_seconds: float
    exit_code: int | None
    passed: bool
    outcome: str
    message: str
    free_ram_mb: int | None
    free_vram_mb: int | None
    is_pytest: bool
    failed_tests: list[str]
    output_tail: list[str]


def now_iso() -> str:
    """Local time, ISO 8601 with UTC offset, millisecond precision."""
    return datetime.now().astimezone().isoformat(timespec="milliseconds")


def new_token() -> str:
    return uuid.uuid4().hex


def command_line(command: list[str], shell: bool) -> str:
    """Display form of a command: the shell string as-is, else a Windows-quoted argv."""
    if shell:
        return " ".join(command)
    return subprocess.list2cmdline(command)


def spec_path(cfg: Config, job_id: int) -> Path:
    return cfg.jobs_dir / f"{job_id}.json"


def result_path(cfg: Config, job_id: int) -> Path:
    return cfg.results_dir / f"{job_id}.json"


def _token_path(cfg: Config, token: str) -> Path:
    if not token.isalnum():
        raise JobFileError(f"invalid job token {token!r}; tokens are hex strings")
    return cfg.jobs_dir / "tokens" / token


def _write_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.tmp")
    try:
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            tmp.unlink()


def _read_json(path: Path) -> object | None:
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise JobFileError(f"cannot read {path}: {exc}") from exc
    try:
        return cast(object, json.loads(text))
    except json.JSONDecodeError as exc:
        raise JobFileError(f"{path} is not valid JSON ({exc}); delete it or inspect it") from exc


def write_spec(cfg: Config, spec: JobSpec) -> Path:
    """Write the spec and its token file atomically; creates directories."""
    path = spec_path(cfg, spec["job_id"])
    _write_atomic(path, json.dumps(spec, indent=2) + "\n")
    _write_atomic(_token_path(cfg, spec["token"]), f"{spec['job_id']}\n")
    return path


def read_spec(cfg: Config, job_id: int) -> JobSpec | None:
    path = spec_path(cfg, job_id)
    data = _read_json(path)
    if data is None:
        return None
    if not isinstance(data, dict):
        raise JobFileError(f"{path} does not hold a JSON object; delete it or inspect it")
    return cast(JobSpec, data)


def resolve_token(cfg: Config, token: str) -> int:
    path = _token_path(cfg, token)
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        raise JobFileError(f"unknown job token {token}: no file {path}") from exc
    except OSError as exc:
        raise JobFileError(f"cannot read token file {path}: {exc}") from exc
    try:
        return int(text.strip())
    except ValueError as exc:
        raise JobFileError(f"token file {path} is corrupt: {text.strip()!r}") from exc


def remove_token(cfg: Config, token: str) -> None:
    _token_path(cfg, token).unlink(missing_ok=True)


def set_phase(cfg: Config, job_id: int, phase: str) -> None:
    spec = read_spec(cfg, job_id)
    if spec is None:
        raise JobFileError(f"no job spec {spec_path(cfg, job_id)} to update")
    spec["phase"] = phase
    _write_atomic(spec_path(cfg, job_id), json.dumps(spec, indent=2) + "\n")


_RESULT_TYPES: dict[str, tuple[type, ...]] = {
    "schema_version": (int,),
    "job_id": (int,),
    "project": (str,),
    "lane": (str,),
    "command": (list,),
    "command_line": (str,),
    "shell": (bool,),
    "cwd": (str,),
    "submitted_at": (str, type(None)),
    "started_at": (str, type(None)),
    "ended_at": (str,),
    "duration_seconds": (int, float),
    "wait_seconds": (int, float),
    "exit_code": (int, type(None)),
    "passed": (bool,),
    "outcome": (str,),
    "message": (str,),
    "free_ram_mb": (int, type(None)),
    "free_vram_mb": (int, type(None)),
    "is_pytest": (bool,),
    "failed_tests": (list,),
    "output_tail": (list,),
}
_STR_LISTS: tuple[str, ...] = ("command", "failed_tests", "output_tail")


def validate_result(data: Mapping[str, object]) -> None:
    """Raise ValueError naming the first bad key."""
    for key in data:
        if key not in _RESULT_TYPES:
            raise ValueError(f"result has unknown key {key}")
    for key, kinds in _RESULT_TYPES.items():
        if key not in data:
            raise ValueError(f"result is missing key {key}")
        value = data[key]
        if isinstance(value, bool) and bool not in kinds:
            raise ValueError(f"result key {key} has wrong type bool")
        if not isinstance(value, kinds):
            raise ValueError(f"result key {key} has wrong type {type(value).__name__}")
    for key in _STR_LISTS:
        items = cast(list[object], data[key])
        if not all(isinstance(item, str) for item in items):
            raise ValueError(f"result key {key} must be a list of strings")
    if data["schema_version"] != SCHEMA_VERSION:
        raise ValueError(f"result key schema_version must be {SCHEMA_VERSION}")
    if data["lane"] not in LANES:
        raise ValueError(f"result key lane must be one of {LANES}, got {data['lane']!r}")
    outcome = data["outcome"]
    if outcome not in OUTCOMES:
        raise ValueError(f"result key outcome must be one of {OUTCOMES}, got {outcome!r}")
    if data["passed"] != (outcome == "passed"):
        raise ValueError("result key passed must be true exactly when outcome is 'passed'")
    if outcome == "resources_timeout":
        if data["exit_code"] != RESOURCES_TIMEOUT_EXIT_CODE:
            raise ValueError(
                f"result key exit_code must be {RESOURCES_TIMEOUT_EXIT_CODE} "
                "for outcome resources_timeout"
            )
        if not cast(str, data["message"]).startswith(RESOURCES_TIMEOUT_PREFIX):
            raise ValueError(
                f"result key message must start with {RESOURCES_TIMEOUT_PREFIX!r} "
                "for outcome resources_timeout"
            )


def write_result(cfg: Config, result: JobResult) -> Path:
    """Validate, then write the result file atomically; creates directories."""
    validate_result(cast(Mapping[str, object], result))
    path = result_path(cfg, result["job_id"])
    _write_atomic(path, json.dumps(result, indent=2) + "\n")
    return path


def read_result(cfg: Config, job_id: int) -> JobResult | None:
    path = result_path(cfg, job_id)
    data = _read_json(path)
    if data is None:
        return None
    if not isinstance(data, dict):
        raise JobFileError(f"{path} does not hold a JSON object; delete it or inspect it")
    return cast(JobResult, data)


def delete_result(cfg: Config, job_id: int) -> None:
    result_path(cfg, job_id).unlink(missing_ok=True)
