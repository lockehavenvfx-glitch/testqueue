"""Exit codes. Part of the contract: see docs/CONTRACTS.md."""

from __future__ import annotations

# tq (the CLI)
OK = 0
INTERNAL_ERROR = 1
USAGE_OR_CONFIG = 2  # bad arguments or invalid config.yaml
DAEMON_UNREACHABLE = 3  # pueued is not running or not answering
UNKNOWN_JOB = 4  # no such job ID
NOT_FINISHED = 5  # `tq result` on a job that is still queued or running

# runner (what Pueue sees as the task's exit code)
# A job normally exits with its command's own exit code. These are the extras.
RUNNER_ERROR = 70  # the runner itself failed
RESOURCES_TIMEOUT = 75  # resources never freed within the lane's timeout
COMMAND_NOT_FOUND = 127  # the command could not be started
