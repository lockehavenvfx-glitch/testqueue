# Machine-wide rules

## Running tests: use the shared test queue (`tq`)

This machine runs several Claude Code sessions at once and they share one GPU
and limited RAM. Tests go through a shared queue so they run back to back
instead of colliding. This applies to every project on this machine.

**Rules**

1. Never run GPU tests directly. Never start anything that loads a model,
   uses CUDA or opens a renderer from your own shell just to test it.
2. Submit tests with `tq`, from the project directory, in the right lane:
   ```
   tq submit --lane gpu --project <project-name> -- <command...>
   tq submit --lane cpu --project <project-name> -- <command...>
   ```
   It prints a job ID and returns at once. Add `--shell` if the command
   needs `&&` or pipes. Use the project's folder name as `<project-name>`
   (letters, digits, `.`, `_`, `-` only).
3. Write the job ID down (in your reply or your notes) as soon as you get it.
4. Do not wait for the job. No sleep loops, no polling in a tight loop.
   Carry on with other work and check back later.
5. Read the outcome with `tq result <id>`. It prints a short summary:
   pass or fail, exit code, failed pytest test names and the last lines of
   output. Exit code 5 means the job has not finished yet; try again later.
   Use `tq log <id>` only when the summary is not enough.
6. `tq status --project <project-name>` shows what is queued, waiting,
   running and finished for this project. `tq cancel <id>` withdraws a job
   you no longer need. Only cancel jobs you submitted.
7. A job that reports `resources_timeout` ("resources never freed") did not
   run: the machine was busy for too long. Resubmit it later; do not run it
   directly instead.
8. If `tq` says the Pueue daemon is not running, tell the user to start the
   "Test Queue" desktop shortcut. Do not start it yourself and do not run
   the tests directly.

**Which lane**

Only tests that really need the GPU go in the `gpu` lane, because it runs
one job at a time for the whole machine: anything that loads a model onto
the GPU, uses CUDA, renders, or drives Unreal or ComfyUI. Everything else
goes in `cpu`: unit tests, lint, type checks, builds. Decide per test from
what it actually does, and split a mixed suite into two submissions. If the
project's own CLAUDE.md says which tests are GPU and which are CPU, follow
that.

Quick checks that take a couple of seconds and use no GPU (a linter, one
fast unit test) may still be run directly.

Details: `D:\repos\testqueue\README.md`.
