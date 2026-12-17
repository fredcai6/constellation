"""Which model fills each role of a run.

The table has the shape of a repository's `constellation.toml`: `[models]`
maps a tier to a model id and `[roles]` maps a role to a tier, so an
assignment tried on the bench is written the way the engine reads one. A
role's value that is no tier is taken as a model id. A role the table does
not list runs on the run's own model.
"""
import tomllib

# The roles a spec-loop run fills. `owner` is the bench's stand-in for the
# person who asked; the rest are the workflow's own.
SPECLOOP = ("interrogator", "owner", "spec-writer", "planner", "plan-reviewer", "test-writer",
            "implementer", "reviewer", "orchestrator")
LOCAL = ("qwen-27b", "qwen4", "dory", "ornith")


def load(path):
    """`{role: model id}` from a table file; empty for no file."""
    if not path:
        return {}
    table = tomllib.load(open(path, "rb"))
    tiers = table.get("models", {})
    return {role: tiers.get(value, value) for role, value in table.get("roles", {}).items()}


# [role-harness]
# Rationale: a model is reached through the harness that can run it, so a
#   run whose roles sit on different models is a run across harnesses. The
#   harness follows from the model: the labels the bench serves from this
#   machine go to Pi, OpenAI's to Codex, Anthropic's to Claude Code.
def harness_of(model, default):
    """The harness that runs `model`; `default` where the id says nothing."""
    if any(model == k or model.startswith(k + "-") for k in LOCAL):
        return "pi"
    if model.startswith("gpt-"):
        return "codex"
    if model.startswith("claude-"):
        return "claude"
    return default


def resolve(table, role, run_agent, run_model):
    """`(harness, model)` for `role`: the table's model on its own harness,
    else the run's own pair unchanged."""
    if role not in table:
        return run_agent, run_model
    return harness_of(table[role], run_agent), table[role]
