# The factory

## Seats

| Seat | Harness | Model | Owns | Never does |
|---|---|---|---|---|
| Lead | Claude Code | claude-fable-5-2 | Requirements list, work split, handoffs, check queue, stage gate, final report | Writes product code, asks the human |
| Builder | Claude Code | claude-opus-5-5 | Scoped work items, built to the specification text | Edits files it was not given |
| Maker | Claude Code | claude-opus-5-5 | Second implementer on separate files, so work is shared | Edits files it was not given |
| Verifier | Claude Code | claude-fable-5-2 | Checks written from the specification before seeing code; accept or reject with evidence | Edits product code |

All four run at effort `high`, in Band Desktop, as Band-run agents with no permission
prompts and with the result repository as their workspace. They ran with the machine
owner's local Claude Code configuration, because a bare context could not sign in. That
configuration has no global instruction file; it does have general-purpose plugins and
skills installed (none about this track), and Band's own room and task tools. The seats'
project memory was empty: the workspace had never been used before.

## Standing it up

1. Create four Band agents named after the mandate files, each with its mandate as owner
   instructions and the result repository as workspace.
2. Create a room with the four seats.
3. Send one dispatch: the task, absolute paths of the specs and of the result repository,
   the folder layout, how to check, and facts about the machine. Nothing after that.

## Design choices and why

- **A lead that writes no code.** One seat holds the requirements list and the gate, so
  "done" is decided by someone who did not build the thing.
- **Two implementers with separate file ownership.** Work is shared and no two seats edit
  one file at once.
- **A verifier that starts from the specification, at the same moment as the builders.**
  Only a small sample of the checks ships. Checks written from the text, before the code
  exists, are our defence against the hidden rest.
- **A stage gate with a fixed list.** A stage is final only when the verifier ran the
  checks itself on the committed revision, its own checks pass, every listed requirement
  is covered, earlier stages still pass, and the folder starts from its own run
  instructions. Only then may the next specification be opened.
- **Reference behaviour first.** Where a task has a measured objective, the seats first
  implement the behaviour the specification describes and keep it as a fallback; a change
  is adopted only after it is measured against that reference on several inputs.
- **Full specification text in every handoff.** A seat never has to reconstruct the task
  from the room history.
- **Generic mandates.** They say how a seat works, never what is being built. Everything
  about the task arrives in the dispatch and in the specs the Lead pastes into handoffs.

## Rationale we kept out of the mandates

The scoring model resembles real patch prioritisation: an "exploited" flag is like a
listing in a known-exploited catalogue, a stated probability is like an exploit-prediction
score, and the fix-by table is like a remediation deadline matrix. That suggests ranking
by expected weight over the remaining period instead of by today's weight. We did not put
this in a mandate or the dispatch, because that would choose the design for the seats.

## How a bad result is caught

- The verifier reviews a named committed revision, never a working copy, and rejects with
  the requirement, the input, the expected and the actual result.
- Code that recognises the input of a check is rejected however green the run.
- The same defect surviving three rounds changes the approach or the owner.
- A measured improvement bought by breaking a rule or a time limit is rejected.

## The submitted run

One room, one dispatch, 49 minutes from the dispatch (15:23 UTC) to the Lead's final
report (16:12 UTC). The dispatch set a time limit of 16:20 UTC.

| Stage | Outcome | Supplied sample | Verifier's own checks | Loss against the starting policy |
|---|---|---|---|---|
| 1 | Final at `52fd88e` | 8/8 | 28 passed | 45-63% lower on five quarters |
| 2 | Final at `977d305` | 12/12, and stage 1 still 8/8 | 50 passed, dashboard checked in a browser | 47-63% lower on five quarters |
| 3 | Not final, removed from `main` | 6/6 | 57 passed, 1 requirement unproven | lower on three profiles |

These numbers are the seats' own, as reported in the room. We did not re-run them.

Commits on `main`: Maker 9, Builder 6, Lead 3. The Verifier commits nothing by design; its
checks and logs stayed outside the product folders.

### What review changed

- Stage 1: exporting a large document took 0.42 s against a 1 s limit. Rebuilt to 0.039 s (`b7615e3`).
- Stage 1: a retry with a percent-encoded path was treated as a reused key. Fixed (`52fd88e`).
- Stage 3: the Verifier showed the daily plan request could exceed 1 s at the largest size.
  One fix round cut it from 6.9 s to 0.86 s with identical plans. That was still not proven
  safe, and there was no time for another round, so the Lead dropped the stage instead of
  closing it unproven. The work is on branch `stage-3-unfinished`.

## What failed or went wrong

- **No Docker on the run machine.** Nothing was built in a container and the event harness
  never ran. Whether `stage-1/` builds and serves from a clean container is untested. The
  dispatch told the seats this, and they verified by running the services directly.
- **A wrong path in the dispatch.** The dispatch said `C:/Users/1/run`; the real workspace
  was `C:/Users/1/df-run`. The Lead found the real folder on its own and reported the
  mismatch. We sent no correction.
- **Two false starts before this room.** The first seats were created with a bare Claude
  Code context and could not sign in; they answered the dispatch with an error and did no
  work. Those rooms were discarded. The submitted room is the first one in which a seat ran.
- **Timings are from a 16-core laptop**, not from the 2 vCPU / 3 GiB limit the service is
  judged under.
- **No rehearsal.** This factory was run once. We have no second run to compare against.

## Cost

From `usage.json` (four Claude Code sessions, one per seat):

| Model | Seats | Output tokens | Cache-read tokens | Cache-write tokens |
|---|---|---|---|---|
| claude-fable-5-2 | Lead, Verifier | 216,254 | 36,819,420 | 601,268 |
| claude-opus-5-5 | Builder, Maker | 185,411 | 32,985,775 | 544,574 |

Wall-clock time: 49 minutes for two final stages and an unfinished third. We did not
convert tokens to money.

