# Aider + local Ollama run

This folder holds everything from a second attempt at the lab, made with the
course's own tools: Aider talking to a model that runs locally in Ollama. The
branch `ollama/aider-run` starts from the untouched starter and contains the
model's code exactly as it wrote it. Nothing was fixed by hand.

The run did not pass the quality gate, so it is not merged into `main`.

## Setup

| | |
| --- | --- |
| Harness | aider 0.86.2, edit format `whole`, no auto-commits |
| Model | `qwen2.5-coder:7b` in ollama 0.40.18 |
| Machine | MacBook, Apple M5, 16 GB memory |
| Start point | starter commit `8970f5d` (10 tests failing, 5 passing) |
| Date | 2026-11-29 |

`qwen2.5-coder:14b` was tried first. Its first request timed out after 600
seconds on this machine, so the smaller model was used (see `first-trials/`).

## How each ticket was run

1. Round 1: Aider gets the ticket prompt and the one file it may edit.
2. The file is checked with `mypy`, `ruff` and the ticket's `pytest` command.
3. If a check fails, the checker output is sent back to the model as the next
   prompt. This happens at most twice (rounds 2 and 3).

The prompts were written and the runs were started from a Claude Code session.
The scripts that did this are in `scripts/`.

## Result

| Ticket | File | Rounds | Result | What was still wrong |
| --- | --- | ---: | --- | --- |
| T4 cache | `cache.py` | 3 | failing | calls `OrderedDict.peekitem`, which does not exist, and kept doing so after being told |
| T1 PyPI | `sources/pypi.py` | 3 | failing | the code works and tests pass, one lint error was never fixed |
| T2 OSV | `sources/osv.py` | 2 | passed | |
| T3 deps.dev | `sources/deps_dev.py` | 3 | failing | the code works and tests pass, one lint error was never fixed |
| T5 scanner | `service.py` | 3 | failing | added a required `semaphore` argument to `assess()`, which breaks every caller |

Full gate on this branch:

| Command | Result |
| --- | --- |
| `uv run pytest` | 7 failed, 8 passed |
| `uv run mypy src tests checks` | 8 errors in 2 files |
| `uv run ruff check .` | 13 errors, 10 of them auto-fixable |

For comparison, `main` passes all four gate commands with 111 tests.

## What this showed

- The small local model can write a simple adapter when the prompt names the
  helper functions to use. All three adapters behaved correctly.
- It could not hold the strict gate. Twice it left a lint error in place for
  three rounds, although the error text was in its prompt.
- It invented a method (`peekitem`) and did not drop it when told it does not
  exist.
- The scanner ticket needs single-flight, a concurrency limit and cancellation
  at once. The model changed a public signature to make its own code simpler,
  which a contract test catches immediately.

## Where to look

| Path | Content |
| --- | --- |
| `results.txt` | one line per round, as written by the run script |
| `T*/round-1-prompt.txt` | the ticket prompt |
| `T*/round-N-prompt.txt` | the checker output sent back in round N |
| `T*/round-N-aider-chat.md` | Aider's chat log for that round, with the model's full answer |
| `T*/final-check.txt` | `mypy`, `ruff` and `pytest` output after the last round |
| `first-trials/` | the 14b timeout and two manual tries on the cache before the scripted run |
| `scripts/` | `run_ticket.sh` (one Aider call) and `run_all.sh` (the loop) |

Paths in the logs were shortened: `<repo>` is the repository root and `<logs>`
is the log folder.
