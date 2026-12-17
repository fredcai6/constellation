"""Model profiles: what the workflow assumes about a model, read from
`profiles.toml` at the engine's root.

The table is keyed by model id, not by a repository's tier names, because
the facts in it are about the model: the same model is sized the same way
in every repository and under every harness.
"""

import fnmatch
import pathlib
import tomllib

PATH = pathlib.Path(__file__).resolve().parent.parent / "profiles.toml"


def load(path=None):
    """The table's rows, in file order. A missing file is an empty table."""
    p = pathlib.Path(path or PATH)
    if not p.exists():
        return []
    return tomllib.load(open(p, "rb")).get("profile", [])


def _literal(pattern):
    return sum(1 for c in pattern if c not in "*?[]")


# [profile-match]
# Rationale: model ids carry dates, versions and a harness's own provider
#   prefix (`claude-haiku-4-5-20251001`, `anthropic/claude-haiku-4-5`), so a
#   row names a family by pattern. The pattern with the most literal
#   characters wins, so a row for one model overrides its family's row
#   whatever order the file lists them in.
# Rejected: a default row for an unmatched model. A size nobody chose would
#   be applied silently to a model nobody has looked at.
def lookup(model, rows=None):
    """`(row, pattern)` for the row whose pattern fits `model` best, or
    `(None, "")` where none fits. The id is tried whole and without its
    `provider/` prefix."""
    rows = load() if rows is None else rows
    names = {model, model.split("/", 1)[-1]}
    best = (None, "")
    for row in rows:
        for pattern in row.get("match", []):
            if any(fnmatch.fnmatchcase(n.lower(), pattern.lower()) for n in names):
                if best[0] is None or _literal(pattern) > _literal(best[1]):
                    best = (row, pattern)
    return best
