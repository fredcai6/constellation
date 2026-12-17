"""What a run cost, read from the session transcripts Claude Code keeps.

Both arms are measured here, the same way: a plain run is one session, an
engine run is a conductor plus every child the engine dispatched, and all of
them leave a transcript under ~/.claude/projects/ keyed by working directory.
"""
import collections, glob, json, os, pathlib, re

# dollars per million tokens; cache writes are the one-hour kind Claude Code makes
PRICES = {"claude-haiku-4-5": {"in": 1.0, "out": 5.0, "cache_write": 2.0, "cache_read": 0.10},
          # list API prices; on a subscription the dollars are an equivalent, not a bill
          "gpt-6-luna": {"in": 0.10, "out": 0.50, "cache_write": 0.125, "cache_read": 0.01},
          # Sol: launch list price for gpt-6-sol, assumed for the point releases; approximate
          "gpt-6": {"in": 2.0, "out": 10.0, "cache_write": 2.5, "cache_read": 0.20}}
ROLES = ("standing in for the owner", "ran out of room", "the learner", "the builder", "issue-conductor", "gate-conductor", "orchestrator", "plan reviewer", "spec-writer", "interrogator", "adjudicator", "test writer", "implementer",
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


def codex_transcripts(workdir, since):
    """Codex session logs whose working directory is `workdir` or under it.
    They are filed by date, not by directory, so every log since the run
    began is opened far enough to read where it ran."""
    root, out, day = pathlib.Path.home() / ".codex" / "sessions", [], since.date()
    import datetime
    while day <= datetime.date.today() + datetime.timedelta(days=1):
        for p in sorted(glob.glob(f"{root}/{day:%Y/%m/%d}/*.jsonl")):
            try:
                meta = json.loads(open(p, errors="replace").readline()).get("payload", {})
            except ValueError:
                continue
            if str(meta.get("cwd", "")).startswith(str(workdir)):
                out.append(p)
        day += datetime.timedelta(days=1)
    return out


def codex_session(path, leak_patterns=()):
    tools, leaks, first, model, total, messages = collections.Counter(), [], None, None, {}, 0
    for line in open(path, errors="replace"):
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        p = ev.get("payload") or {}
        if ev.get("type") == "turn_context":
            model = p.get("model") or model
        if p.get("type") == "token_count" and (p.get("info") or {}).get("total_token_usage"):
            total = p["info"]["total_token_usage"]
        if p.get("type") == "message" and p.get("role") == "user":
            text = " ".join(c.get("text", "") for c in p.get("content") or [] if isinstance(c, dict))
            if first is None and "<environment_context>" not in text:
                first = text
        if p.get("type") == "message" and p.get("role") == "assistant":
            messages += 1
        if p.get("type") in ("custom_tool_call", "function_call", "local_shell_call"):
            cmd = str(p.get("input") or p.get("arguments") or p.get("action") or "")
            tools["Bash:" + bash_kind(cmd)] += 1
            hit = [x for x in leak_patterns if x in cmd]
            if hit:
                leaks.append({"patterns": hit, "command": cmd[:300]})
    cached = total.get("cached_input_tokens", 0)
    tot = {"input": total.get("input_tokens", 0) - cached, "output": total.get("output_tokens", 0),
           "cache_write": total.get("cache_write_input_tokens", 0), "cache_read": cached}
    head = (first or "")[:1500]
    found = [(head.find(r), r) for r in ROLES if r in head]
    return {"file": os.path.basename(path), "role": min(found)[1] if found else "unnamed",
            "model": model, "messages": messages, "tokens": tot, "cost_usd": price(model, tot),
            "tool_calls": dict(tools), "tool_calls_total": sum(tools.values()), "leaks": leaks}


def pi_transcripts(workdir):
    """Pi session logs of a run: the bench gives each run its own session directory."""
    root = pathlib.Path(workdir).parent / f"{pathlib.Path(workdir).name}-pi" / "sessions"
    return sorted(str(p) for p in root.glob("**/*.jsonl")) if root.exists() else []


def pi_session(path, leak_patterns=()):
    """One Pi session: tokens summed over its assistant messages, tool calls counted."""
    tools, leaks, first, model, messages = collections.Counter(), [], None, None, 0
    tot = {"input": 0, "output": 0, "cache_write": 0, "cache_read": 0}
    calls_seen, first_write, ctx = 0, None, 0
    for line in open(path, errors="replace"):
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        if ev.get("type") == "model_change":
            model = ev.get("modelId") or ev.get("model") or model
        m = ev.get("message") or {}
        content = m.get("content") if isinstance(m.get("content"), list) else []
        if m.get("role") == "user" and first is None:
            first = " ".join(c.get("text", "") for c in content if isinstance(c, dict))
        if m.get("role") == "assistant":
            messages += 1
            u = m.get("usage") or {}
            tot["input"] += u.get("input", 0); tot["output"] += u.get("output", 0)
            tot["cache_read"] += u.get("cacheRead", 0); tot["cache_write"] += u.get("cacheWrite", 0)
            ctx = u.get("input", 0) + u.get("cacheRead", 0)
            for c in content:
                if isinstance(c, dict) and c.get("type") == "toolCall":
                    args = json.dumps(c.get("arguments", {}))
                    # how much an agent reads before it first writes: calls and context
                    if first_write is None and (c.get("name") in ("write", "edit") or "cat >" in args):
                        first_write = {"calls_before": calls_seen, "context": ctx}
                    calls_seen += 1
                    tools[f'{c.get("name", "tool")}:' + bash_kind(args)] += 1
                    hit = [x for x in leak_patterns if x in args]
                    if hit:
                        leaks.append({"patterns": hit, "command": args[:300]})
    head = (first or "")[:1500]
    found = [(head.find(r), r) for r in ROLES if r in head]
    return {"file": os.path.basename(path), "role": min(found)[1] if found else "unnamed",
            "model": model, "messages": messages, "tokens": tot, "cost_usd": price(model, tot),
            "tool_calls": dict(tools), "tool_calls_total": sum(tools.values()), "leaks": leaks,
            "first_write": first_write}


def sessions_of(workdir, agent, since, leak_patterns=()):
    """A run's sessions in one harness, or in each of a list of them."""
    if not isinstance(agent, str):
        return [s for a in agent for s in sessions_of(workdir, a, since, leak_patterns)]
    if agent == "pi":
        return [pi_session(p, leak_patterns) for p in pi_transcripts(workdir)]
    if agent == "codex":
        return [codex_session(p, leak_patterns) for p in codex_transcripts(workdir, since)]
    return [session(p, leak_patterns) for p in transcripts(workdir)]


def cost_so_far(workdir, agent="claude", since=None):
    return sum(s["cost_usd"] or 0 for s in sessions_of(workdir, agent, since))


def summarise(workdir, leak_patterns, agent="claude", since=None):
    sessions = sessions_of(workdir, agent, since, leak_patterns)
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
