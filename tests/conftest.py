"""Shared fixtures. Contract tests never touch the daemon, GPU or network."""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any, Callable

import pytest
import yaml

BASE_CONFIG: dict[str, Any] = {
    "lanes": {
        "gpu": {"parallel": 1, "wait_timeout_seconds": 5},
        "cpu": {"parallel": 1, "wait_timeout_seconds": 5},
    },
    "resources": {
        "min_free_ram_mb": 0,
        "min_free_vram_mb": 0,
        "poll_interval_seconds": 1,
    },
    "paths": {"results_dir": "results", "jobs_dir": "state/jobs"},
    "result": {"log_tail_lines": 30},
    "status": {"refresh_seconds": 1, "max_finished": 15},
    "daemon": {"start_timeout_seconds": 5},
}


def deep_update(base: dict[str, Any], changes: dict[str, Any]) -> dict[str, Any]:
    for key, value in changes.items():
        if isinstance(value, dict) and isinstance(base.get(key), dict):
            deep_update(base[key], value)
        else:
            base[key] = value
    return base


@pytest.fixture
def config_dict() -> dict[str, Any]:
    return copy.deepcopy(BASE_CONFIG)


@pytest.fixture
def write_config(tmp_path: Path) -> Callable[..., Path]:
    """write_config({...overrides}) -> path to a config.yaml under tmp_path."""

    def _write(overrides: dict[str, Any] | None = None, raw: dict[str, Any] | None = None) -> Path:
        data = raw if raw is not None else deep_update(copy.deepcopy(BASE_CONFIG), overrides or {})
        path = tmp_path / "config.yaml"
        path.write_text(yaml.safe_dump(data), encoding="utf-8")
        return path

    return _write


@pytest.fixture
def make_cfg(write_config: Callable[..., Path]) -> Callable[..., Any]:
    """make_cfg({...overrides}) -> loaded Config rooted in tmp_path."""

    def _make(overrides: dict[str, Any] | None = None) -> Any:
        from testqueue.config import load_config

        return load_config(write_config(overrides))

    return _make


@pytest.fixture
def cfg(make_cfg: Callable[..., Any]) -> Any:
    return make_cfg()
