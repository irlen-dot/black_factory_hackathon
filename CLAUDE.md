# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this directory is

A planning workspace for the Dark Factory Hackathon (Starfield Labs + BAND, Exposure track). It holds no code: `patch-triage-research.html` (a self-contained research briefing on patch prioritisation, with planner ideas mapped to the challenge), `factory-architecture.html` (the draft factory architecture) and `factory-drafts/` (draft seat mandates and the dispatch, to be copied out before the run). There is nothing to build, lint or test here.

Submission deadline: Mon 21 Dec 2026, 17:00 UTC.

## This file must never reach a factory seat

The hackathon treats any `CLAUDE.md`, `AGENTS.md` or skill a coding-agent seat loads as part of that seat's mandate, and mandates must be generic: they may not say which challenge is being solved or name its endpoints, fields or error codes. A breach disqualifies the entry.

- Claude Code loads `CLAUDE.md` from parent directories too. Keep the seats' workspace (the challenge checkout and the result repository) **outside this directory tree**.
- Do not copy this file, or track-specific notes from it, into the result repository or its `mandates/`.
- The submitted run must start with saved agent memory empty.

## The two things being built

1. **The factory**: three or more coding-agent seats in BAND Desktop, each with a generic mandate file, working in one room. Judged by reading `room.json` (the downloaded room log), git history, `mandates/`, `FACTORY.md`, a PDF deck and a video.
2. **The service**: an HTTP backend the seats write, one complete buildable folder per stage (`stage-1/` to `stage-4/`, each the previous one copied forward and extended). Judged by building its `Dockerfile` and exercising it over HTTP only, with no outbound network, 2 vCPU, 3 GiB and a 1-second per-request limit. It therefore cannot call a model at run time; it is deterministic code plus on-disk state that survives a hard restart.

Code under `stage-N/` must come from the seats' work in the room. Do not write or edit it from this session: hand-written code does not count, and commits outside the band break the evidence trail. Helping here means research, mandate wording, `README.md`/`FACTORY.md`, the deck, and running checks.

## Rules that decide the outcome

Authoritative source: `docs/participant-guide.md` in https://github.com/band-ai/starfield-buildathon-2026 (specs are under `challenges/exposure/spec/`, the judges' simulator under `challenges/exposure/test/world_N.py`). Re-read it rather than trusting this summary.

- **Gates (fail one, entry is unranked):** three or more seats each with a mandate file named after the seat that starts with `Harness:` and `Model:`; two seats exchanging `@handle` messages in both directions; `stage-1/` building and serving from a clean container via its `RUN.md`; generic mandates and code written to the spec, not to the shipped tests.
- **Scoring:** service score 30% (hidden simulated quarters; stage N weighs N/10; scaled by hidden-test pass rate), Factory 25%, Agent Teamwork 25%, App 20% (the stage-2 browser dashboard).
- **The chain:** a stage folder counts only if every earlier folder counts. A folder that also passes the next stage's whole suite counts for nothing.
- **Only 3–9% of each stage's tests ship.** A green local run is not evidence a stage is done; the rest is derivable from the spec text.
- **Submitted run is hands-off:** fresh room, fresh result repo. The dispatch per stage is the only human input; it gives the task and spec but must not choose a design. No approvals, hints or re-dispatches. No seat sees a later stage's spec until the earlier folder is final.
- **History:** push the seats' commits as made. No amend, rebase or squash. Stage folders must not contain a nested `.git`.
- `room.json` is published unredacted; scan it for credentials before committing.

## Harness commands

Run from the challenge checkout (`starfield-buildathon-2026/`), Python 3.12+, Docker daemon running. `<result>` is the absolute path of the result repository.

```sh
python3.12 -m venv .venv && . .venv/bin/activate
python -m pip install -r harness/requirements.txt
python -m playwright install chromium        # Linux may need: install --with-deps chromium

# check one stage (runs suites 1..N plus the next suite as an overshoot probe, which should fail)
python -m harness run --track exposure --repo <result> --stage 2 --out <new-dir>

# final check, as judges run it (no outbound network, 2 vCPU, 3 GiB)
python -m harness run --track exposure --repo <result> --all --mode isolated

# offline submission check: layout, mandates, @handle exchange, credentials. Run on a fresh clone.
python -m harness check <result> --track exposure

# token usage report (reads Claude Code and Codex session logs only)
python -m harness usage <workspace> --out <result>/usage.json
```

`--out` must name a directory that does not exist yet. The line to read is `claimed stage: N`. Run one check at a time, and not while a local model is generating: they compete for CPU and cause false timeouts. `--track toy` is an unscored practice track that ships its whole suite.

## Using the research briefing

`patch-triage-research.html` argues for a ranked heuristic planner with a rolling look-ahead, re-solved daily, storing facts as dated events so later stages become queries instead of rewrites, with the spec's starting policy kept as a fallback. Its ideas are unproven until measured against the shipped simulator on several seeds.

Its suggestion that the dispatch "carry decision rules for the band" conflicts with the rule that a dispatch must not choose a design. Planner ideas may shape generic mandate wording (for example "measure any policy change against the baseline on several seeds before adopting it") but must not be passed to seats as track-specific instructions.
