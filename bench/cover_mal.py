"""How much of what mal's hidden tests exercise a plan's `shows` cases name.

The planner's one job is to choose the parts and say what shows each is done.
This measures that job alone, without building anything: every special form,
core function and piece of reader syntax the required tests of a stage use is
a behaviour, and a behaviour is covered when some gate's `shows` names it. The
list of what was missed is the useful output: it is what no gate was ever
asked to build.
"""
import pathlib, re, tomllib

SPECIAL = {"def!", "let*", "do", "if", "fn*", "quote", "quasiquote", "unquote",
           "splice-unquote", "defmacro!", "try*", "catch*", "macroexpand"}
SYNTAX = {"'": "reader:quote", "`": "reader:quasiquote", "~": "reader:unquote",
          "~@": "reader:splice-unquote", "@": "reader:deref", "^": "reader:with-meta",
          "{": "map-literal", "[": "vector-literal"}
TOKEN = re.compile(r'''[\s,]*(~@|[\[\]{}()'`~^@]|"(?:\\.|[^\\"])*"?|;.*|[^\s\[\]{}('"`,;)]*)''')


def vocabulary(source):
    core = (pathlib.Path(source) / "impls/python3/core.py").read_text()
    names = set(re.findall(r"^\s+'([^']+)':", core, re.M))
    return names | SPECIAL | {"not", "load-file", "cond", "*ARGV*", "*host-language*", "eval"}


def features(text, vocab):
    out = set()
    for tok in TOKEN.findall(text):
        if tok in SYNTAX:
            out.add(SYNTAX[tok])
        elif tok.startswith(":") and len(tok) > 1:
            out.add("keyword")
        elif tok.startswith('"'):
            out.add("string")
        elif tok in vocab:
            out.add(tok)
    return out


def required_inputs(test_file):
    """The input lines of a test file's required section: everything before
    its first deferrable or optional directive."""
    lines = []
    for line in pathlib.Path(test_file).read_text().splitlines():
        if re.match(r";>>>\s*(deferrable|optional)\s*=\s*True", line):
            break
        if line and not line.startswith(";"):
            lines.append(line)
    return "\n".join(lines)


def gate_shows(rundir):
    """Every gate's `shows`, read from the run's own journals."""
    out = {}
    for j in pathlib.Path(rundir).rglob("journal.toml"):
        try:
            entries = tomllib.loads(j.read_text()).get("entry", [])
        except tomllib.TOMLDecodeError:
            continue
        for e in entries:
            pre = e.get("prefill") or {}
            if e.get("kind") == "step" and e.get("dispatches") and "purpose" in pre:
                out[e["id"]] = str(pre.get("shows", ""))
    return out


def case_files(rundir):
    """Every step's cases file, where a run wrote its cases to files."""
    return {p.stem: p.read_text(errors="replace")
            for p in pathlib.Path(rundir).glob("work/cases/*.txt")}


def cover(rundir, source, stages):
    vocab = vocabulary(source)
    shows = gate_shows(rundir) or case_files(rundir)
    named = set().union(*(features(t, vocab) for t in shows.values())) if shows else set()
    rows, need_all = [], set()
    for stage in stages:
        if stage.startswith("step0"):   # an echo: its inputs are text, not mal
            continue
        need = features(required_inputs(pathlib.Path(source) / "impls/tests" / f"{stage}.mal"), vocab)
        need_all |= need
        rows.append({"stage": stage, "behaviours": len(need), "named": len(need & named),
                     "missed": sorted(need - named)})
    cases = sum(len([l for l in t.splitlines() if "=>" in l]) for t in shows.values())
    return {"gates": len(shows), "gates_with_shows": sum(bool(t.strip()) for t in shows.values()),
            "cases": cases, "behaviours": len(need_all), "named": len(need_all & named),
            "missed": sorted(need_all - named), "by_stage": rows}
