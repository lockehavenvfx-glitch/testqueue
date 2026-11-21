# Contracts

The interfaces every module is built against. `tests/contract/` enforces them.

## 1. CLI surface (`tq`)

```
tq submit --lane gpu|cpu --project <name> [--shell] -- <command...>
tq status [--project <name>] [--json] [--all] [--watch]
tq result <id> [--json]
tq log <id>
tq cancel <id>
tq --version
```

### submit
- `--lane` and `--project` are required. Project matches `[A-Za-z0-9._-]+`.
- Everything after `--` is the command. Without `--shell` it is an argv list
  run directly (no shell; the program is located with `shutil.which`, so
  `.cmd`/`.bat` shims work). With `--shell` the arguments are joined with
  spaces into one string and run through `cmd.exe` (for `&&`, pipes, etc.).
- Working directory is the caller's current directory.
- Steps, in this order: `pueue_api.add_stashed` (group = lane, label =
  project, cwd, command = `pueue_api.runner_command(sys.executable, token)`)
  → `jobs.write_spec` → `jobs.delete_result` (stale file from a reused ID)
  → `pueue_api.enqueue`.
- stdout: the job ID and a newline, nothing else. Exit 0. Never waits for
  the job.

### status
- Shows only tasks in the `gpu` and `cpu` groups. `--project` filters on
  the Pueue label.
- Job states: `queued`, `waiting` (in its slot, resource guard not clear),
  `running`, `passed`, `failed`, `cancelled`.
  - Pueue `stashed`/`queued`/`locked`/`paused` → `queued`.
  - Pueue `running` → `waiting` if the spec's phase is `waiting_resources`,
    else `running`.
  - Pueue `done` → `passed` when result is `success`; `cancelled` when a
    result file exists with outcome `cancelled`; otherwise `failed`.
- Text output: a header line with counts per state, then active jobs
  (running, waiting, queued), then the most recent `status.max_finished`
  finished jobs (all of them with `--all`; most recent = latest end time,
  ties broken by higher job ID). Each row shows ID, lane,
  project, state, exit code if any, start time, and the user's command
  (from the spec, not the runner wrapper).
- `--json`: a JSON array, one object per job, keys exactly:
  `job_id, lane, project, state, exit_code, command_line, cwd, started_at,
  ended_at`. Not truncated by `max_finished`.
- `--watch`: redraw every `status.refresh_seconds` until Ctrl+C (exit 0).
  If the daemon is unreachable, say so and keep retrying.

### result
- Result file exists → print a short summary (job, project, lane, outcome,
  exit code, times, command, cwd, message, failed tests, output tail), or
  the raw file with `--json`. Exit 0 whether the job passed or failed.
- No result file, task still stashed/queued/running → one line saying so,
  exit 5.
- No result file, task done (runner crashed or was killed outside tq) →
  synthesize a result from Pueue's task info and log tail with outcome
  `runner_error`, write it, print it, exit 0.
- No such task and no result file → exit 4.

### log
- Prints the job's full output (`pueue_api.log_text`). Unknown ID → exit 4.

### cancel
- Queued/stashed → `pueue_api.remove`. Running → `pueue_api.kill`.
  Then write a result with outcome `cancelled` unless one already exists.
- Already finished → say so, exit 0, change nothing. Unknown ID → exit 4.

### Errors
- Usage errors → argparse message, exit 2. `ConfigError` → exit 2.
- `DaemonUnreachable` → `tq: Pueue daemon is not running. Start it with the
  "Test Queue" desktop shortcut or scripts\launch_testqueue.cmd`, exit 3.
- Any other `PueueError` or unexpected exception → one line, exit 1.

## 2. Exit codes

See `src/testqueue/exit_codes.py`.

| Code | tq meaning |
| --- | --- |
| 0 | ok |
| 1 | internal error |
| 2 | usage or config error |
| 3 | Pueue daemon unreachable |
| 4 | unknown job ID |
| 5 | result not ready (job queued or running) |

Runner (the Pueue task's exit code): the command's own exit code, or
70 runner error, 75 resources never freed, 127 command could not start.

## 3. Config schema (`config.yaml`)

Location: `$TQ_CONFIG` if set, else `config.yaml` in the repo root (two
levels above the package directory; the package is installed editable).

```yaml
lanes:
  gpu: {parallel: 1, wait_timeout_seconds: 7200}   # parallel must be 1
  cpu: {parallel: 1, wait_timeout_seconds: 3600}   # parallel int >= 1
resources:
  min_free_ram_mb: 2048        # int >= 0
  min_free_vram_mb: 2048       # int >= 0
  poll_interval_seconds: 15    # number > 0
paths:
  results_dir: results         # relative → resolved against the config file's folder
  jobs_dir: state/jobs
result:
  log_tail_lines: 30           # int >= 1
status:
  refresh_seconds: 3           # number > 0
  max_finished: 15             # int >= 1
daemon:
  start_timeout_seconds: 15    # number > 0
```

All keys required. Missing key, unknown key, wrong type (bools are not
numbers) or out-of-range value → `ConfigError` whose message names the
dotted key, e.g. `resources.min_free_ram_mb`. `wait_timeout_seconds` is a
number >= 0.

```python
LANES: tuple[str, ...] = ("gpu", "cpu")
class ConfigError(Exception): ...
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
    results_dir: Path            # absolute
    jobs_dir: Path               # absolute
    log_tail_lines: int
    status_refresh_seconds: float
    status_max_finished: int
    daemon_start_timeout_seconds: float
    source_path: Path
def default_config_path() -> Path
def load_config(path: Path | None = None) -> Config
```

## 4. Job spec (`<jobs_dir>/<job_id>.json`) and token file

```python
class JobSpec(TypedDict):
    job_id: int
    token: str            # uuid4 hex
    project: str
    lane: str             # "gpu" | "cpu"
    command: list[str]    # argv; one element when shell is true
    shell: bool
    cwd: str
    submitted_at: str     # ISO 8601 with offset
    phase: str            # "submitted" | "waiting_resources" | "running" | "finished"
```
`<jobs_dir>/tokens/<token>` holds the job ID as text. The runner deletes it
when the job finishes.

## 5. Result file (`<results_dir>/<job_id>.json`)

```python
class JobResult(TypedDict):
    schema_version: int        # 1
    job_id: int
    project: str
    lane: str                  # "gpu" | "cpu"
    command: list[str]
    command_line: str          # display form
    shell: bool
    cwd: str
    submitted_at: str | None
    started_at: str | None     # runner got its slot (before the resource wait)
    ended_at: str
    duration_seconds: float    # ended_at - started_at, 0.0 if never started
    wait_seconds: float        # time spent in the resource guard
    exit_code: int | None      # None only for cancelled
    passed: bool               # outcome == "passed"
    outcome: str               # "passed" | "failed" | "resources_timeout" | "cancelled" | "runner_error"
    message: str               # "" or a one-line explanation
    free_ram_mb: int | None    # last guard reading
    free_vram_mb: int | None   # gpu lane only
    is_pytest: bool
    failed_tests: list[str]    # pytest node IDs; [] when none or not pytest
    output_tail: list[str]     # last log_tail_lines lines, no line endings
```
All keys always present. `resources_timeout` → `exit_code` 75 and
`message` starts with `resources never freed`.

## 6. Module interfaces

### jobs.py
```python
OUTCOMES: tuple[str, ...]
class JobFileError(Exception): ...
def now_iso() -> str                         # local time, ISO 8601 with offset, seconds precision or finer
def new_token() -> str
def command_line(command: list[str], shell: bool) -> str
def spec_path(cfg: Config, job_id: int) -> Path
def result_path(cfg: Config, job_id: int) -> Path
def write_spec(cfg: Config, spec: JobSpec) -> Path        # also writes the token file; creates dirs
def read_spec(cfg: Config, job_id: int) -> JobSpec | None
def resolve_token(cfg: Config, token: str) -> int         # JobFileError if missing/corrupt
def remove_token(cfg: Config, token: str) -> None         # no error if absent
def set_phase(cfg: Config, job_id: int, phase: str) -> None
def validate_result(data: Mapping[str, object]) -> None   # ValueError naming the bad key
def write_result(cfg: Config, result: JobResult) -> Path  # validates, atomic, creates dirs
def read_result(cfg: Config, job_id: int) -> JobResult | None
def delete_result(cfg: Config, job_id: int) -> None       # no error if absent
```

### pueue_api.py
```python
class PueueError(Exception): ...
class DaemonUnreachable(PueueError): ...
class TaskInfo(TypedDict):
    id: int
    group: str
    label: str            # "" when none
    command: str
    path: str
    state: str            # "stashed" | "queued" | "running" | "paused" | "locked" | "done"
    result: str | None    # done only: "success" | "failed" | "killed" | other, lowercased
    exit_code: int | None # done: 0 for success, N for Failed(N), else None
    enqueued_at: str | None
    start: str | None
    end: str | None
def pueue_exe(name: str = "pueue") -> str    # PATH, then ~/.local/bin; PueueError if absent
def parse_status_json(text: str) -> dict[int, TaskInfo]   # pure
def parse_groups_json(text: str) -> dict[str, int]        # name → parallel_tasks; pure
def runner_command(python_exe: str, token: str) -> str    # PowerShell-safe: & '<exe>' -m testqueue.runner <token>
def daemon_running() -> bool
def start_daemon() -> None                                # pueued -d, detached; returns at once
def status() -> dict[int, TaskInfo]
def groups() -> dict[str, int]
def ensure_group(name: str, parallel: int) -> None        # create if missing, set parallel if different
def add_stashed(group: str, label: str, cwd: Path, command: str) -> int
def enqueue(task_id: int) -> None
def log_text(task_id: int) -> str                         # full output; PueueError if no such task
def kill(task_id: int) -> None
def remove(task_id: int) -> None
```
Every function that talks to the daemon raises `DaemonUnreachable` when it
is not answering. Subprocess calls use a timeout and never open a window.

### guard.py
```python
class GuardOutcome(TypedDict):
    ok: bool
    waited_seconds: float
    free_ram_mb: int
    free_vram_mb: int | None
    reason: str            # "" when ok; else starts with "resources never freed"
def free_ram_mb() -> int             # ctypes GlobalMemoryStatusEx, available physical
def free_vram_mb() -> int | None     # nvidia-smi memory.free, min across GPUs; None if unavailable
def wait_for_resources(
    lane: str, cfg: Config, *,
    ram_probe: Callable[[], int] = free_ram_mb,
    vram_probe: Callable[[], int | None] = free_vram_mb,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
    on_wait: Callable[[str], None] | None = None,   # called with a one-line reason before each sleep
) -> GuardOutcome
```
Checks at once; if clear returns with `waited_seconds == 0`. Otherwise
sleeps `poll_interval_seconds` and re-checks until the lane's
`wait_timeout_seconds` has elapsed. The cpu lane never calls `vram_probe`.
On the gpu lane a `None` VRAM reading counts as not free. The reason names
what was short and by how much.

### pytest_parse.py
```python
def is_pytest_command(command: list[str]) -> bool   # pytest / py.test / "python -m pytest" / shell string containing pytest
def failed_test_from_line(line: str) -> str | None
def collect_failed_tests(lines: Iterable[str]) -> list[str]   # ordered, de-duplicated
```
Recognises summary lines (`FAILED path::test - msg`, `ERROR path::test`)
and verbose lines (`path::test FAILED [ 50%]`). Strips ANSI colour codes.

### runner.py
```python
def run_job(
    token: str, cfg: Config, *,
    ram_probe: Callable[[], int] = guard.free_ram_mb,
    vram_probe: Callable[[], int | None] = guard.free_vram_mb,
    sleep: Callable[[float], None] = time.sleep,
    out: BinaryIO | None = None,      # default sys.stdout.buffer
) -> int
def main(argv: list[str] | None = None) -> int      # python -m testqueue.runner <token>
```
`run_job`: resolve token → read spec → phase `waiting_resources` → guard →
on timeout write a `resources_timeout` result and return 75 without
starting the command → phase `running` → run the command in `spec.cwd`
with stdin closed, stdout and stderr merged, every byte copied to `out`
as it arrives → write the result → phase `finished`, remove the token →
return the command's exit code. Guard waits print a line to `out` so the
log shows why nothing is happening. A command that cannot be started →
outcome `failed`, exit code 127, message says why. Any unexpected
exception → best-effort `runner_error` result, return 70.

### cli.py
```python
def main(argv: list[str] | None = None) -> int
```
Calls Pueue only as `pueue_api.<name>(...)` (module attribute access, so
tests can monkeypatch). `launcher.py` likewise, and it calls `cli.main`
as `cli.main(...)` and time as `time.sleep` / `time.monotonic`.

### launcher.py
```python
def ensure_running(cfg: Config) -> bool   # True if it had to start the daemon
def ensure_lanes(cfg: Config) -> None
def main(argv: list[str] | None = None) -> int    # [--no-watch]
```
`main`: load config → `ensure_running` (start `pueued` only if
`daemon_running()` is false, then poll until it answers or
`daemon.start_timeout_seconds` passes) → `ensure_lanes` → unless
`--no-watch`, hand over to `cli.main(["status", "--watch"])`. Safe to run
any number of times.
