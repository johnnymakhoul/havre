---
name: adr-writing
description: How to write and review Architecture Decision Records (ADRs) in MADR or Nygard format - one decision per record, real options with pros and cons, honest consequences and a way to check compliance. Use whenever drafting, listing, critiquing or consolidating ADRs or ADR cards.
---

# Writing Architecture Decision Records

## When to use
Any task that produces or reviews ADRs: ADR cards, a full ADR/MADR document,
or feedback on existing decisions.

## Method
1. **One decision per record.** If a title needs "and", split it.
   Name it as the choice made, e.g. "Use PostgreSQL for order data",
   not "Database".
2. **Context states forces, not a story.** List the constraints, quality
   attributes and facts that push the decision (load, team skills, cost,
   compliance, deadlines). Use only what the user or context gave you;
   mark assumptions as assumptions.
3. **At least two real options.** Include the option a reasonable team
   would pick instead. "Do nothing / keep current" counts when it is
   viable. Give each option concrete pros (`+`) and cons (`-`) tied to
   the forces above, not generic marketing claims.
4. **Outcome cites the drivers.** The rationale says which forces decided
   it and why the runner-up lost.
5. **Consequences include the bad ones.** Always list negative trade-offs,
   cost impact and any technical debt taken on. A record with only
   positive consequences is incomplete.
6. **Make it checkable.** Give a fit criterion: a fitness function, CI
   check, load test, review gate or metric that shows the decision is
   being followed or still holds.
7. **Status is explicit.** Proposed, Accepted, Superseded by ADR-NNN, or
   Needs PoC / Spike when evidence is missing. Do not mark something
   Accepted that still needs a spike.

## Self-review before answering
- Every ADR has one decision, two or more options, and negative consequences.
- No option, product or number appears that is not in the input or
  clearly marked as an assumption.
- Dependencies between ADRs are stated (ADR-002 depends on ADR-001).
- Keep the output format the request asks for (cards JSON, Markdown, ...);
  this skill shapes the content, not the format.
