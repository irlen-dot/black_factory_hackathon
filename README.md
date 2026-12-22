# electric-tric-tric — Dark Factory Hackathon, Exposure track

Team: Irlen (@cheburek1919), Diana (@diana).

This repository is the result of one hands-off run of our factory: a band of four
coding-agent seats in Band Desktop that received a single dispatch and built the service
without further human input.

## How to read this repository

| Path | What it is |
|---|---|
| `FACTORY.md` | The factory: seats, design choices, what failed, costs, how a bad result is caught |
| `mandates/` | One generic mandate per seat: `lead.md`, `builder.md`, `maker.md`, `verifier.md` |
| `room.json` | The whole room, downloaded from Band, unedited |
| `usage.json` | Tokens per model for the run |
| `stage-N/` | One complete service per finished stage, each with its own `Dockerfile` and `RUN.md` |
| `presentation.pdf` | The deck: factory design, cost, a bad result it caught, the stage reached. Added on 22 Dec 2026, after the run |

## What the run produced

| Stage | Folder | Final commit | State |
|---|---|---|---|
| 1 | `stage-1/` | `52fd88e` | Final: accepted by the Verifier, then closed by the Lead |
| 2 | `stage-2/` | `977d305` | Final: accepted by the Verifier, then closed by the Lead |
| 3 | not submitted | branch `stage-3-unfinished` at `0498bbf` | Built, but one request was not shown to stay inside the time limit, so the Lead removed it from `main` |
| 4 | not started | | |

The run lasted 49 minutes (15:23 to 16:12 UTC, 21 Dec 2026). The Lead's final report is the
last long message in `room.json`.

**Not verified:** the machine the band ran on has no Docker, so no `Dockerfile` was built
and the event harness was never run. The seats started each service directly with Python
and checked it with the supplied samples and with the Verifier's own checks.

## Running a stage

Follow `stage-N/RUN.md`. Each folder builds from its own `Dockerfile` and needs no
outbound network at run time.

## What was human and what was not

Human: the four mandates, the one dispatch message at the top of `room.json`, this file,
`FACTORY.md` and `presentation.pdf`. Everything under `stage-N/` and every commit that touches it was made by
the seats.

## Planning material the seats never saw

Before the run we kept a private planning workspace: research notes on the problem, an
architecture draft, drafts of the mandates and the dispatch, and a `CLAUDE.md` describing
that workspace for our own assistant sessions. None of it is part of this submission, and
none of it reached a seat:

- The seats worked in `C:/Users/1/df-run`. The planning workspace is a different directory
  tree, so its `CLAUDE.md` could not be loaded by a seat. No `CLAUDE.md` or `AGENTS.md`
  exists in the seats' workspace or in any folder above it.
- The planning material is kept on separate branches with no shared history with this one.
  Nothing from it was pasted into the room: the dispatch at the top of `room.json` is the
  only human message until the Lead's final report (16:12 UTC). One more human message
  follows at 16:28 UTC, asking the Lead where the project is; no seat committed anything
  after it.
- `mandates/` holds the four mandates exactly as the seats ran with them. After the run we
  revised our drafts for a future run; those revisions are not in this folder.
