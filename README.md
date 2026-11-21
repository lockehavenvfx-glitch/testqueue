# Test Queue

One shared queue for every Claude Code session on this machine. GPU jobs run
strictly one at a time; CPU jobs run with a small configurable parallelism.
[Pueue](https://github.com/Nukesor/pueue) is the engine, `tq` is a thin
wrapper that adds lanes, a resource guard and a short result file per job.

## Start it

Double-click the **Test Queue** desktop shortcut, or run
`scripts\launch_testqueue.cmd`. The launcher starts the Pueue daemon if it
is not already running, makes sure the `gpu` and `cpu` lanes exist with the
configured parallelism, and shows a live status view. Running it again is
safe. Closing the window does not stop the daemon or the queue.

## Use it

```
tq submit --lane gpu --project myproj -- pytest tests/gpu      # prints a job ID, returns at once
tq submit --lane cpu --project myproj -- pytest -m "not gpu"
tq submit --lane cpu --project myproj --shell -- npm run build "&&" npm test

tq status                      # everything: running, waiting, queued, passed, failed
tq status --project myproj     # one project
tq status --watch              # live view (what the launcher shows)
tq status --json               # machine-readable

tq result 12                   # short summary: outcome, exit code, failed tests, output tail
tq result 12 --json            # the raw result file
tq log 12                      # full output
tq cancel 12                   # remove a queued job or kill a running one
```

- A job runs in the directory it was submitted from, with the submitting
  shell's environment (so an activated virtualenv carries over).
- Without `--shell` the command runs directly, no shell. With `--shell` the
  words are joined and run through `cmd.exe`.
- `tq result` exits 5 while a job is still queued or running, 4 for an
  unknown ID, 0 once a result exists (whether the job passed or failed).
- `waiting` in the status view means the job has its lane slot but the
  machine does not have the configured free RAM/VRAM yet. It re-checks every
  `poll_interval_seconds` and fails with outcome `resources_timeout`
  ("resources never freed") after the lane's `wait_timeout_seconds`.

Result files are in `results\<id>.json`.

- When a job's command exits, or the job is cancelled, every process the
  command started is killed with it. Tests must not rely on leaving
  something running in the background.
- A job whose runner died without writing a result (daemon crash, raw
  `pueue kill`) is reported by `tq result` as `runner_error`.

## How sessions learn to use it

`tq` is on PATH, so any Claude Code session can call it. What tells them to
is an instruction, in one of three places:

| Where | Applies to |
| --- | --- |
| `C:\Users\Admin\.claude\CLAUDE.md` (user-level, installed 2026-11-21) | Every session started after that date, in any project. A copy is kept in `docs/GLOBAL_CLAUDE.md`; if you change one, change the other. |
| A project's own `CLAUDE.md`, using `CLAUDE_SNIPPET.md` | That project only. Optional now; useful for stating exactly which of the project's tests are GPU and which are CPU. The global rules defer to it. |
| A one-line message in a running session | Sessions that were already open and have not re-read their instructions: `Read C:\Users\Admin\.claude\CLAUDE.md and follow it.` |

This is an instruction, not an enforced lock: nothing technically stops a
session from running a GPU test directly. If one does, tell it to re-read
the rules.

The live view is the check: when a session runs tests, a job appears under
its project name.

## If Claude runs out of tokens (or every session is closed)

The queue keeps going. Pueue and `tq` are ordinary programs on this machine
and use no Claude tokens, so every job already submitted runs to completion,
one after another, and writes its result file.

What stops is the Claude side:

- No new jobs are submitted, so the queue drains and then sits idle.
- Nobody reads the results. They wait in `results\<id>.json` and in
  `tq status`; a session that resumes runs `tq result <id>` for the job IDs
  it noted and carries on from there.
- Failed tests are not fixed and resubmitted until a session is running.

You can still drive it by hand from any terminal: `tq status`,
`tq result <id>`, `tq cancel <id>` and `tq submit ...` need no Claude.

## Change parallelism and thresholds

Edit `config.yaml`:

| Setting | Meaning |
| --- | --- |
| `lanes.cpu.parallel` | CPU jobs at once. Run the launcher again to apply. |
| `lanes.gpu.parallel` | Must stay 1. |
| `lanes.<lane>.wait_timeout_seconds` | How long a job waits in its slot for resources. |
| `resources.min_free_ram_mb` | Free RAM a job needs before it starts (both lanes). |
| `resources.min_free_vram_mb` | Free VRAM a GPU-lane job needs before it starts. |
| `resources.poll_interval_seconds` | How often a waiting job re-checks. |
| `result.log_tail_lines` | Output lines kept in the result file. |
| `status.refresh_seconds`, `status.max_finished` | Live view refresh and history length. |

Thresholds, timeouts and tail length are read when each job starts, so
those changes apply to the next job with no restart. Lane parallelism is
applied by the launcher.

## If the daemon dies

`tq` prints `Pueue daemon is not running` and exits 3. Run the launcher (or
the shortcut) again. Queued jobs and history are kept in
`%LOCALAPPDATA%\pueue` and come back. A job that was running when the
daemon died is not resumed: `tq result <id>` reports it as `runner_error`;
resubmit it.

To stop the daemon on purpose: `pueue shutdown`.

The daemon does not start at Windows login (a deliberate choice); start it
with the shortcut after a reboot.

Closing the status window with Ctrl+C may show cmd's "Terminate batch job
(Y/N)?" prompt; either answer closes it and the queue keeps running.

## Set up on a fresh machine

1. Put `pueue.exe` and `pueued.exe` (4.0.5 or later, from the Pueue GitHub
   releases) in a folder on PATH.
2. Run `python -m pip install -e .` in this repo with the global Python
   (puts `tq` on PATH). For development, create `.venv` and install the
   same plus `pytest mypy types-PyYAML`.
3. Run `powershell -ExecutionPolicy Bypass -File scripts\create_shortcut.ps1`.
4. Copy `docs/GLOBAL_CLAUDE.md` to `%USERPROFILE%\.claude\CLAUDE.md`.

## Things not to do

- `pueue clean` and `pueue reset` wipe Pueue's history and make job IDs
  start again from 0. Result files of old jobs stay until a new job reuses
  the ID.
- Plain `pueue` commands work alongside `tq`, but tasks added with
  `pueue add` skip the resource guard and get no result file.

## Where things are

| What | Where |
| --- | --- |
| `pueue.exe`, `pueued.exe` (4.0.5) | `C:\Users\Admin\.local\bin` |
| `tq.exe` | `...\Python310\Scripts` (editable install of this repo) |
| Pueue state, logs, config | `%LOCALAPPDATA%\pueue`, `%APPDATA%\pueue\pueue.yml` |
| Job specs and results | `state\jobs\`, `results\` in this repo |
| Rules every session loads | `C:\Users\Admin\.claude\CLAUDE.md` (copy: `docs/GLOBAL_CLAUDE.md`) |
| Desktop shortcut | `Desktop\Test Queue.lnk` (recreate with `scripts\create_shortcut.ps1`) |

## Develop

```
.venv\Scripts\python -m pytest tests/contract -q       # no daemon needed
.venv\Scripts\python -m pytest tests/integration -q -s # live daemon, trivial jobs
.venv\Scripts\python -m mypy
```
The design is in `PLAN.md`, the interfaces in `docs/CONTRACTS.md`.
