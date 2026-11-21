"""Contract: config schema (docs/CONTRACTS.md section 3)."""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any, Callable

import pytest

from testqueue.config import LANES, Config, ConfigError, default_config_path, load_config

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_lanes_constant() -> None:
    assert LANES == ("gpu", "cpu")


def test_repo_config_is_valid() -> None:
    cfg = load_config(REPO_ROOT / "config.yaml")
    assert isinstance(cfg, Config)
    assert cfg.lanes["gpu"].parallel == 1
    assert cfg.lanes["cpu"].parallel >= 1
    assert cfg.results_dir.is_absolute()
    assert cfg.jobs_dir.is_absolute()


def test_fields_and_types(write_config: Callable[..., Path]) -> None:
    path = write_config()
    cfg = load_config(path)
    assert set(cfg.lanes) == {"gpu", "cpu"}
    assert cfg.lanes["cpu"].wait_timeout_seconds == 5
    assert cfg.min_free_ram_mb == 0
    assert cfg.min_free_vram_mb == 0
    assert cfg.poll_interval_seconds == 1
    assert cfg.log_tail_lines == 30
    assert cfg.status_refresh_seconds == 1
    assert cfg.status_max_finished == 15
    assert cfg.daemon_start_timeout_seconds == 5
    assert cfg.source_path == path


def test_relative_paths_resolve_against_config_folder(write_config: Callable[..., Path]) -> None:
    path = write_config()
    cfg = load_config(path)
    assert cfg.results_dir == path.parent / "results"
    assert cfg.jobs_dir == path.parent / "state" / "jobs"


def test_absolute_paths_kept(write_config: Callable[..., Path], tmp_path: Path) -> None:
    target = tmp_path / "elsewhere"
    cfg = load_config(write_config({"paths": {"results_dir": str(target)}}))
    assert cfg.results_dir == target


def test_config_is_frozen(cfg: Any) -> None:
    with pytest.raises(Exception):
        cfg.min_free_ram_mb = 1


def test_env_var_selects_config(
    write_config: Callable[..., Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    path = write_config({"result": {"log_tail_lines": 7}})
    monkeypatch.setenv("TQ_CONFIG", str(path))
    assert default_config_path() == path
    assert load_config().log_tail_lines == 7


def test_default_path_is_repo_config(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("TQ_CONFIG", raising=False)
    assert default_config_path() == REPO_ROOT / "config.yaml"


def test_missing_file(tmp_path: Path) -> None:
    with pytest.raises(ConfigError):
        load_config(tmp_path / "nope.yaml")


def test_not_yaml_mapping(tmp_path: Path) -> None:
    path = tmp_path / "config.yaml"
    path.write_text("- just\n- a list\n", encoding="utf-8")
    with pytest.raises(ConfigError):
        load_config(path)


@pytest.mark.parametrize(
    "section,key",
    [
        ("resources", "min_free_ram_mb"),
        ("resources", "min_free_vram_mb"),
        ("resources", "poll_interval_seconds"),
        ("paths", "results_dir"),
        ("paths", "jobs_dir"),
        ("result", "log_tail_lines"),
        ("status", "refresh_seconds"),
        ("status", "max_finished"),
        ("daemon", "start_timeout_seconds"),
    ],
)
def test_missing_key_is_named(
    write_config: Callable[..., Path], config_dict: dict[str, Any], section: str, key: str
) -> None:
    del config_dict[section][key]
    with pytest.raises(ConfigError, match=f"{section}.{key}".replace(".", r"\.")):
        load_config(write_config(raw=config_dict))


def test_missing_lane(write_config: Callable[..., Path], config_dict: dict[str, Any]) -> None:
    del config_dict["lanes"]["cpu"]
    with pytest.raises(ConfigError, match=r"lanes\.cpu"):
        load_config(write_config(raw=config_dict))


def test_unknown_key_rejected(write_config: Callable[..., Path], config_dict: dict[str, Any]) -> None:
    config_dict["resources"]["min_free_disk_mb"] = 5
    with pytest.raises(ConfigError, match="min_free_disk_mb"):
        load_config(write_config(raw=config_dict))


@pytest.mark.parametrize(
    "overrides,named",
    [
        ({"lanes": {"gpu": {"parallel": 2}}}, r"lanes\.gpu\.parallel"),
        ({"lanes": {"cpu": {"parallel": 0}}}, r"lanes\.cpu\.parallel"),
        ({"lanes": {"cpu": {"parallel": "two"}}}, r"lanes\.cpu\.parallel"),
        ({"lanes": {"cpu": {"parallel": True}}}, r"lanes\.cpu\.parallel"),
        ({"lanes": {"cpu": {"wait_timeout_seconds": -1}}}, r"lanes\.cpu\.wait_timeout_seconds"),
        ({"resources": {"min_free_ram_mb": -5}}, r"resources\.min_free_ram_mb"),
        ({"resources": {"min_free_ram_mb": "lots"}}, r"resources\.min_free_ram_mb"),
        ({"resources": {"poll_interval_seconds": 0}}, r"resources\.poll_interval_seconds"),
        ({"result": {"log_tail_lines": 0}}, r"result\.log_tail_lines"),
        ({"status": {"refresh_seconds": 0}}, r"status\.refresh_seconds"),
        ({"paths": {"results_dir": 5}}, r"paths\.results_dir"),
    ],
)
def test_bad_values_are_named(
    write_config: Callable[..., Path], overrides: dict[str, Any], named: str
) -> None:
    with pytest.raises(ConfigError, match=named):
        load_config(write_config(copy.deepcopy(overrides)))


def test_zero_timeout_allowed(write_config: Callable[..., Path]) -> None:
    cfg = load_config(write_config({"lanes": {"cpu": {"wait_timeout_seconds": 0}}}))
    assert cfg.lanes["cpu"].wait_timeout_seconds == 0
