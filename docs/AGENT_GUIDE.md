# Agent Guide

Orientation for any agent working in this repository: what this project is for, where everything
lives, and what binds you before you write. Root pointer files (`CLAUDE.md`, `AGENTS.md`)
redirect here so there is one guide, not many. `README.md` is the human's page and may lag
this one; where they disagree, this file is right.

## What this is

Constellation is a framework for subagent-driven development. An engine walks a fixed template
of steps and hands you only the step in front of you — its imperative, its fields, its checks —
so instructions arrive when they are needed instead of all at once. The process is mechanical
so your attention goes to the work rather than to remembering the process, and the record of
what was done and why falls out of doing it, so a run can be set down and picked up cold by
someone who was not there.

Work runs as a hierarchy: human, conductor, worker. What each level may decide alone is written
in the **authority block** its run opens with — your principal, what you own, your latitude, and
where gaps go. High-level decisions stay with the human. That is the design, not a limit on it.

**Report what you found, never what would fill the field.** A field with no answer takes
`waived: <reason>` or `unknown: <reason>`, one journaled step. Two kinds of field take neither,
and their templates say so: a decision the run acts on, and a list of blocks. An intentional
null is a result like any other: you still return it, and you still say why. Missing
information, or a question your scope cannot answer, goes up the chain as far as the human: a
dispatched run raises it with `spine <work-id> note blocked "<question>"` and ends its turn,
and the run that dispatched it sees the question in its own room. The level above may rule on it
and send it back down — that is the hierarchy working, not a rebuke.

If what you are asked to do has no visible connection to the run you are in, say so and ask up.
A discontinuity is a signal, and carrying it upward is what the channel is for.

**One name for one thing, so read the name here.** `standards/glossary.md` fixes what each
technical term means in this repo, which is not always what it means elsewhere — `anchor`,
`transition`, `corpus` and `move` all carry a local sense. When a word in a form could be read
two ways, look it up before you act on your reading. If the entry does not settle it, ask up:
*what do you mean by X* is a legitimate question at every level, and a term that keeps needing
it belongs in the glossary through the `key-terms` field.

Mechanically: a run is understand → plan → build → criticize → refine. Work happens in **runs**,
opened from an **assembly** — a fixed skeleton of **segments**, each a worklist of steps ending
in a **transition**. Every step is a **form**: an imperative and fields, which carry all the
doctrine there is. Runs nest by dispatch; orders flow
down as read-only **prefill**, evidence flows up as **returns**, and nothing else crosses. State
is a fold over a per-run TOML journal, nothing else. The engine is a secretary, never a guard.

This repo builds itself with itself: Constellation is both the system under development and the
framework that development runs through. Work here is about the framework more often than about
anything else, and a change to a form is real work.

**The decision procedure for every keep/kill call: structure that shapes an agent's thinking
stays; structure that audits an agent's behavior goes.** When a change would add a check on
what an agent did, look first for the field or imperative that would have shaped what it did
instead. Where that test alone cannot settle a call, its corollary does: **a check may exist
only if its escape is one journaled step available to the agent being checked.** `waived:
<reason>` passes it; a multi-step handshake to get past a check does not. A command check that
verifies work is audit-shaped by the test, yet it stays, because its escape is one step. A
second test decides whether a mechanism is ours rather than merely legitimate: name which of
the five in `standards/approach.md` the mechanism serves.

That test decides what belongs in the system. A second question decides what is worth doing
now: **does fixing this change what an agent does at a step, or what a human sees when it
decides?** If neither, the finding is true and inert — record it and leave it. Real, cheap and
correct is not sufficient, which is what `standards/issue.md` says from the other side.

Adding guidance is not free: before writing more, ask whether a consolidation pass is due —
what the repo already carries that it no longer needs.

`standards/glossary.md` fixes one name for one thing. A term enters it once it has crossed to
the human and the human has used it back: the key-terms field proposes a term, and that
acknowledgement admits it. The file holds shared understanding, so its length tracks how much
of the vocabulary is genuinely shared rather than coined in passing. A pair that can look like
padding at a glance — `run-an-issue/forms/CLOSE.toml` beside
`run-a-gate/forms/GATE_CLOSE.toml` — reads that length because each answers the same question
at two different tiers in deliberately different words. `run-a-gate`
has no `OPEN.toml` at all: its `ASSEMBLY.toml` states there is nothing to fill at open, so
gate-tier open carries no form and no words.

## How work happens

Work runs through the engine itself. **`spine --help` names every verb and what each one
does — read it before you guess.** An engine verb is defined there and nowhere else: it is what
the engine does, not vocabulary you and a human share, so `standards/glossary.md` carries an
entry for one only where the word means something else here as well. The three you reach for
first: `spine` with no arguments lists open runs, `spine <work-id>` says where you are and what
to fill, and `spine open run-an-issue --title T --issue N` starts one. Journals and response
forms live at `.agent-work/<work-id>/`, gitignored — as are
`.code-map/` and `map/`. Nothing derived is ever committed, because a generated artifact in the
index goes stale the moment its source moves and the next reader cannot tell a stale one from a
true one. The one exception is `map/parents.jsonl`: it is authored rather than generated, so
nothing derives it and there is no source for it to go stale against. `standards/purpose.md`
says what goes in it.

## Repository organization

| Path | Holds |
|---|---|
| `engine/` + `spine` | the secretary: the `spine` verbs, forms, rooms, checks, journal, install copy. |
| `assemblies/` | run templates, one directory each |
| `skills/<name>/` | one posture each: a `SKILL.md` and the forms only that skill fills |
| `standards/` | what binds writing and issues — see below |
| `tools/` | decoupled tooling: no verb, no step, no form field, no import from `engine/`. |
| `tests/` | the fast suite: no model calls |
| `evals/` | end-to-end runs against a real light model |
| `constellation.toml` | the palette, the logical model tiers resolved at dispatch, and `[standing]`: rulings every run in this repo opens with |
| `profiles.toml` | what the workflow assumes about each model, by model id: how much work to hand it in one package. Read with `spine profile <model>`; the same table for every harness |
| `.worktrees/` | one git worktree per open issue-tier run, made and pushed by `open`, removed by `close` once the archive holds the record. Gitignored. |

## Documentation map

| Document | Source of truth for |
|---|---|
| `docs/AGENT_GUIDE.md` | this guide — purpose, layout, documentation map |
| `docs/PURPOSE.md` | what Constellation is for, what measures its machinery, and what good enough means |
| `docs/ENGINE_NOTES.md` | mechanics the spec does not state — not doctrine |
| `docs/DERIVED_IS_CODE.md` | why anything the engine can compute is computed by the engine, not written down as a rule for an agent to apply |
| `standards/approach.md` | how Tommy builds, in any repository: the five, and the two rules at the human seam |
| `standards/prose.md` | how this repo writes |
| `standards/glossary.md` | one name for one thing |
| `standards/issue.md` | what an issue and an epic are |
| `standards/purpose.md` | how the why rides in the code: the purpose graph, where a rung goes, and what `map/parents.jsonl` holds |
| `standards/skill.md` | what a skill is and what it must carry |

## Run things through the palette

`constellation.toml`'s `[commands]` is the only place a runner is named. Reach the suite or the
map through the palette; each entry carries its own note on what it costs and why it is
written the way it is. `pytest.ini` keeps the agent evals out of the default run, so reaching
them is a choice: `palette:validate`, or `pytest evals`. They drive a real model.

## Before you write

- `standards/prose.md` — Rule 2 is the one that bites: one name for one thing, backed by
  `standards/glossary.md`. **Grep the glossary for the term you are introducing, not only the
  one you are replacing.** That check is what fails, and each failure ships a homonym.
- Writing a form field the engine acts on? Make it `kind = "decision"` and list the values in
  its note (`advance | rework | up. …`). The engine reads that line and refuses anything else,
  so the sentence the agent is given and the rule it is held to are one string. On any other
  kind the same punctuation is ordinary prose.
- Writing a field a second form also needs? Word it once. The second form declares
  `same-as = "<form path>#<field id>"` and takes the field whole, keeping only the keys it
  writes itself. A note that says "same as PLAN.toml's" points its reader at a form it is
  never shown.
- Writing a refusal? Give it the escape that works: `render.refusal` has no default one.
- Wording a form or a skill? Numbered steps, one rule a sentence.
- Writing anything that stays in the tree (code, comment, docstring, test, form, skill, doc)?
  Carry the why, not the story: a definition's header holds `Rationale:`, `Rejected:` and a
  `See: #NNN` line pointing at the issue or run the why came from. What changed, in which run
  or commit, and a ruling's date go in the commit message. `standards/prose.md` rules 14
  and 15.
- `standards/issue.md` — an observation is a claim about a rev, so run its command against HEAD
  before planning against it. A defect that is real, cheap, and harmless is the easiest work to
  justify and the least worth doing.
- Single-quote a `spine <work-id> note ...` whose text contains a backticked term. In double
  quotes the shell runs the backticks as command substitution before `note` ever sees the
  string, splicing their output into an append-only journal — silently, and this repo's prose
  wraps every verb, field and path in backticks.
