# Factory drafts

Drafts for the submitted run. Copy them out of this planning folder; do not run seats from here.

- mandates/lead.md, builder.md, maker.md, planner.md, verifier.md: one per seat. Copy into
  <result>/mandates/. The file name must match the seat name as the room shows it. If you
  rename a seat, rename the file and the @handles inside all the files.
- dispatch.txt: the single message to send to the lead. Replace <WORKSPACE> with the absolute
  path that holds starfield-buildathon-2026/ and band-work/.

Before the run
1. Replace the Model: line in every mandate with the exact model id that seat runs. Fix Harness:
   and Effort: if they differ. harness check fails a mandate without Harness: and Model:.
2. Run: python -m harness check <result> --track exposure   (scans mandates for track words).
3. Start with saved memory empty and no global instruction files or skills loaded in the seats.

planner.md is a fifth seat that owns the measured objective. It has not been rehearsed. To run
with four seats instead, do not copy planner.md, and remove the two mentions of @planner from
lead.md ("Start of a run" and "Planning a stage").

Second judgement call: planner.md, "Designing the procedure", gives general advice on valuing
choices over time, under stated probabilities and under limited capacity. It names nothing from
the track, but it shapes the solution more than any other mandate text. Shorten that section if
you want zero risk.

Judgement call to make yourself: builder.md and maker.md contain one design principle
("record what was received and when, and derive current state from that record"). It is
generic, but it is the closest these mandates come to shaping the solution. Delete the line
if you want zero risk of it being read as steering.
