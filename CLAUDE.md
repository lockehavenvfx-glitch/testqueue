# testqueue

Shared test queue for multiple Claude Code sessions. Pueue is the engine,
`tq` is a thin Python wrapper. Read `PLAN.md` for the design and
`docs/CONTRACTS.md` for the interfaces. The contracts and the tests in
`tests/contract/` are the source of truth: change code to match them, and
do not edit a contract test to make it pass without the owner's agreement.

## Commands

```
.venv\Scripts\python -m pytest tests/contract -q        # contract tests, no daemon needed
.venv\Scripts\python -m pytest tests/integration -q     # needs the live daemon; trivial jobs only
.venv\Scripts\python -m mypy                            # strict, configured in pyproject.toml
```

## Machine constraints

- This machine is shared with other live sessions. Test only with trivial
  commands (echo, short sleeps, tiny scripts). Nothing that uses the GPU or
  significant RAM.
- Never kill, pause or touch a process, Pueue task or Pueue group you did
  not create. Never run `pueue reset`, `pueue clean`, `pueue kill --all` or
  `pueue shutdown`.
- Do not edit files outside this repo.

## Conventions

### Style
- Python 3.10. Plain pipeline-style code: module-level functions, file I/O,
  `subprocess`. No class hierarchies, no frameworks, no async, no threads
  unless a contract needs one.
- Data shapes are frozen dataclasses (`Config`) or `TypedDict`s (`JobSpec`,
  `JobResult`, `TaskInfo`). No behaviour on them.
- Dependencies: standard library plus PyYAML. Nothing else at runtime.
- Keep imports cheap. `tq submit` must return in about a second, so do not
  import heavy modules at the top of `cli.py`.
- Full type hints, `from __future__ import annotations`, mypy strict clean.
- Line length 100. Double quotes. f-strings.

### Naming
- Modules and functions `snake_case`; constants `UPPER_SNAKE`; private
  helpers prefixed `_`.
- Units go in the name: `_mb`, `_seconds`. Timestamps end in `_at` and are
  ISO 8601 strings with a UTC offset.
- "lane" in our code and user text, "group" only when talking to Pueue.
  "job" for ours, "task" only for Pueue's object.

### Config access
- Every tunable lives in `config.yaml`. No tunable literals in code.
- Only `config.load_config()` reads the file. Call it once in an entry
  point (`cli.main`, `runner.main`, `launcher.main`) and pass the `Config`
  down as an argument. No module-level config globals.

### Pueue access
- Only `pueue_api.py` runs `pueue` or `pueued`. Other modules call its
  functions, which makes the CLI testable with monkeypatching.
- Build against the installed version's `--help`, not memory.

### Error handling
- Each module raises its own exception type (`ConfigError`, `JobFileError`,
  `PueueError`, `DaemonUnreachable`). Messages say what failed and what to
  do next.
- Entry points catch those, print one line `tq: <message>` to stderr and
  return the exit code from `exit_codes.py`. No tracebacks for expected
  errors. Never call `sys.exit` below an entry point.
- The runner always tries to write a result file, even when it fails.
- No bare `except:` and no silently swallowed exceptions.

### Logging and output
- No `logging` module. Results go to stdout, diagnostics to stderr.
- `tq submit` prints the job ID and nothing else on stdout.
- Files are written atomically: write `<name>.tmp`, then `os.replace`.
- All text files are UTF-8; decode subprocess output with
  `errors="replace"`.

### Tests
- pytest, plain functions, `tmp_path` and `monkeypatch`. No test classes,
  no mocking libraries.
- Contract tests never need the daemon, the GPU or the network. They fake
  Pueue by monkeypatching `testqueue.pueue_api` functions and fake the
  resource probes by passing callables.
- Commands run by tests are `sys.executable -c "..."` one-liners.
- Integration tests are marked `@pytest.mark.integration`, use the live
  daemon, and point `TQ_CONFIG` at a temporary config so they never depend
  on real free RAM or VRAM.
