"""Public metadata of the 15 evaluated agents (harness pins and reasoning effort)."""

from __future__ import annotations

CODEX = ("Codex CLI", "0.153.4")
CLAUDE_CODE = ("Claude Code", "2.1.263")

# slug, display name, vendor, harness, model id, reasoning effort  (order = reported V2C table)
_ROWS = [
    ("claude-sonnet-5.5", "Claude Sonnet 5.5", "Anthropic", CLAUDE_CODE, "claude-sonnet-5-5", "max"),
    ("gpt-6-astra", "GPT-6 Astra", "OpenAI", CODEX, "gpt-6-astra", "max"),
    ("claude-opus-5.5", "Claude Opus 5.5", "Anthropic", CLAUDE_CODE, "claude-opus-5-5", "max"),
    ("gpt-6.1-sol", "GPT-6.1 Sol", "OpenAI", CODEX, "gpt-6.1-sol", "max"),
    ("gemini-4-argon", "Gemini 4 Argon", "Google", CLAUDE_CODE, "gemini-4-argon", "max"),
    ("gpt-6.1-terra", "GPT-6.1 Terra", "OpenAI", CODEX, "gpt-6.1-terra", "max"),
    ("kimi-k3.1-pro", "Kimi K3.1 Pro", "Moonshot AI", CLAUDE_CODE, "kimi-k3.1-pro", "max"),
    ("deepseek-v4.1-flash", "DeepSeek-V4.1-Flash", "DeepSeek", CLAUDE_CODE, "deepseek-v4.1-flash", "max"),
    ("kimi-k3", "Kimi K3", "Moonshot AI", CLAUDE_CODE, "kimi-k3", "max"),
    ("muse-spark-1.3", "Muse Spark 1.3", "Meta", CLAUDE_CODE, "muse-spark-1.3", "max"),
    ("mimo-v2.6-pro", "MiMo-V2.6-Pro", "Xiaomi", CLAUDE_CODE, "mimo-v2.6-pro", "max"),
    ("qwen3.8-max", "Qwen3.8-Max", "Alibaba", CLAUDE_CODE, "qwen3.8-max", "max"),
    ("glm-5.3-flash", "GLM-5.3-Flash", "Zhipu AI", CLAUDE_CODE, "glm-5.3-flash", "max"),
    ("doubao-seed-2.1-pro", "Doubao-Seed-2.1-Pro", "ByteDance", CLAUDE_CODE, "doubao-seed-2.1-pro", "max"),
    ("grok-4.7", "Grok 4.7", "xAI", CLAUDE_CODE, "grok-4.7", "xhigh"),
]

AGENTS = [
    {
        "agent": slug,
        "display_name": name,
        "vendor": vendor,
        "harness": harness[0],
        "harness_version": harness[1],
        "model_id": model,
        "reasoning_effort": effort,
    }
    for slug, name, vendor, harness, model, effort in _ROWS
]
BY_SLUG = {row["agent"]: row for row in AGENTS}
SLUGS = [row["agent"] for row in AGENTS]


def display_name(slug: str) -> str:
    return BY_SLUG.get(slug, {}).get("display_name", slug)
