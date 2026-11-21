"""Load and validate config.yaml (docs/CONTRACTS.md section 3)."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

LANES: tuple[str, ...] = ("gpu", "cpu")

_SECTIONS: dict[str, tuple[str, ...]] = {
    "lanes": LANES,
    "resources": ("min_free_ram_mb", "min_free_vram_mb", "poll_interval_seconds"),
    "paths": ("results_dir", "jobs_dir"),
    "result": ("log_tail_lines",),
    "status": ("refresh_seconds", "max_finished"),
    "daemon": ("start_timeout_seconds",),
}
_LANE_KEYS: tuple[str, ...] = ("parallel", "wait_timeout_seconds")


class ConfigError(Exception):
    """The config file is missing, unreadable or invalid."""


@dataclass(frozen=True)
class LaneConfig:
    parallel: int
    wait_timeout_seconds: float


@dataclass(frozen=True)
class Config:
    lanes: dict[str, LaneConfig]
    min_free_ram_mb: int
    min_free_vram_mb: int
    poll_interval_seconds: float
    results_dir: Path
    jobs_dir: Path
    log_tail_lines: int
    status_refresh_seconds: float
    status_max_finished: int
    daemon_start_timeout_seconds: float
    source_path: Path


def default_config_path() -> Path:
    """$TQ_CONFIG if set, else config.yaml in the repo root."""
    env = os.environ.get("TQ_CONFIG")
    if env:
        return Path(env)
    return Path(__file__).resolve().parents[2] / "config.yaml"


def _mapping(value: object, key: str, expected: tuple[str, ...], path: Path) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ConfigError(f"{key} must be a mapping in {path}; fix the config file")
    for name in value:
        if name not in expected:
            dotted = f"{key}.{name}" if key else str(name)
            raise ConfigError(f"unknown config key {dotted} in {path}; remove it")
    for name in expected:
        if name not in value:
            dotted = f"{key}.{name}" if key else name
            raise ConfigError(f"missing config key {dotted} in {path}; add it")
    return value


def _int(value: object, key: str, minimum: int, path: Path) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ConfigError(f"{key} must be an integer in {path}, got {value!r}")
    if value < minimum:
        raise ConfigError(f"{key} must be >= {minimum} in {path}, got {value}")
    return value


def _number(value: object, key: str, path: Path, *, allow_zero: bool) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ConfigError(f"{key} must be a number in {path}, got {value!r}")
    if value < 0 or (value == 0 and not allow_zero):
        bound = ">= 0" if allow_zero else "> 0"
        raise ConfigError(f"{key} must be {bound} in {path}, got {value}")
    return float(value)


def _dir(value: object, key: str, path: Path) -> Path:
    if not isinstance(value, str) or not value:
        raise ConfigError(f"{key} must be a non-empty path string in {path}, got {value!r}")
    result = Path(value)
    if not result.is_absolute():
        result = Path(os.path.abspath(path.parent)) / result
    return result


def load_config(path: Path | None = None) -> Config:
    """Read and validate the config file; ConfigError names the bad dotted key."""
    source = path if path is not None else default_config_path()
    try:
        text = source.read_text(encoding="utf-8")
    except OSError as exc:
        raise ConfigError(f"cannot read config file {source}: {exc}; check TQ_CONFIG") from exc
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise ConfigError(f"config file {source} is not valid YAML: {exc}") from exc

    root = _mapping(data, "", tuple(_SECTIONS), source)
    sections = {name: _mapping(root[name], name, keys, source) for name, keys in _SECTIONS.items()}

    lanes: dict[str, LaneConfig] = {}
    for lane in LANES:
        prefix = f"lanes.{lane}"
        raw = _mapping(sections["lanes"][lane], prefix, _LANE_KEYS, source)
        parallel = _int(raw["parallel"], f"{prefix}.parallel", 1, source)
        if lane == "gpu" and parallel != 1:
            raise ConfigError(f"{prefix}.parallel must be 1 in {source} (one GPU), got {parallel}")
        timeout = _number(
            raw["wait_timeout_seconds"], f"{prefix}.wait_timeout_seconds", source, allow_zero=True
        )
        lanes[lane] = LaneConfig(parallel=parallel, wait_timeout_seconds=timeout)

    res = sections["resources"]
    paths = sections["paths"]
    return Config(
        lanes=lanes,
        min_free_ram_mb=_int(res["min_free_ram_mb"], "resources.min_free_ram_mb", 0, source),
        min_free_vram_mb=_int(res["min_free_vram_mb"], "resources.min_free_vram_mb", 0, source),
        poll_interval_seconds=_number(
            res["poll_interval_seconds"], "resources.poll_interval_seconds", source,
            allow_zero=False,
        ),
        results_dir=_dir(paths["results_dir"], "paths.results_dir", source),
        jobs_dir=_dir(paths["jobs_dir"], "paths.jobs_dir", source),
        log_tail_lines=_int(
            sections["result"]["log_tail_lines"], "result.log_tail_lines", 1, source
        ),
        status_refresh_seconds=_number(
            sections["status"]["refresh_seconds"], "status.refresh_seconds", source,
            allow_zero=False,
        ),
        status_max_finished=_int(
            sections["status"]["max_finished"], "status.max_finished", 1, source
        ),
        daemon_start_timeout_seconds=_number(
            sections["daemon"]["start_timeout_seconds"], "daemon.start_timeout_seconds", source,
            allow_zero=False,
        ),
        source_path=source,
    )
