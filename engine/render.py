"""Render `status`: where you are, what to do, what you can say.

This is the entire agent-facing surface of the engine. Everything an agent
must know arrives here, at the moment it applies, and nothing about the
engine is resident between steps -- so this file is doctrine delivery, not
formatting. Two rules hold it honest: never make the reader guess a verb
(every legal move is spelled out as a typeable command), and never surface
engine mechanics that are not the reader's business. Every block wraps to
WIDTH; `_para` and `_pairs` are how.
"""

import pathlib
import re
import textwrap

from engine import run as runmod

WIDTH = 74


def engine_root():
    """The directory `spine` and `engine/` resolve from -- `ROOT` in
    `install.py`'s sense, computed from `__file__` the same way every other
    root lookup in this tree is. A form's `standards/...` citation is
    repo-relative and install copies `standards/` verbatim, so this is where
    that citation resolves; named in every brief so a dispatched child
    working in some other repository has the path, not just the relative
    name."""
    return str(pathlib.Path(__file__).resolve().parent.parent)


def spine_cmd():
    """This engine's own runnable path. A dispatched child has no shell of
    its own and nothing on PATH, so the bare word `spine` is not a command
    it can run; its own copy (install is a copy, never a rewrite) sits right
    beside this file."""
    return str(pathlib.Path(engine_root()) / "spine")


def located(text):
    """Every rendered command is written as ordinary `spine ...` text and
    resolved here, once -- so the source stays readable and a second copy of
    the resolution never has the chance to drift."""
    path = spine_cmd()
    return re.sub(r"\bspine\b", lambda _m: path, text or "")


def imperative(text):
    """The step's own instruction, wrapped. Named rather than inlined so the
    one shape every room shares -- say what to do, then give the one move
    that does it -- is a thing the code has a word for."""
    return _para(text)


# [no-break-on-hyphens]
# Rationale: every name this engine renders in prose is hyphenated -- an
#   assembly (`find-prior-art`), a move (`evidence-loop`), a slug. The
#   default wrap splits inside them, and a reader who has to reassemble
#   `draw-\na-picture` before typing it is being made to guess, which is the
#   one thing this file exists not to do.
def _para(text, indent="  "):
    out = []
    for block in (text or "").strip().split("\n\n"):
        out.append(textwrap.fill(" ".join(block.split()), WIDTH, break_on_hyphens=False,
                                 initial_indent=indent, subsequent_indent=indent))
    return "\n\n".join(out)


def amends(entries):
    """One line per amend, anchors called out. This is the whole enforcement
    of the freeze: the tier above reads it and accepts or contests. A flag
    nobody renders is not a safeguard, it is inert data."""
    out = []
    for a in entries or []:
        mark = "ANCHOR " if a.get("anchor") else ""
        out.append(f"{mark}{a.get('action','')} {a.get('step','')} "
                   f"in {a.get('segment','')} — {a.get('reason','')}".strip())
    return out


def checks(entries):
    """One line per check the gate ran. The command is itself the re-run a
    conductor's root-verify performs, so it prints bare enough to paste."""
    return [f"exit {c.get('exit')} {c.get('command','')}" for c in entries or []]


# [proof-readings]
# Rationale: the trial at the cut (`_trial_proofs`, engine/cli.py) journals
#   an exit status, and three readings of it matter to the conductor about
#   to route the cut, none of them the number itself. A real check fails on
#   an empty diff -- the work is not done -- so a nonzero exit that came from
#   the command is the healthy reading. Exit 0 is the reading PLAN.toml's
#   own note already names: a proof that passes on an empty diff proves
#   nothing. And a proof that never became a command -- the shell could not
#   find it (127, 126), could not parse it (a syntax error, issue116's
#   apostrophe), or the palette had no such entry -- is the unrun-proof defect, read
#   where it can still be sent back. A proof past its bound is the fourth,
#   said as what happened rather than guessed at. The first two are
#   readings of a tree with no work in it, and a proof field is trialled
#   wherever a form carries one -- at a rework cut, at a gate's
#   adjudication -- so each trial carries the tree it ran against, measured
#   (`[trial-measures-its-tree]`, engine/cli.py), and a tree carrying work
#   reads as its exit and that count.
# Rejected: a fifth reading for "failed for the right reason". Whether exit
#   1 was the test the planner meant or a typo in a path is the conductor's
#   to read off the output, not a classification a shell exit can carry.
# See: #122, #181
# What bash says when it cannot parse a proof: `syntax error` for a stray
# token, `unexpected EOF` for an unterminated quote.
_UNPARSED = ("syntax error", "unexpected eof")


# What a failing check prints when the thing it names is not there at all.
# A proof that fails this way fails identically for a mistyped path.
_MISSING = ("not found", "no such file", "no tests ran", "cannot find", "does not exist")


def proof_readings(entries):
    """One block per proof the cut was trialled with: which proof it is, the
    command, then what its one run against the tree as it stands says about
    it. A later gate's proof is run before that gate's work like the first
    one's, so one that passes here cannot tell its gate landed."""
    out = []
    seen = {}
    for c in entries or []:
        code, output = c.get("exit"), str(c.get("output") or "")
        printed = [l.strip() for l in output.splitlines() if l.strip()]
        first, last = (printed[0], printed[-1]) if printed else ("", "")
        changed = c.get("changed")
        against = ("" if changed is None else
                   f" against {changed} path{'s' if changed != 1 else ''} changed since the cut")
        if code == 0 and changed == 0:
            reading = "passes with no work in the tree (exit 0) -- proves nothing"
        elif code == 0:
            reading = (f"passes (exit 0){against} -- before this gate's own work, so it "
                       "cannot tell the gate landed")
        elif code == -1:
            reading = f"did not finish -- {output.strip() or 'no result'}; not awaited at the cut"
        elif code in (126, 127) or any(w in output.lower() for w in _UNPARSED):
            reading = f"did not resolve (exit {code})" + (f" -- {first}" if first else "")
        elif any(w in output.lower() for w in _MISSING):
            reading = (f"resolved, exit {code} -- it fails because something it names "
                       f"is not there yet ({last}). Right only if this gate creates "
                       "it: a mistyped path fails the same way")
        elif changed == 0:
            reading = f"resolved, exit {code} -- a real check, failing before the work"
        else:
            reading = f"resolved, exit {code}{against}"
        command = c.get("command", "")
        label = _proof_label(c.get("field", ""))
        if command in seen and label and seen[command] != label:
            reading += (f"\nsame command as {seen[command]}: once that gate lands this "
                        "one passes, and its gate is closed as stale before it runs")
        seen.setdefault(command, label)
        out.append((f"{label}\n" if label else "") + f"`{command}`\n{reading}")
    return out


def _proof_label(field):
    """`gates.1.proof` -> `gate 2 proof`: which gate of the cut a trialled
    proof belongs to, counted the way a reader counts. `""` for a field that
    is not one of a block list's rows."""
    parts = str(field).split(".")
    if len(parts) == 3 and parts[1].isdigit():
        return f"gate {int(parts[1]) + 1} {parts[2]}"
    return ""


def cycles(entries):
    """One line per segment re-minted beyond its first pass -- the
    implement/review churn a conductor reads as a count, not a detail."""
    return [f"{c.get('segment','')} x{c.get('count')}" for c in entries or []]


def blocks(entries):
    """One item per returned block -- a child's own `[[field]]` rows,
    GATE_CLOSE.toml's `claims` the first. Each block opens with `- ` and
    gives one `key: value` a line, wrapped under its key, so a list of
    tables reads as a list and never as a Python repr or one run-on line."""
    out = []
    for e in entries or []:
        if not isinstance(e, dict):
            out.append(f"- {e}")
            continue
        lines = []
        for k, v in e.items():
            lead = "- " if not lines else "  "
            lines.append(textwrap.fill(
                f"{k}: {' '.join(str(v).split())}", WIDTH - 10,
                break_on_hyphens=False, initial_indent=lead,
                subsequent_indent="    "))
        out.append("\n".join(lines))
    return out


def prior_drops(entries):
    """One line per prior drop -- `engine.drops.rejected_calls`'s own rows,
    already narrowed to this gate's diff: the run it was called in, the
    finding trimmed to its own first line, and the reason it was called
    `rejected`."""
    out = []
    for d in entries or []:
        finding = (d.get("finding", "") or "").strip().splitlines()[:1]
        out.append(f"{d.get('run', '')} -- {finding[0] if finding else ''} -- "
                   f"{d.get('reason', '')}")
    return out


class Verbatim(str):
    """A one-line value `_pairs` prints under its label exactly as given,
    never wrapped: a command the reader copies."""


# [pairs-keep-structure]
# Rationale: a value written on several lines was written that way on purpose
#   -- a call-tree outline, a list of obligations, a scope broken per file.
#   Folding it into one wrapped paragraph erased the indentation that says
#   which line belongs under which, and a reader then rebuilt the outline by
#   guessing. A multi-line value prints under its label as it was written.
#   A blank value prints nothing: a label with no value tells a reader only
#   that there is something it was not told.
def _pairs(rows, indent="    "):
    """Aligned label/value lines. A one-line value wraps beside its label; a
    multi-line value prints under its label with its own line breaks and
    relative indentation; a blank value is left out."""
    rows = [(k, "" if v is None else v if isinstance(v, Verbatim) else str(v))
            for k, v in rows or []]
    rows = [(k, v) for k, v in rows if v.strip()]
    if not rows:
        return ""
    pad = max(len(k) for k, _ in rows) + 2
    out = []
    for k, v in rows:
        lines = textwrap.dedent(v.strip("\n")).rstrip().split("\n")
        if len(lines) > 1 or isinstance(v, Verbatim):
            out.append(f"{indent}{k}")
            out.extend(f"{indent}  {line.rstrip()}" if line.strip() else ""
                       for line in lines)
            continue
        body = textwrap.fill(" ".join(v.split()), WIDTH - len(indent) - pad,
                             break_on_hyphens=False) or ""
        first, *rest = body.split("\n") or [""]
        out.append(f"{indent}{k.ljust(pad)}{first}")
        out.extend(" " * (len(indent) + pad) + line for line in rest)
    return "\n".join(out)


def preamble(st, blocked=(), position=None):
    """Where you are, and anything blocking -- the opening of every status
    view, whatever kind of step you are standing on. One copy, because a
    second one drifts."""
    wid = st["id"]
    head = f"{wid} · {st.get('assembly','')}"
    if position:
        i, n, seg = position
        head += f" · {seg} ({i} of {n})" if st.get("open") else " · closed"
    out = [head]
    if st.get("title"):
        out.append(f"  {wid}: {st['title']}")
    if st.get("from"):
        out.append(f"  worktree cut from {st['from']}")
    out.append("")
    for b in blocked:
        out.append(f"  BLOCKED — {b.get('text','')}".rstrip())
        out.append(located(f"  resume with: spine {wid} note resumed {b.get('id','')}"))
        out.append("")
    # An answered block: the question this run raised and what came back.
    # The answer is orders, so it prints where the run starts reading.
    asked = {n.get("id"): n for n in st.get("notes") or []
             if n.get("kind_detail") == "blocked"}
    for n in st.get("notes") or []:
        if (n.get("kind_detail") == "resumed" and n.get("about") in asked
                and str(n.get("text", "")).strip()):
            out.append(f"  YOU ASKED — {asked[n['about']].get('text', '')}".rstrip())
            out.append(_para(f"ANSWER — {n['text']}"))
            out.append("")
    return out


# [note-kinds]
# Rationale: the kinds live here, in the module that has to say them, and
#   `engine/cli.py`'s `cmd_note` imports them rather than holding a second
#   copy -- the defect being fixed is precisely a room and a refusal
#   disagreeing about whether kinds exist, so one definition is the fix and
#   two would be the bug again with extra steps. `cli` already imports
#   `render`; the reverse would be a cycle, which is what settles the
#   direction.
# Rejected: leaving the vocabulary in `cli` beside the verb and spelling it
#   a second time here. That is the drift `_dispatch_lines` was extracted to
#   stop, in a file whose whole job is not making a reader guess a word.
NOTE_KINDS = ("blocked", "resumed", "observation", "decision")


# [legal-moves-names-the-kinds]
# Rationale: `note` takes its kind as a required first argument, and the line
#   offering the verb rendering `spine <wid> note ...` would leave the one
#   room that offers the move naming none of the five words that make it
#   legal, and the refusal naming them would arrive only after the whole note
#   had been typed and parsed, echoing a paragraph back inside an error. Every
#   other command this file renders is typeable as printed; this one must be too.
# Rejected: a `<kind>` placeholder. A placeholder in argument position is the
#   guess `_off_the_board` already refuses to make a reader perform.
# Rejected: defaulting the kind when it is omitted. Only `blocked` and
#   `resumed` do anything; a default would silently turn a `blocked` a
#   reader meant into a note nothing reads, and a block that does not block
#   is the one failure shape nothing downstream can catch.
def legal_moves(wid, kinds=NOTE_KINDS):
    return located(f"  also legal:        spine {wid} note <{'|'.join(kinds)}> ...\n"
                   f"                     spine {wid} amend ...")


# Every form step ends with an imperative and one way to reply. A brief step
# had a table and silence, and a light model filled that silence with the most
# available reading -- "a reviewer has been assigned, so I will wait" -- and
# then waited for something that was never coming. These are the sentences the
# engine knew and did not say. They live here rather than in an assembly
# because a dispatch is a dispatch in every assembly; the text is a property of
# the kind of step, not of the run it appears in.

DISPATCH = """
Nothing starts this child until spine <work-id> wait runs it, through the
repository's own dispatch entry. Carry the child through to its own close
once it starts -- in a subagent if you have one, in this session if you do
not. Its return lands here when it closes: run spine <work-id> wait until
the room says something else."""

# Every verb here is one the reader performs. The first draft of PANEL ended
# "dispatch each panelist and wait for its verdict", and a light model did the
# waiting literally -- it started a background monitor to poll for a verdict
# nobody was coming to give, and stopped. A passive tail on an imperative
# reads as permission to stop acting, so these end on the reader's own move.

PANEL = """
Nothing starts a panelist until spine <work-id> wait runs it, through the
repository's own dispatch entry. Carry each one through to its own close
once it starts, in a subagent if you have one, in this session if you do
not. Every panelist reads from fresh context and its brief is the whole
handoff; the verdict on this work is the panel's to give, which is the
whole reason for a second voice. Run spine <work-id> wait until the room
says something else -- more than one call is ordinary, since it returns at
its bound whether or not the verdicts have landed."""


# [outstanding-line]
# Rationale: shared by a dispatch room, a panel room and the in-flight room --
#   one function, not three copies of the same "how many, and does typing
#   `wait` do anything" sentence. Takes the count and the verdict on naming
#   `wait` as precomputed values, the way `brief` and `preamble` already do,
#   rather than reaching into `journal`/`checks` itself: this module renders
#   what it is handed, it does not go read a run. `two_voices` is the same
#   kind of precomputed verdict, read off `step` the way `run.py`'s own
#   `two_voices` local is: whether `step_id` names a panel step that is
#   also its conductor's own route form. The caller already holds `step`,
#   so it passes `bool(step.get("panel") and step.get("form"))` in --
#   the same predicate `_amend_waive` itself gates on -- rather than this
#   function re-deriving it from a bare `step_id` string.
# Rejected: always naming `wait` whenever `count` is nonzero and staying
#   silent otherwise. A room whose only unresolved children are gone and
#   spent reads count 0 with nothing to gain from typing `wait` -- but a
#   room whose count is 0 because every unresolved child is simply
#   never-dispatched, or dead-and-not-yet-spent, still has real work for
#   `wait` to start or restart, so the caller passes that distinction in
#   explicitly as `name_wait` rather than this function re-deriving it from
#   `count` alone.
def outstanding_line(wid, count, name_wait, step_id=None, two_voices=False):
    """How many children (or one proof) `wait` still has to poll for, and --
    only when typing it would actually start, restart, or unblock something
    -- that `wait` is the move. Named without saying which of those it will
    do: one verb starts a child that has not started, restarts a dead one,
    and holds for a live child or an in-flight proof, and which of the three
    a given room gets is the engine's business rather than the reader's.
    Saying `starts it` on a proof already running was a claim the verb does
    not make good on. Never claims `wait` is the move when it would
    do nothing: the in-flight room's dead half never does -- a process
    that is already gone has nothing left for `wait` to poll -- and a
    dispatch or panel room does not when every unresolved child in it is
    already gone and spent -- a configured room's gone-but-not-spent child
    carries no respawn command of its own (that is `wait`'s to run, not a
    row's own brief). `step_id` is given only by a dispatch or
    panel room, never by the in-flight room (whose own step has no board
    row to drop); when it
    is given and nothing is live or startable, the bare count is replaced
    by the ruling escape instead -- once a child is spent there is still
    one thing left for a reader to do about it. The same rule decides
    which escape that is: a dispatch step, or a panel step with no form of
    its own to lose, still names dropping the step, since `amend close`
    costs it nothing more. A `two_voices` panel step is also its
    conductor's own route form, so `amend close` would drop that form
    along with the panel it is escaping -- the line names `amend waive`
    there instead, which leaves the form standing."""
    if step_id is not None and not name_wait:
        if two_voices:
            return located(f"  waive it: spine {wid} amend waive {step_id} --reason ...")
        return located(f"  drop it: spine {wid} amend close {step_id} --reason ...")
    line = f"  {count} outstanding"
    if name_wait:
        line += located(f" -- spine {wid} wait is the move")
    return line


# [excursion-kinds]
# Rationale: the board's `excursion` column offers three kinds under short
#   words -- prior-art, prototype, picture -- and the command that opens one
#   needs the assembly's whole name. The pairing is spelled out here so the
#   rendered command is typeable exactly as it stands: the column's short
#   word is not an assembly name, so an agent holding only that word has
#   nothing to type, and five light-model drives missed at exactly that gap.
# Rejected: reading the assemblies directory for every run whose conductor
#   is `excursion`. That also finds design-a-rival, which is briefed against
#   a commitment rather than offered by a board row's column, so the derived
#   list would be four where the column offers three.
EXCURSION_KINDS = (
    ("find-prior-art", "ask the world -- the literature, the ecosystem, and "
                       "this codebase's own history, a citation per claim"),
    ("build-a-prototype", "spike it -- throwaway code that answers the "
                          "question and is disposed of after"),
    ("draw-a-picture", "show it -- the table, plot or dump that leaves the "
                       "anomaly nowhere to hide"),
)

EXCURSION = """
An excursion answers one row from off the board: a child run you open
yourself and carry to its own close, briefed by the row it came from, whose
return lands back under that row and completes no step. Reach for one when
the answer is not in this tree -- it is the only move on this board that can
leave it."""


# [posture-line]
# Rationale: a role name alone is a label; the agent has to be told where the
#   role is written and to go read it. The imperative is part of the line
#   because a bare labelled path leaves the reader to decide whether it is
#   worth opening, and a light model decides no.
# Rejected: two wordings, one per place a role is announced -- one string here
#   is what keeps the dispatch brief and the room saying the same thing.
# See: engine/run.py resolve_skill, which decides where and whether.
def posture(role):
    """Where this role is written, and the one thing to do with it.

    Empty for a role with no SKILL.md -- the caller renders no line at all,
    because naming a file that is not there is the defect this exists to fix,
    inverted.
    """
    path = runmod.resolve_skill(role)
    return f"{path} -- read it before you start" if path else ""


# [dispatch-lines]
# Rationale: `render.brief` and `render.status`'s own standalone-brief branch
#   say the identical four things about a child -- who it is, what posture
#   it reads, what tier and runner it runs under, which tree it inherits --
#   and a wording change to any of those lines would have to land twice,
#   by hand, in step. One function, two callers, so it lands once or not at
#   all. `written_at` is taken as a parameter rather than computed here
#   (`posture(role)`) because `render.status` already prints its own,
#   differently-worded posture line for every room and must not print a
#   second one beside it -- its own call leaves this at the default and lets
#   that pre-existing line stand alone.
def _dispatch_lines(role, tier, runner, worktree="", branch="", written_at=""):
    """The role/posture/tier/runner/tree/root lines `render.brief` builds
    for every child, unchanged -- extracted so `render.status`'s standalone
    brief can print the identical text rather than a second, hand-typed
    copy of it.

    `root` is printed unconditionally, beside `tree`: it is where every
    form's repo-relative `standards/...` citation resolves from, and unlike
    `tree` it is never empty -- in Constellation itself root and tree are
    the same directory, so the line is redundant there and harmless; in a
    host repository they differ, and the line is the fix."""
    lines = [f"    role         {role or '(unset)'}"]
    if written_at:
        lines.append(f"    posture      {written_at}")
    lines += [
        f"    tier         {tier or '(unset)'}",
        f"    runner       {runner or '(unresolved -- check constellation.toml [models])'}",
    ]
    if worktree:
        lines.append(f"    tree         {worktree}" + (f" -- branch {branch}" if branch else ""))
    lines.append(f"    root         {engine_root()}")
    return lines


def brief(child_id, role, tier, runner, finish_form="", worktree="", branch=""):
    """One dispatch's whole brief, shared by a gate dispatch and a panelist
    so the two never render this as two drifting copies: who the child will
    be, what it runs under, what finishing means for the assembly it is
    about to run, and -- a child inherits its parent's tree rather than
    making one of its own -- which tree that is and the branch it is on,
    plus the engine root a form's `standards/...` citation resolves from. This is the text a
    conductor hands its harness -- nothing else should be needed to start.
    It names no `open` command: the engine mints the child's run itself
    before starting the process.
    """
    skill = runmod.resolve_skill(role)
    lines = [f"  brief -- {child_id}"]
    lines += _dispatch_lines(role, tier, runner, worktree, branch,
                             written_at=f"{skill} -- printed in full below" if skill else "")
    # A spawned child's first move: all 76 of story_time's reviewers spent
    # theirs hunting for this command, on the way to 14 mechanical tool calls
    # in 33. What a child needs first rides the brief.
    lines.append(f"    orders       {located(f'spine {child_id}')} -- run this first: "
                 "it prints your orders and the form you fill")
    close_cmd = located(f"spine {child_id} close")
    # [the-brief-names-no-template-path]
    # Rationale: a form's path under the engine root is the template, and the
    #   brief prints that root two lines up. Told to "fill
    #   skills/reviewer/forms/REVIEW.toml", a light reviewer joined the two and
    #   wrote its verdict over the engine's own form; every reviewer after it
    #   was handed a form with no notes and answered FAIL, ACCEPT and
    #   REJECT_FIX where the engine reads pass or revise (bench run
    #   mal-engine-light-20261130T220620-930). The response form's path is
    #   the room's to print, so the brief gives the form's name and says where
    #   the path comes from.
    if finish_form:
        name = finish_form.rsplit("/", 1)[-1]
        lines.append(f"    finishing:   fill your response form ({name}; your orders print "
                     f"its path), then: {close_cmd}")
    else:
        lines.append(f"    finishing:   {close_cmd}")
    # The posture rides in the brief itself. As a path to go and read, some
    # children read it late or never (observed in story_time: gate-conductors
    # at their 62nd call, or not at all), and every one spent a call on it.
    if skill:
        try:
            text = pathlib.Path(skill).read_text(encoding="utf-8").strip()
        except OSError:
            text = ""
        if text:
            lines += ["", "  your posture", ""]
            lines += [f"  {line}".rstrip() for line in text.splitlines()]
    return "\n".join(lines)


def destination(onward_to):
    """Where this run's returns land, phrased once for the two places that
    say it -- before closing, as what closing will do, and after, as where
    the return went. `close` is the only move in this engine whose effect
    lands in a run other than the one you are standing in, which makes it
    the only move whose result has to be said out loud."""
    parent, step = onward_to
    return f"{parent}, at its step {step}"


# [off-the-board]
# Rationale: an excursion was a word on the board and not a move an agent
#   could make. A dispatch step printed `open it:` with the whole command;
#   a board row printed nothing, so the one command that opens an excursion
#   -- `spine open <assembly> --parent <wid> --row <row-id>` -- appeared
#   nowhere a working agent could read it, and five light-model drives
#   invented three different substitutes for it and fabricated the answers.
#   Rendered per askable row, because the row id is an argument of the
#   command and a reader holding a form with a blank `excursion` column has
#   no other way to learn what goes in that slot.
# Rejected: one line with a `<row-id>` placeholder. Every command this
#   engine renders is typeable as printed, and a placeholder in argument
#   position is the guess this block exists to remove.
# See: engine/cli.py `_open_excursion`, which is what these commands reach.
def _off_the_board(wid, row_ids):
    """The excursion, and the command that opens one from each askable row.

    Only askable rows: a row held by a dependency is not one an interrogator
    can act on yet, and a settled row has nothing left to send out.
    """
    out = ["  off the board", _para(EXCURSION, indent="    "), ""]
    out.append(_pairs(list(EXCURSION_KINDS)))
    out.append(_para("The commands below name find-prior-art. Put "
                     "build-a-prototype or draw-a-picture where it stands to "
                     "open that kind from the same row instead.", indent="    "))
    for rid in row_ids:
        out.append(located(f"    open {rid}:  spine open {EXCURSION_KINDS[0][0]} "
                           f"--parent {wid} --row {rid}"))
    out.append("")
    return out


def _board(state, wid):
    """The board's own state -- its voice, its counts, the tree its rows
    hang in, what the rows' own statuses already imply, and the one command
    that takes a row off the board -- so the agent reads them rather than
    counting rows by hand. A block appears only when it has something to
    say: no held rows or no ready cluster means that block does not print,
    since a heading over an empty list tells the reader less than no heading
    at all.
    """
    out = []
    for text in state["prose"].values():
        out.append(_para(text))
        out.append("")
    s = state["summary"]
    by_status = ", ".join(f"{k} {v}" for k, v in sorted(s["by_status"].items())) or "none"
    by_type = ", ".join(f"{k} {v}" for k, v in sorted(s["by_type"].items()) if k)
    out += [f"  the board:          {state['path']}",
            f"    {s['total']} rows -- status: {by_status}"
            + (f" -- type: {by_type}" if by_type else ""), ""]

    if state["tree"]:
        out.append("  the tree")
        out.append("\n".join(f"    {'  ' * d}{rid:<5} {status.split(':')[0]:<10} {label[:64]}"
                             for d, rid, status, label in state["tree"]))
        out.append("")

    askable = state["askable"]
    if askable:
        out.append("  askable now")
        out.append(_pairs(askable))
        out.append("")
        out.extend(_off_the_board(wid, [rid for rid, _ in askable]))

    held = state["held"]
    if held:
        out.append("  held")
        out.append(_pairs(held))
        out.append("")

    groups, ready = state["clusters"]["groups"], state["clusters"]["ready"]
    ready_tags = [t for t in groups if ready.get(t)]
    if ready_tags:
        # A ready group still holds every member the board ever put in it --
        # answered, moot, deferred rows included. Readiness itself is scoped
        # to open rows (boards.clusters), so the sitting to print is that
        # same scope: only the rows still to be asked, which is exactly
        # `askable` for a ready group.
        askable_ids = {rid for rid, _ in askable}
        out.append("  ready for one sitting")
        out.append(_pairs([(t, ", ".join(r.get("id", "") for r in groups[t]
                                          if r.get("id", "") in askable_ids))
                           for t in ready_tags]))
        out.append("")

    return out


def drift(measures):
    """How an artifact has moved across the rounds of its own segment.

    A notice, not a verdict. It says what happened and asks for attention; it
    never says an artifact is too long, because the engine cannot tell
    legitimate growth from accretion and an agent shown a threshold treats it
    as one. The reader decides -- that is the whole of it."""
    if len(measures) < 2:
        return []
    first, last, now = measures[0], measures[-2], measures[-1]
    def pct(then):
        return round((now["words"] - then["words"]) / then["words"] * 100)
    parts = [f"{now['words']} prose words", f"{pct(first):+d}% on the first round"]
    if last is not first:
        parts.append(f"{pct(last):+d}% on the last")
    return ["  " + pathlib.Path(now["path"]).name + " -- " + ", ".join(parts),
            "    growth is not a defect; unexamined growth is. Say which this was.",
            ""]


def status(st, form, response_path, prefill=None, returns=None, blocked=(),
           position=None, board=None, in_hand=None, answered=(), onward_to=None,
           returns_from="", role="", verdict="",
           row_returns=None, tier="", runner="", worktree="", branch="",
           filler_status="", waived=None, proofs=(), proof_wait=None,
           drops=(), runs_as=None, briefed_role=""):
    """The room description.

    `proofs` is `proof_readings`' own lines for the cut this room disposes
    of -- the engine ran each gate's `proof` once when the planner
    submitted, and a conductor routing the cut reads what came back beside
    the cut itself. Empty at every room that disposes of nothing trialled.

    `proof_wait` is `{"wid", "pid", "log"}` for a proof that outran the
    handback and is still running, detached, when this room is rendered --
    `[trial-detached]` (engine/checks.py). `proofs` above still carries
    whatever readings did land; this says, plainly, that one has not, and
    names the move that waits for it rather than leaving the conductor to
    guess why a reading is missing.

    Order is deliberate: a block first, because an open block outranks
    anything else; then who you are working for; then what arrived; then the
    imperative; then the one way to reply -- and `role` rides in the last of
    those, beside the form, because where the posture is written is only
    useful to whoever is about to fill it.

    `filler_status` names a childless form step's own automatic filler,
    read off `_form_filler_records`/`_form_filler_start_counts` by the
    caller: `"working"` suppresses the manual "fill it, then submit" line
    the same way `_dispatch_child`'s configured "working" row carries no
    brief -- a process already on this form, nothing left to type here.
    `"spent"` leaves that line in place (a human genuinely has to act now)
    and adds one word saying automatic filling is exhausted, distinguishing
    it from the ordinary, untouched form room `""` renders. `"principal"`
    likewise leaves the line in place and says why no filler was ever
    tried: the step is the run's principal's to fill (`run.principal_fills`
    -- its own terminal form, or an ask standing in its own journal), never
    a filler's, so `drive` never spawns one there. Never `standalone`'s own
    concern -- a fresh filler's own brief always reads `""` here, since no
    record of it exists yet at the moment it is built.

    `waived` is `(waived, named, reason)` for a step whose panel a `waive`
    amend covers in part or in full (`run.waived_panel`), said as a
    sentence beside the verdict's own, so a reader sees why this form is
    in front of it with fewer verdicts than the panel names.

    `tier`/`runner`/`worktree`/`branch` turn this same room into a
    standalone brief for a form-step filler who is not this run's own
    `status` caller: given any of `tier`, `runner` or `worktree`, the
    identical role/tier/runner/tree/root text `render.brief` prints for a
    dispatched child prints here too, by way of `_dispatch_lines`, and
    `legal_moves` -- a room's own `note`/`amend` escape hatch, not a
    filler's -- is left off. `role`'s own posture line is unaffected either
    way: it is this function's, not `_dispatch_lines`'s, in both cases.

    `drops` is `engine.drops.rejected_calls`'s own rows, already narrowed
    to the ones whose files intersect this room's diff (see `[prior-drops]`,
    engine/cli.py) -- empty everywhere but the gate's own route room, since
    only there is there a diff to narrow against.
    """
    wid = st["id"]
    out = preamble(st, blocked, position)

    if st.get("awaiting_close"):
        # A root run has no dispatcher, so an unconditional "returns to
        # whoever dispatched this run" would be untrue exactly half the time.
        does = (f"closing is what stamps your returns to {destination(onward_to)}"
                if onward_to else "closing is what writes the record")
        out.append(_para(f"Every step is done. The run is not finished until it "
                         f"is closed -- {does}."))
        out.append("")
        out.append(located(f"  close it with:     spine {wid} close"))
        return "\n".join(out)

    if not st.get("open"):
        out.append("  This run is closed. Its record is in "
                   f".agent-work/{wid.replace('.', '/')}/journal.toml")
        if onward_to:
            # Deliberately not "its step is complete": a panel step takes
            # one return per panelist, so that is false for every panelist but
            # the last. Name the destination, hand over one command, and let
            # the room at the other end describe itself.
            out.append("")
            out.append(f"  returned to {destination(onward_to)}.")
            out.append(_para("If you are the session dispatched for this run, your "
                             "turn ends here: reply `closed` and exit. What follows "
                             "is the dispatching conductor's.", indent="  "))
            out.append(located(f"  continue there:    spine {onward_to[0]}"))
        return "\n".join(out)

    if prefill:
        orders = dict(prefill)
        # A panelist's criteria is the one question it was sent to answer.
        # It opens the room, ahead of the orders it is answered against: as
        # one more row among them it sat some 470 lines down a reviewer's
        # room, below the whole call-tree.
        criteria = str(orders.pop("criteria", "") or "").strip()
        if criteria:
            out.append("  your criteria -- the one question you answer")
            out.append(_para(criteria, indent="    "))
            out.append("")
        rows = []
        for key, value in orders.items():
            rows.append((key, value))
            if (runs_as or {}).get(key):
                # A command is something to copy: on its own line, never
                # wrapped.
                rows.append((f"{key} runs as", Verbatim(runs_as[key])))
        shown = _pairs(rows)
        if shown:
            out.append("  your orders")
            out.append(shown)
            out.append("")

    out.extend(drift([m for m in st.get("measures", [])
                      if m.get("segment") == (st["current"] or {}).get("segment")]))

    if returns:
        # Which child came back is the first thing a conductor with several
        # gates in flight needs, and the engine has known it all along.
        out.append(f"  returns from {returns_from}" if returns_from else "  returns")
        out.append(_pairs(list(returns.items())))
        out.append("")

    if proofs:
        # The proof's one run at the cut, said as a reading rather than an
        # exit code: which of the three readings it is (`proof_readings`) is
        # what the conductor routes on, and the number alone says none of
        # them.
        out.append("  the proof, run once at the cut against the tree as it stands")
        for block in proofs:
            for line in block.split("\n"):
                out.append(_para(line, indent="    "))
        out.append("")

    if proof_wait:
        # The fourth case, said plainly rather than guessed at: a proof that
        # genuinely has not finished yet, still running past the handback
        # (`[trial-detached]`, engine/checks.py). Not one of the three
        # readings above -- there is nothing to route on yet -- so this
        # names the move that waits for it instead of leaving the room
        # silent about a reading that simply has not arrived.
        out.append("  the proof, cut against the tree as it stands, has not finished yet")
        out.append(_para(
            f"still running (pid {proof_wait.get('pid', '')}) -- not finished "
            f"at the cut; the reading lands once it does: "
            f"spine {proof_wait.get('wid', '')} wait", indent="    "))
        if proof_wait.get("log"):
            out.append(f"    what it is printing: {proof_wait['log']}")
        out.append("")

    if verdict:
        # Said as a sentence, not a labelled value: the verdict is why this
        # room is the room, and a reader who only sees the findings has to
        # guess whether they are a round's notes or a panel's objection.
        out.append(_para(f"The panel that last ruled here returned {verdict}."))
        out.append("")

    if waived:
        n, named, reason = waived
        back = named - n
        who = ("The panel here was waived" if n >= named
               else f"{n} of the {named} panelists here were waived -- the {back} that "
                    f"returned still count{'s' if back == 1 else ''}")
        out.append(_para(f"{who}. Reason: {reason}"))
        out.append("")

    if board:
        out.extend(_board(board, wid))

    for row_id, rets in (row_returns or {}).items():
        # An excursion's return, under the row it answers, until the agent
        # folds it into the board -- the engine never writes a board.
        for r in rets:
            out.append(f"  excursion returned to row {row_id} -- from {r.get('child', '')}")
            out.append(_pairs(list((r.get("fields") or {}).items())))
            out.append("")

    if drops:
        # Framed neutrally, never as a verdict on the finding in front of
        # you -- see `[prior-drops]` (engine/cli.py) for why this run's own
        # route room is where a `rejected` call from an earlier one comes
        # back into view. Lines joined by a blank line before a single
        # _para call, not one call per line, the same reason a triage note
        # once needed it: a wrapped line should not read as the start of
        # the next drop.
        out.append("  dropped before in runs touching these files")
        out.append(_para("\n\n".join(prior_drops(drops)), indent="    "))
        out.append("")

    out.append(_para(form.get("imperative", "")))
    out.append("")

    if in_hand:
        out.append("  still in hand on this form")
        out.append(_pairs(list(in_hand.items())))
        out.append("")

    if answered:
        out.append("  already answered on this form: " + ", ".join(answered))
        out.append("    read it before you add to it")
        out.append("    an earlier round's agent, or one that stopped, may have"
                   " written these")
        out.append("")

    standalone = bool(tier or runner or worktree)
    if standalone:
        out.extend(_dispatch_lines(role, tier, runner, worktree, branch))
        out.append("")

    written_at = posture(role)
    if written_at and role and role == briefed_role:
        # The brief that started this run printed this posture in full.
        out.append(f"  your posture:       {runmod.resolve_skill(role)} -- "
                   "printed in your brief; no need to read it again")
    elif written_at:
        out.append(f"  your posture:       {written_at}")
    if filler_status == "working":
        # No "fill it, then submit" beside a live pid -- the same
        # discipline `_dispatch_child`'s configured "working" row already
        # holds for a dispatched child's own brief, redrawn here since a
        # childless form step's filler is a process on this same form
        # rather than a child of its own.
        out.append("  form filler:        working -- already filling this "
                   "form, nothing to type here")
    else:
        if filler_status == "spent":
            out.append("  form filler:        spent -- automatic filling exhausted")
        elif filler_status == "principal":
            out.append("  form filler:        none -- this form is the run's principal's to fill")
        out.append(f"  your response form: {response_path}")
        out.append(located(f"  fill it, then:     spine {wid} submit"))
    if not standalone:
        out.append(legal_moves(wid))
    return "\n".join(out)


def lingering(children):
    """Dispatched children whose run is closed but whose process is not."""
    lines = [f"  still alive after its run closed: {child} (pid {pid}"
             + (f", log {log}" if log else "") + ")" for child, pid, log in children]
    return "\n".join(lines + [_para(
        "Their work is already returned; a process listed here is finished, "
        "and a child whose run is still open is never listed.", indent="  "), ""])


def unlanded_rungs(rungs):
    """Reserved anchors with no `map/parents.jsonl` row, said in the close room."""
    lines = [f"  reserved rung not landed: {anchor} (under {' '.join(parents) or 'no parent'})"
             for anchor, parents in rungs]
    return "\n".join(lines + [_para(
        "The spec reserved each anchor above for code this run would write, and "
        "no gate landed it: no line in the tree holds its bracketed id, so its "
        "map/parents.jsonl row was never written. Either put the anchor on the "
        "definition that carries that purpose and add its row before you close, "
        "or say in the close form why the rung was dropped.", indent="  "), ""])


def filler_done(step_id):
    """What a spawned form filler reads once its own step has submitted."""
    return _para(f"Your step is done: {step_id} is submitted, and it was the "
                 "one step you were started to fill. End your turn now. What "
                 "comes next belongs to whoever conducts this run.")


NULLS = "waived: <reason>  /  unknown: <reason>"


# [escape-for-field]
# Rationale: a `decision` field whose note declares its values refuses
#   `waived:` and `unknown:` -- `_check_vocabulary` rejects both, because a
#   waived verdict is no word the field declares, so `verdict_fold` resolves
#   it to a refusal naming that voice rather than to a ruling. So an empty
#   or in-hand answer on such a field cannot be offered the nulls: that is
#   advice the very next submit rejects. Where the values are enforced the
#   escape names them, in the phrasing `_check_vocabulary`'s refusal uses.
# Rejected: teaching `refusal()` to look the field up itself. It is handed a
#   field *id* -- sometimes a board file name, sometimes a bare word like
#   "reason" -- and most of its callers have no form field at all. The caller
#   holding the note is the only one that can answer.
# See: engine/cli.py `_check_vocabulary`, engine/forms.py `vocabulary`,
#   engine/forms.py `ESCAPES_REFUSED` -- the same correction on the template.
def escape_for(vocab, verb="fill"):
    """The escape a refusal offers on a field left unanswered: the two nulls,
    or -- where the engine enforces a vocabulary on the field -- its values.

    `verb` is what is left to do with the field: `fill` an empty one, `finish`
    one still carrying `working:`.
    """
    return (f"{verb} it with one of:  " + " | ".join(vocab) if vocab
            else f"{verb} it, or answer  {NULLS}")



# [the-escape-is-located-the-why-is-not]
# Rationale: `located` rewrites the bare word `spine` into an absolute path so
#   a command the engine prints can be run where the agent is standing. That
#   is right for every string the engine authored and wrong for the two parts
#   of a refusal that quote back what the engine was given -- the subject it
#   names and the reason it gives. In this repo `spine` is a word agents
#   write, and the rewrite was observed editing one:
#   `change: working: rewrite the /home/tommy/.../spine module and its tests`.
#   So the split is by role and is structural: the escape is the engine's own
#   command and is always located; `field_id` and `why` are where the agent's
#   own text lands and are never located.
# Rejected: an opt-in for callers with agent text to protect (a `quoting=`
#   parameter). It fixes the site it is written for and leaves others that
#   nobody remembers to convert -- `_check_id`'s work id, `_amend_add`'s
#   segment, and `_outcome`'s two -- the same fix-the-site-not-the-class
#   failure the defect itself comes from. An opt-in a caller can forget is
#   not a guarantee.
# Rejected: narrowing the regex instead. The rewrite is correct everywhere it
#   is applied to engine-authored strings, and the shapes it must keep
#   matching include a bare trailing `spine` with no arguments ("open runs:
#   spine") -- there is no lexical rule separating that from prose. The
#   defect is which text is routed through it, not how it matches.
# See: #81
def refusal(field_id, why, escape=""):
    """A refusal names what failed and how to get past it -- no lecture.

    The escape is a parameter because it is not always the same one. A board
    row takes `deferred:`, not `waived:`; a `decision` field takes one of the
    values its note declares and refuses the nulls; a lookup takes a
    different command entirely. One hardcoded suffix made half the refusals in
    this engine print an escape that does not work, which is worse than
    printing none.

    It is also the only part located, which is what keeps an agent's own
    words intact -- see [the-escape-is-located-the-why-is-not]. A `why` that
    wants to print a command belongs in the escape, which is where a reader
    looks for one anyway.

    There is no default escape. `FILL_OR_NULL` was one, and eleven refusals
    inherited it where it was irrelevant (`amend needs --reason`) or itself
    refused (a block list): a caller names the escape that works, or none.
    """
    return f"{field_id}: {why}" + (f"\n  {located(escape)}" if escape else "")


def _event(e):
    """One entry, said in one line. Every branch answers the same question --
    what happened -- so a trace stays greppable and diffable rather than
    needing to be read as prose."""
    k = e.get("kind")
    f = e.get("fields") or {}
    if k == "run":
        out = f"{e.get('assembly','')}  {e.get('title','')}"
        return out + (f"  <- dispatched by {e['parent']} at {e.get('parent_step','')}"
                      if e.get("parent") else "  (root)")
    if k == "step":
        what = (f"dispatches {e['dispatches']}" if e.get("dispatches")
                else f"panel x{len(e['panel'])}" if e.get("panel")
                else e.get("form", "(no form)"))
        return f"{e.get('id','')}  {what}  [{e.get('source','')}]"
    if k == "return":
        # `verdict` is a panelist's own field, read straight off its return.
        # `decision` is engine-computed: `cmd_close` stamps it off whatever
        # `decides` field the closing run itself last answered -- one stable
        # key rather than this reader guessing which assembly's field name
        # to look for.
        v = f.get("verdict") or e.get("decision") or ""
        return (f"{e.get('step','')} <- {e.get('child','')}"
                + (f"  {v.strip().split(chr(10))[0][:40]}" if v else ""))
    if k == "check":
        return f"exit {e.get('exit')}  {e.get('command','')}"
    if k == "check-started":
        # No exit status to say: the caller was handed back while this was
        # still running, and whatever it did lands as its own later entry.
        return (f"{e.get('step','')}  in flight (pid {e.get('pid')})  "
                + "  ".join(c.get("command", "") for c in e.get("commands") or []))
    if k == "note":
        return f"{e.get('kind_detail','')}  {e.get('text','') or e.get('about','')}"
    if k == "amend":
        return (f"{'ANCHOR ' if e.get('anchor') else ''}{e.get('action','')} "
                f"{e.get('step','')}  {e.get('reason','')}")
    if k == "submit":
        # A submit carries the checks its step ran. Rendering only the step id
        # would drop the one output a trace is most often opened to find.
        ran = "  ".join(f"[exit {c.get('exit')}] {c.get('command','')}"
                        for c in e.get("checks") or [])
        return f"{e.get('step','')}  {ran}".rstrip()
    return {"board": e.get("path", ""),
            "prefill": ", ".join(e.get("fields", {})), "closed": ""}.get(k, "")


def trace(wid, rows):
    """A run and everything it dispatched, as one timeline.

    The journal has always been an ordered event log; until this, nothing
    rendered it as one, so tracing a defect meant reading raw TOML across
    several files -- and the bugs that keep surfacing here live precisely at
    the seam *between* runs, which no single journal shows.

    Stamps are second-resolution. `cmd_trace` breaks ties deepest-run-first,
    which puts a child's `closed` before the `return` it causes -- correct for
    the seam this exists to debug, and the record's precision is not enough to
    promise more than that.
    """
    if not rows:
        return f"no history for {wid}"
    head = f"{wid} -- {len({r[1] for r in rows})} runs, {len(rows)} events"
    pad = max(len(r[1]) for r in rows) + 2
    lines = [head, ""]
    for at, run, _i, e in rows:
        lines.append(f"  {at}  {run.ljust(pad)}{e.get('kind','').ljust(8)}"
                     f"{' '.join(_event(e).split())}".rstrip())
    return "\n".join(lines)


def ledger(rows):
    """Every open run: id, title, where it stands. Generated, never stored."""
    if not rows:
        return "no open runs"
    return _pairs([(r["id"], f"{r.get('assembly','')}  {r.get('where','')}  "
                             f"{r.get('title','')}") for r in rows], indent="")


# [yield-head-prints-what-it-was-handed]
# Rationale: the head line is the round's own verdict record, prefixed by the
#   count of voices that sent it back where there are any -- so a seam whose
#   words are `go | stop` prints `2 stop`, and one whose panel could not be
#   read prints `unreadable p2`. Both come from `_round` (engine/
#   review_yield.py), which resolved them against that seam's own table.
# Rejected: a literal `"pass"` fallback for the not-revising branch. It reads
#   as a default and is in fact a second hardcoded vocabulary: rename a
#   seam's passing value and every clean round in the yield would still
#   print the old word, with nothing comparing anything for a check to catch.
def _yield_round(rnd):
    """One round's own line: the round's verdict record, how many of the
    panel sent it back, how many findings, and -- where the deciding submit
    ruled on them -- a tally of each call. `uncalled` is a real answer, not a
    gap: it is what a round at a seam with no route form (explore-an-idea's
    spec, the one left) always says, rather than a guessed-at count of
    blocking findings. A round with waived voices says how many and why,
    the reason inline the way `_event` prints an amend's; one waived whole
    has the quiet panel's empty verdict record, so that count and reason
    are its whole line. A round the conductor sent on says where, after an
    arrow: `-> rewrite` is the one place a rewrite shows."""
    head = f"{rnd['revising']} {rnd['verdict']}" if rnd["revising"] else rnd["verdict"]
    n = rnd["findings"]
    if n:
        tail = f"{n} finding" if n == 1 else f"{n} findings"
        calls = (" ".join(f"{c} {w}" for w, c in rnd["calls"].items())
                if rnd["called"] else "uncalled")
        head = f"{head}   {tail}   {calls}"
    if rnd.get("sent"):
        head = f"{head}   -> {rnd['sent']}"
    if rnd.get("waived"):
        note = f"{rnd['waived']} waived -- {rnd['reason']}"
        head = f"{head}   {note}" if head else note
    return head


def review_yield(entries):
    """The run's own review yield: per seam, per round, the panel's verdict,
    how many findings, and how each was called -- `engine/review_yield.py`'s
    derivation, printed here the same way `trace` prints a timeline nobody
    typed. Empty where the run judged nothing at a seam yet, which prints
    nothing rather than an empty header."""
    if not entries:
        return ""
    width = max(len(e["label"]) for e in entries)
    lines = ["review yield"]
    for e in entries:
        for i, rnd in enumerate(e["rounds"], start=1):
            label = e["label"].ljust(width) if i == 1 else " " * width
            lines.append(f"  {label}  r{i}  {_yield_round(rnd)}")
    return "\n".join(lines)
