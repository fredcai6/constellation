"""Merge several planners' cases for the same steps into one list.

Each opinion stays whole, as its own file and so its own session, which keeps
one planner's definitions away from another's. What a script can settle
between them it settles:

  the same case twice     an opinion's line that an earlier opinion already has,
                          word for word and free of earlier definitions, is dropped;
  a disagreement, voted   the same thing typed, different answers expected: where
                          more opinions hold one answer than any other, the
                          minority's lines are dropped;
  a disagreement, open    no answer has more votes than the rest: every line is
                          kept and the disagreement is listed in DISPUTES.md,
                          with the unit each side cites, for someone to rule on.

A line that leans on something typed earlier in its own file (a name it
defined) is never compared across opinions: the same words can rightly give
different answers after different definitions.
"""
import pathlib, re, shutil

from bench import cases_mal

DEFINES = re.compile(r"\(\s*(?:def!|defmacro!)\s+([^\s()]+)")
TOKEN = re.compile(r"[^\s()\[\]{}'`~@^\",;]+")


def lines_of(path):
    """(raw line, typed, expected, leans on an earlier definition) for each case line; others pass through."""
    defined, out = set(), []
    for raw in path.read_text(errors="replace").splitlines():
        got = cases_mal.parse(raw)
        if not got:
            out.append((raw, None, None, False))
            continue
        typed, expect = got[0]
        leans = bool(set(TOKEN.findall(typed)) & defined) or bool(DEFINES.search(typed))
        defined |= set(DEFINES.findall(typed))
        out.append((raw, " ".join(typed.split()), expect, leans))
    return out


def same_answer(a, b):
    if a == b:
        return True
    for pat, lit in ((a, b), (b, a)):
        m = re.fullmatch(r"/(.*)/", pat)
        if m and not re.fullmatch(r"/(.*)/", lit):
            try:
                if re.search(m.group(1), lit.replace("\\n", "\n")):
                    return True
            except re.error:
                pass
    return False


def merge(opinion_dirs, out_dir, stages):
    out_dir = pathlib.Path(out_dir)
    (out_dir / "cases").mkdir(parents=True, exist_ok=True)
    first = pathlib.Path(opinion_dirs[0])
    if (first.parent / "units").exists() and not (out_dir / "units").exists():
        shutil.copytree(first.parent / "units", out_dir / "units")
    stats = {"opinions": len(opinion_dirs), "cases_in": 0, "cases_out": 0, "same_dropped": 0,
             "voted": 0, "voted_lines_dropped": 0, "open": 0}
    disputes = []
    for st in stages:
        files = [lines_of(pathlib.Path(d) / f"{st}.txt") if (pathlib.Path(d) / f"{st}.txt").exists() else []
                 for d in opinion_dirs]
        stats["cases_in"] += sum(1 for f in files for _, t, _, _ in f if t)
        # answers each opinion gives to each free-standing line
        said = {}
        for k, f in enumerate(files):
            for _, typed, expect, leans in f:
                if typed and not leans:
                    said.setdefault(typed, {}).setdefault(k, expect)
        drop = set()                       # (opinion, typed) to leave out
        for typed, by in said.items():
            camps = []                     # [[answer, [opinions]]]
            for k, e in by.items():
                for c in camps:
                    if same_answer(c[0], e):
                        c[1].append(k)
                        break
                else:
                    camps.append([e, [k]])
            if len(camps) == 1:
                for k in sorted(by)[1:]:
                    drop.add((k, typed)); stats["same_dropped"] += 1
                continue
            camps.sort(key=lambda c: -len(c[1]))
            if len(camps[0][1]) > len(camps[1][1]):
                stats["voted"] += 1
                for c in camps[1:]:
                    for k in c[1]:
                        drop.add((k, typed)); stats["voted_lines_dropped"] += 1
                for k in sorted(camps[0][1])[1:]:
                    drop.add((k, typed)); stats["same_dropped"] += 1
            else:
                stats["open"] += 1
                disputes.append(f"{st}: `{typed}` -- " + " | ".join(
                    f"opinion {'+'.join(str(k + 1) for k in c[1])} expects `{c[0]}`" for c in camps))
        for k, f in enumerate(files):
            kept = [raw for raw, typed, _, leans in f if not (typed and not leans and (k, typed) in drop)]
            n = sum(1 for raw in kept if cases_mal.parse(raw))
            stats["cases_out"] += n
            if n:
                name = f"{st}.txt" if k == 0 else f"{st}.{chr(ord('a') + k)}.txt"
                (out_dir / "cases" / name).write_text("\n".join(kept) + "\n")
    (out_dir / "DISPUTES.md").write_text("\n".join(disputes) + ("\n" if disputes else ""))
    return stats
