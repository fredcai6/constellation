"""How much of its own why a finished tree carries, counted from its tags.

`standards/purpose.md` and the implementer skill say what a definition
carries: an anchor (`# [slug]`), a `Rationale:` and, where one was weighed, a
`Rejected:`, with the anchor's parents in `map/parents.jsonl`. This counts
them over the code a run wrote, tests left out, so two runs can be compared on
whether a later agent could read why the code is the way it is.
"""
import json, pathlib, re

ANCHOR = re.compile(r"^\s*#\s*\[[a-z0-9][a-z0-9-]*\]\s*$", re.M)
DEFN = re.compile(r"^\s*(def|class)\s+\w+", re.M)


def trace(workdir):
    workdir = pathlib.Path(workdir)
    files = [p for p in workdir.rglob("*.py")
             if not ({".agent-work", ".worktrees", "tests", "__pycache__"} & set(p.relative_to(workdir).parts))
             and not p.name.startswith("test_")]
    text = "\n".join(p.read_text(errors="replace") for p in files)
    parents = workdir / "map" / "parents.jsonl"
    rows = []
    if parents.exists():
        for line in parents.read_text().splitlines():
            try:
                rows.append(json.loads(line))
            except ValueError:
                pass
    anchors = set(re.findall(r"#\s*\[([a-z0-9][a-z0-9-]*)\]\s*$", text, re.M))
    return {"files": len(files), "lines": text.count("\n"), "definitions": len(DEFN.findall(text)),
            "anchors": len(ANCHOR.findall(text)), "rationales": len(re.findall(r"#\s*Rationale:", text)),
            "rejected": len(re.findall(r"#\s*Rejected:", text)),
            "limits": len(re.findall(r"#\s*(Limit|Limits|Shortcoming|Known gap|Not handled):", text, re.I)),
            "docstrings": len(re.findall(r'^\s*("""|\'\'\')', text, re.M)) // 2,
            "parent_rows": len(rows),
            "anchors_with_a_parent_row": len(anchors & {r.get("id") for r in rows})}
