"""What a run cost, read from the session transcripts Claude Code keeps.

Both arms are measured here, the same way: a plain run is one session, an
engine run is a conductor plus every child the engine dispatched, and all of
them leave a transcript under ~/.claude/projects/ keyed by working directory.
"""
import collections, glob, json, os, pathlib, re

# dollars per million tokens; cache writes are the one-hour kind Claude Code makes
PRICES = {"claude-haiku-4-5": {"in": 1.0, "out": 5.0, "cache_write": 2.0, "cache_read": 0.10}}
ROLES = ("issue-conductor", "gate-conductor", "spec-writer", "interrogator", "implementer",
         "reviewer", "planner", "critic", "excursion", "explorer")


def transcripts(workdir):
    slug = re.sub(r"[^A-Za-z0-9]", "-", str(pathlib.Path(workdir)))
    root = pathlib.Path.home() / ".claude" / "projects"
    return sorted(glob.glob(f"{root}/{slug}*/**/*.jsonl", recursive=True))


def bash_kind(cmd):
    if re.search(r"\bspine\b", cmd): return "spine"
    if re.search(r"\bpalette\b", cmd): return "palette"
    if re.search(r"\bgit\b", cmd): return "git"
    if re.search(r"\b(pytest|python3?|\./run)\b", cmd): return "run-code"
    if re.search(r"\b(ls|find|grep|rg|cat|sed|head|tail|wc)\b", cmd): return "look"
    return "other"


def price(model, u):
    p = next((v for k, v in PRICES.items() if (model or "").startswith(k)), None)
    if p is None:
        return None
    return (u["input"] * p["in"] + u["output"] * p["out"] + u["cache_write"] * p["cache_write"]
            + u["cache_read"] * p["cache_read"]) / 1e6


def session(path, leak_patterns=()):
    usage, tools, leaks, first, model = {}, collections.Counter(), [], None, None
    for line in open(path, errors="replace"):
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        msg = ev.get("message") or {}
        if ev.get("type") == "user" and first is None:
            c = msg.get("content")
            first = c if isinstance(c, str) else json.dumps(c)
        if ev.get("type") != "assistant":
            continue
        model = msg.get("model") or model
        if msg.get("id") and msg.get("usage"):
            usage[msg["id"]] = msg["usage"]      # one message spans several lines; the last holds
        for block in msg.get("content") or []:
            if block.get("type") != "tool_use":
                continue
            if block["name"] == "Bash":
                cmd = block["input"].get("command", "")
                tools["Bash:" + bash_kind(cmd)] += 1
                hit = [p for p in leak_patterns if p in cmd]
                if hit:
                    leaks.append({"patterns": hit, "command": cmd[:300]})
            else:
                tools[block["name"]] += 1
    tot = {"input": 0, "output": 0, "cache_write": 0, "cache_read": 0}
    for u in usage.values():
        tot["input"] += u.get("input_tokens", 0)
        tot["output"] += u.get("output_tokens", 0)
        tot["cache_write"] += u.get("cache_creation_input_tokens", 0)
        tot["cache_read"] += u.get("cache_read_input_tokens", 0)
    head = (first or "")[:1500]
    found = [(head.find(r), r) for r in ROLES if r in head]
    return {"file": os.path.basename(path), "role": min(found)[1] if found else "unnamed",
            "model": model, "messages": len(usage), "tokens": tot, "cost_usd": price(model, tot),
            "tool_calls": dict(tools), "tool_calls_total": sum(tools.values()), "leaks": leaks}


def cost_so_far(workdir):
    return sum(s["cost_usd"] or 0 for s in map(session, transcripts(workdir)))


def summarise(workdir, leak_patterns):
    sessions = [session(p, leak_patterns) for p in transcripts(workdir)]
    tokens, tools, by_role = collections.Counter(), collections.Counter(), {}
    for s in sessions:
        tokens.update(s["tokens"]); tools.update(s["tool_calls"])
        r = by_role.setdefault(s["role"], {"sessions": 0, "tool_calls": 0, "cost_usd": 0.0})
        r["sessions"] += 1; r["tool_calls"] += s["tool_calls_total"]; r["cost_usd"] += s["cost_usd"] or 0
    for r in by_role.values():
        r["cost_usd"] = round(r["cost_usd"], 3)
    return {"sessions": len(sessions), "tokens": dict(tokens),
            "cost_usd": round(sum(s["cost_usd"] or 0 for s in sessions), 3),
            "tool_calls": dict(tools), "tool_calls_total": sum(tools.values()),
            "by_role": by_role, "leak_flags": [l for s in sessions for l in s["leaks"]],
            "session_detail": [{k: v for k, v in s.items() if k != "leaks"} for s in sessions]}
