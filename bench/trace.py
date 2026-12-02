"""How much of its own why a finished tree carries, counted from its tags.

`standards/purpose.md` and the implementer skill say what a definition
carries: an anchor (`# [slug]`), a `Rationale:` and, where one was weighed, a
`Rejected:`, with the anchor's parents in `map/parents.jsonl`. This counts
them over the code a run wrote, tests left out, so two runs can be compared on
whether a later agent could read why the code is the way it is.
"""
import json, pathlib, re, shutil, subprocess, sys, tempfile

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


def map_report(workdir, engine_root):
    """What the repository's own code map says about a finished tree: how many
    definitions it found, how many say nothing about themselves (a hole is a
    definition with no docstring), and how many anchors reach a parent purpose.
    The map is the instrument the project already reads a tree with, so a run
    is measured by it rather than by a second opinion."""
    with tempfile.TemporaryDirectory(prefix="bench-map-") as tmp:
        tree = pathlib.Path(tmp) / "w"
        shutil.copytree(workdir, tree, symlinks=True, ignore=shutil.ignore_patterns(
            ".git", ".agent-work", ".worktrees", "__pycache__", ".code-map", "tests", "cases"))
        keep = tree / "map" / "parents.jsonl"
        rows = keep.read_text() if keep.exists() else None
        shutil.rmtree(tree / "map", ignore_errors=True)
        if rows is not None:
            (tree / "map").mkdir()
            keep.write_text(rows)
        git = lambda *a: subprocess.run(["git", *a], cwd=tree, capture_output=True, text=True)
        git("init", "--quiet"); git("add", "-A")
        git("-c", "user.email=bench@example.com", "-c", "user.name=bench", "commit", "--quiet", "-m", "tree")
        r = subprocess.run([sys.executable, "-m", "tools.code_map", "build", "--root", str(tree),
                            "--artifacts", str(tree / ".code-map"), "--out", str(tree / "map")],
                           cwd=engine_root, capture_output=True, text=True, timeout=300)
        out = r.stdout + r.stderr
        try:
            rep = json.loads((tree / ".code-map" / "render_report.json").read_text())
        except (OSError, ValueError):
            return {"note": "the map did not build: " + out[-300:]}
        m = re.search(r"parents: (\d+) anchor\(s\), (\d+) parents.jsonl entr\(ies\) -- (\d+) orphaned, (\d+) dangling", out)
        return {"entities": rep.get("entities"), "holes": rep.get("holes"), "ids": rep.get("ids"),
                "anchors": int(m.group(1)) if m else None, "parent_rows": int(m.group(2)) if m else None,
                "orphans": int(m.group(3)) if m else None, "dangling": int(m.group(4)) if m else None,
                "duplicate_ids": len(re.findall(r"^FAIL duplicate id", out, re.M))}
