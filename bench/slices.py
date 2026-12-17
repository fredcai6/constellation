"""A plan's slices, read and checked by script.

The planner writes PLAN.md: which clauses of the spec need which, and the
slices they are built in. What a script can hold a plan to is here; whether
a slice is whole, and whether it is the right size, are a reader's calls.
"""
import re

# `[^\w\n]` is the markdown around a line's words (bullets, bold, colons),
# kept to the line it is on.
NEEDS = re.compile(r"^[^\w\n]*(S\d+)[^\w\n]+needs[^\w\n]+(.+)$", re.M | re.I)
SLICE = re.compile(r"^[^\w\n]*Slice[^\w\n]+(\d+)[^\w\n]*\(([^)\n]*)\)[^\w\n]*(.*)$", re.M | re.I)
ID = re.compile(r"S\d+")


def parse(plan):
    """`{"needs": {clause: [clauses]}, "slices": [(number, [clauses], what)]}`
    from PLAN.md's text, in the order written."""
    needs = {}
    for clause, rest in NEEDS.findall(plan):
        needs.setdefault(clause, [])
        needs[clause] += [n for n in ID.findall(rest) if n != clause and n not in needs[clause]]
    slices = [(int(n), ID.findall(ids), what.strip(" *_`")) for n, ids, what in SLICE.findall(plan)]
    return {"needs": needs, "slices": slices}


# [plan-check]
# Rationale: these are the rules of a plan a script can decide, so a planner
#   is told exactly which line broke which rule and no reader spends a turn
#   on them. Clauses that need each other in a circle are not a problem: they
#   rely on each other, so they belong in one slice, and the later-slice rule
#   already refuses the circle that crosses two.
def problems(clauses, plan):
    """What is wrong with a parsed plan, as sentences to hand back; empty
    when it holds. `clauses` is the spec's clause ids."""
    out, where = [], {}
    slices, needs = plan["slices"], plan["needs"]
    if not slices:
        return ["PLAN.md has no slice lines. Write each as `Slice 1 (S1, S2): <what can be checked>`."]
    numbers = [n for n, _, _ in slices]
    if numbers != list(range(1, len(slices) + 1)):
        out.append(f"The slices are numbered {numbers}. Number them 1, 2, 3 in the order they are built.")
    for n, ids, what in slices:
        if not ids:
            out.append(f"Slice {n} names no clauses.")
        if not what:
            out.append(f"Slice {n} does not say what can be checked once it is built.")
        for c in ids:
            if c not in clauses:
                out.append(f"Slice {n} names {c}, which is not a clause of SPEC.md.")
            elif c in where:
                out.append(f"{c} is in slice {where[c]} and in slice {n}. A clause is in exactly one slice.")
            else:
                where[c] = n
    for c in clauses:
        if c not in where:
            out.append(f"{c} is in no slice. Every clause of SPEC.md is in exactly one slice.")
    for c, wanted in needs.items():
        for w in [c, *wanted]:
            if w not in clauses:
                out.append(f"The line `{c} needs ...` names {w}, which is not a clause of SPEC.md.")
        for w in wanted:
            if c in where and w in where and where[w] > where[c]:
                out.append(f"{c} is in slice {where[c]} but needs {w}, which is in slice {where[w]}. "
                           "What a clause needs is in its own slice or an earlier one.")
    return list(dict.fromkeys(out))
