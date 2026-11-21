# Test Queue: plan

One shared queue that every Claude Code session on this machine submits tests
to. Pueue is the engine; `tq` is a thin Python wrapper that adds lanes, a
resource guard and a small result file per job.

## Facts checked on this machine (2026-11-21)

- Pueue 4.0.5 Windows binaries from the GitHub release, SHA-256 verified,
  installed to `C:\Users\Admin\.local\bin` (already on the user PATH, so no
  PATH change and no admin rights).
- `pueued -d` starts a background daemon. State lives in
  `%LOCALAPPDATA%\pueue` and survives daemon restarts.
- Pueue runs task commands through Windows PowerShell 5 and captures the
  submitting shell's environment and working directory.
- Pueue gives a task `PUEUE_GROUP` and `PUEUE_WORKER_ID` but **not** its own
  task ID, so the runner learns its ID through a token file (see below).
- A killed task reports as `Failed(1)` on Windows, not `Killed`, so
  `tq cancel` writes the "cancelled" result itself.
- Python 3.10.6 with PyYAML is installed globally; `Python310\Scripts` is on
  PATH, so `pip install -e .` puts `tq.exe` on PATH with no PATH change.
- The GPU reports 12 GB total (not 8) and had 134 MB free while planning.

## Components

| Module | Job |
| --- | --- |
| `config.py` | Load and validate `config.yaml` into a frozen `Config`. |
| `jobs.py` | Job spec files, result files, schema validation, atomic writes. |
| `pueue_api.py` | The only module that runs `pueue`/`pueued`. Parses its JSON. |
| `guard.py` | Free RAM (ctypes) and free VRAM (nvidia-smi) probes, wait loop. |
| `pytest_parse.py` | Detect pytest commands, pull failed test names from output. |
| `runner.py` | Runs inside the Pueue slot: guard, run command, tee output, write result. |
| `cli.py` | `tq submit / status / result / log / cancel`. |
| `launcher.py` | Start daemon if needed, ensure lanes, show live status. |

## Flow of one job

1. `tq submit` makes a token, adds a **stashed** Pueue task whose command is
   `python -m testqueue.runner <token>` in group `gpu` or `cpu`, labelled with
   the project. Pueue returns the task ID, which is the job ID.
2. `tq` writes `state/jobs/<id>.json` (the spec) and `state/jobs/tokens/<token>`
   (contains the ID), deletes any stale `results/<id>.json`, then enqueues the
   task and prints the ID. Stash-then-enqueue removes the race where a job
   starts before its spec exists.
3. When the lane has a free slot Pueue starts the runner. The runner resolves
   its token, waits on the resource guard inside the slot, runs the command,
   streams output to stdout (so Pueue keeps the full log) and writes
   `results/<id>.json`.
4. Sessions read `tq result <id>` later.

## File layout

```
config.yaml              all tunables
pyproject.toml           package "testqueue", console script "tq"
src/testqueue/*.py       modules above + exit_codes.py
tests/contract/          contract tests (no daemon needed)
tests/integration/       acceptance checks against the live daemon
scripts/launch_testqueue.cmd, scripts/create_shortcut.ps1
docs/CONTRACTS.md        CLI surface, schemas, exit codes, module interfaces
results/                 one JSON per job (git-ignored)
state/jobs/              job specs (git-ignored)
README.md, CLAUDE.md, CLAUDE_SNIPPET.md
```

## Defaults changed or added relative to the brief

- Extra CLI flags, all optional: `tq submit --shell`, `tq status --json`,
  `--watch`, `--all`, `tq result --json`.
- `tq status` shows a `waiting` state when a job holds its slot but the
  resource guard has not cleared yet.
- `lanes.gpu.parallel` is in the config but validation rejects anything
  other than 1.
- Dev tools (pytest, mypy) live in `.venv`; only the `testqueue` package
  itself is installed into the global Python.

## Status (2026-11-21)

Built, all acceptance checks passed, and in use by live sessions.

- Start at Windows login: decided no. The desktop shortcut starts it.
- Sessions are pointed at the queue by the user-level
  `C:\Users\Admin\.claude\CLAUDE.md` (copy in `docs/GLOBAL_CLAUDE.md`);
  the per-project `CLAUDE_SNIPPET.md` is optional.
- Still open: the default thresholds (2048 MB free RAM, 2048 MB free VRAM)
  and the lane timeouts are guesses; tune them after a few days of use.
- Not yet exercised live: the launcher starting a stopped daemon, and
  whether the daemon outlives the session that first started it.
