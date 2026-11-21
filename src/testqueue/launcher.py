"""Start the Pueue daemon if needed, set up the lanes, show the live view (CONTRACTS.md s6).

Run as `python -m testqueue.launcher [--no-watch]`. Safe to run any number of times.
"""

from __future__ import annotations

import argparse
import sys
import time

from testqueue import exit_codes, pueue_api
from testqueue.config import LANES, Config, ConfigError, load_config

# Fixed polling step while waiting for a freshly started daemon; not a user tunable
# (the overall limit is daemon.start_timeout_seconds in config.yaml).
_POLL_STEP_SECONDS = 0.25


def ensure_running(cfg: Config) -> bool:
    """Start pueued unless it already answers; True if it had to start it.

    Raises pueue_api.DaemonUnreachable if it does not answer within
    cfg.daemon_start_timeout_seconds after starting.
    """
    if pueue_api.daemon_running():
        return False
    pueue_api.start_daemon()
    deadline = time.monotonic() + cfg.daemon_start_timeout_seconds
    while True:
        if pueue_api.daemon_running():
            return True
        if time.monotonic() >= deadline:
            raise pueue_api.DaemonUnreachable(
                f"started pueued but it did not answer within "
                f"{cfg.daemon_start_timeout_seconds:g}s; check the daemon log in "
                r"%LOCALAPPDATA%\pueue and run the launcher again"
            )
        time.sleep(_POLL_STEP_SECONDS)


def ensure_lanes(cfg: Config) -> None:
    """Create the gpu and cpu groups with the configured parallelism; touch nothing else."""
    for lane in LANES:
        pueue_api.ensure_group(lane, cfg.lanes[lane].parallel)


def _describe_lanes(cfg: Config, before: dict[str, int]) -> list[str]:
    lines: list[str] = []
    for lane in LANES:
        parallel = cfg.lanes[lane].parallel
        if lane not in before:
            note = " (created)"
        elif before[lane] != parallel:
            note = f" (was {before[lane]})"
        else:
            note = ""
        lines.append(f"lane {lane}: {parallel} parallel{note}")
    return lines


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m testqueue.launcher",
        description="Start the Pueue daemon if needed, set up the lanes, show the live view.",
    )
    parser.add_argument(
        "--no-watch", action="store_true", help="set things up and exit instead of watching"
    )
    args = parser.parse_args(argv)

    try:
        cfg = load_config()
    except ConfigError as exc:
        print(f"tq: {exc}", file=sys.stderr)
        return exit_codes.USAGE_OR_CONFIG

    try:
        started = ensure_running(cfg)
        print("started daemon" if started else "daemon already running", flush=True)
        before = pueue_api.groups()
        ensure_lanes(cfg)
        for line in _describe_lanes(cfg, before):
            print(line, flush=True)
    except pueue_api.DaemonUnreachable as exc:
        print(f"tq: {exc}", file=sys.stderr)
        return exit_codes.DAEMON_UNREACHABLE
    except pueue_api.PueueError as exc:
        print(f"tq: {exc}", file=sys.stderr)
        return exit_codes.INTERNAL_ERROR

    if args.no_watch:
        return exit_codes.OK
    from testqueue import cli  # imported late: only the live view needs it

    return cli.main(["status", "--watch"])


if __name__ == "__main__":
    sys.exit(main())
