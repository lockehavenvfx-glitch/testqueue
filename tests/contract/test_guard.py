"""Contract: the resource guard (section 6, guard.py). Probes and time are faked."""

from __future__ import annotations

from typing import Any, Callable

import pytest

from testqueue import guard


class FakeTime:
    def __init__(self) -> None:
        self.now = 0.0
        self.sleeps: list[float] = []

    def clock(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


def never_called() -> int | None:
    raise AssertionError("vram probe must not be called on the cpu lane")


def test_clear_at_once(make_cfg: Callable[..., Any]) -> None:
    cfg = make_cfg({"resources": {"min_free_ram_mb": 1000, "min_free_vram_mb": 500}})
    fake = FakeTime()
    out = guard.wait_for_resources(
        "gpu", cfg, ram_probe=lambda: 4000, vram_probe=lambda: 800,
        sleep=fake.sleep, clock=fake.clock,
    )
    assert out["ok"] is True
    assert out["waited_seconds"] == 0
    assert out["free_ram_mb"] == 4000
    assert out["free_vram_mb"] == 800
    assert out["reason"] == ""
    assert fake.sleeps == []


def test_cpu_lane_ignores_vram(make_cfg: Callable[..., Any]) -> None:
    cfg = make_cfg({"resources": {"min_free_ram_mb": 1000, "min_free_vram_mb": 999999}})
    fake = FakeTime()
    out = guard.wait_for_resources(
        "cpu", cfg, ram_probe=lambda: 4000, vram_probe=never_called,
        sleep=fake.sleep, clock=fake.clock,
    )
    assert out["ok"] is True
    assert out["free_vram_mb"] is None


def test_waits_until_ram_frees(make_cfg: Callable[..., Any]) -> None:
    cfg = make_cfg(
        {
            "resources": {"min_free_ram_mb": 1000, "poll_interval_seconds": 2},
            "lanes": {"cpu": {"wait_timeout_seconds": 60}},
        }
    )
    readings = iter([100, 200, 5000])
    fake = FakeTime()
    waits: list[str] = []
    out = guard.wait_for_resources(
        "cpu", cfg, ram_probe=lambda: next(readings), vram_probe=never_called,
        sleep=fake.sleep, clock=fake.clock, on_wait=waits.append,
    )
    assert out["ok"] is True
    assert fake.sleeps == [2, 2]
    assert out["waited_seconds"] == 4
    assert out["free_ram_mb"] == 5000
    assert len(waits) == 2
    assert all("RAM" in line for line in waits)


def test_ram_timeout(make_cfg: Callable[..., Any]) -> None:
    cfg = make_cfg(
        {
            "resources": {"min_free_ram_mb": 999999, "poll_interval_seconds": 1},
            "lanes": {"cpu": {"wait_timeout_seconds": 3}},
        }
    )
    fake = FakeTime()
    out = guard.wait_for_resources(
        "cpu", cfg, ram_probe=lambda: 1234, vram_probe=never_called,
        sleep=fake.sleep, clock=fake.clock,
    )
    assert out["ok"] is False
    assert out["reason"].startswith("resources never freed")
    assert "RAM" in out["reason"]
    assert "1234" in out["reason"] and "999999" in out["reason"]
    assert 3 <= out["waited_seconds"] <= 4
    assert out["free_ram_mb"] == 1234


def test_zero_timeout_checks_once(make_cfg: Callable[..., Any]) -> None:
    cfg = make_cfg(
        {
            "resources": {"min_free_ram_mb": 999999},
            "lanes": {"cpu": {"wait_timeout_seconds": 0}},
        }
    )
    fake = FakeTime()
    out = guard.wait_for_resources(
        "cpu", cfg, ram_probe=lambda: 1, vram_probe=never_called,
        sleep=fake.sleep, clock=fake.clock,
    )
    assert out["ok"] is False
    assert fake.sleeps == []


def test_vram_timeout_on_gpu_lane(make_cfg: Callable[..., Any]) -> None:
    cfg = make_cfg(
        {
            "resources": {"min_free_ram_mb": 0, "min_free_vram_mb": 4000},
            "lanes": {"gpu": {"wait_timeout_seconds": 2}},
        }
    )
    fake = FakeTime()
    out = guard.wait_for_resources(
        "gpu", cfg, ram_probe=lambda: 8000, vram_probe=lambda: 134,
        sleep=fake.sleep, clock=fake.clock,
    )
    assert out["ok"] is False
    assert out["reason"].startswith("resources never freed")
    assert "VRAM" in out["reason"]
    assert out["free_vram_mb"] == 134


def test_unreadable_vram_counts_as_not_free(make_cfg: Callable[..., Any]) -> None:
    cfg = make_cfg({"lanes": {"gpu": {"wait_timeout_seconds": 1}}})
    fake = FakeTime()
    out = guard.wait_for_resources(
        "gpu", cfg, ram_probe=lambda: 8000, vram_probe=lambda: None,
        sleep=fake.sleep, clock=fake.clock,
    )
    assert out["ok"] is False
    assert out["free_vram_mb"] is None
    assert "nvidia-smi" in out["reason"]


def test_unknown_lane_rejected(cfg: Any) -> None:
    with pytest.raises(ValueError):
        guard.wait_for_resources("tpu", cfg, ram_probe=lambda: 1, vram_probe=lambda: 1)


def test_real_ram_probe_is_sane() -> None:
    free = guard.free_ram_mb()
    assert isinstance(free, int)
    assert 0 < free < 4_000_000


def test_real_vram_probe_type() -> None:
    free = guard.free_vram_mb()  # reads nvidia-smi only; allocates nothing
    assert free is None or (isinstance(free, int) and free >= 0)
