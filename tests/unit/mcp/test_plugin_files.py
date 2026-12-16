"""The Claude Code / Codex plugin files parse, agree, and keep the safety defaults."""

import json
import re
from pathlib import Path

from polybot.mcp.tools import (
    get_assessment_tools,
    get_cli_tools,
    get_live_tools,
    get_readonly_tools,
    get_shadow_tools,
)

ROOT = Path(__file__).resolve().parents[3]
SKILLS = {"polybot", "polybot-strategy", "polybot-review"}


def _frontmatter(path: Path) -> dict[str, str]:
    text = path.read_text(encoding="utf-8")
    match = re.match(r"---\n(.*?)\n---\n", text, re.S)
    assert match, f"{path} has no frontmatter"
    fields = {}
    for line in match.group(1).splitlines():
        key, sep, value = line.partition(":")
        if sep:
            fields[key.strip()] = value.strip()
    return fields


def test_manifests_agree() -> None:
    plugin = json.loads((ROOT / ".claude-plugin/plugin.json").read_text())
    market = json.loads((ROOT / ".claude-plugin/marketplace.json").read_text())
    assert plugin["name"] == "polybot"
    assert re.fullmatch(r"\d+\.\d+\.\d+", plugin["version"])
    entries = [p for p in market["plugins"] if p["name"] == plugin["name"]]
    assert len(entries) == 1
    assert entries[0]["source"] in ("./", ".")


def test_mcp_server_starts_in_shadow_mode_with_approval() -> None:
    mcp = json.loads((ROOT / ".mcp.json").read_text())
    server = mcp["mcpServers"]["polybot"]
    script = " ".join([server["command"], *server["args"]])
    assert "mcp start" in script
    assert "MCP_REQUIRE_APPROVAL=true" in script
    assert 'MCP_AI_TRADING_MODE="${POLYBOT_MCP_MODE:-shadow}"' in script
    assert "MCP_REQUIRE_APPROVAL=false" not in script


def test_skills_and_commands_have_frontmatter() -> None:
    found = {p.name for p in (ROOT / "skills").iterdir() if p.is_dir()}
    assert found == SKILLS
    for skill in SKILLS:
        fields = _frontmatter(ROOT / "skills" / skill / "SKILL.md")
        assert fields.get("name") == skill
        assert fields.get("description")
    for command in (ROOT / "commands").glob("*.md"):
        assert _frontmatter(command).get("description"), command


def test_llms_txt_names_only_real_tools() -> None:
    tools = {
        t.name
        for group in (
            get_readonly_tools,
            get_assessment_tools,
            get_cli_tools,
            get_shadow_tools,
            get_live_tools,
        )
        for t in group()
    }
    section = (ROOT / "llms.txt").read_text().split("## MCP tools", 1)[1].split("\n## ", 1)[0]
    named = set(re.findall(r"`([a-z_]+)`", section))
    assert named, "no tools listed in llms.txt"
    assert named <= tools, f"unknown tools in llms.txt: {sorted(named - tools)}"
    assert tools <= named, f"tools missing from llms.txt: {sorted(tools - named)}"
