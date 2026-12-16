# Coding Agents (Claude Code and Codex Plugin)

PolyBot ships a plugin for Claude Code and OpenAI Codex. It starts PolyBot's MCP server in
**shadow (paper) mode** and adds skills that teach the agent how to use PolyBot safely: read
markets, check strategies and risk, paper-trade, write strategies, and review results.

!!! danger "Real money"
    PolyBot can place real orders on Polymarket. The plugin is set up so that an agent cannot do
    that on its own:

    - The MCP server starts with `MCP_AI_TRADING_MODE=shadow` and `MCP_REQUIRE_APPROVAL=true`,
      whatever your `.env` says. Live tools are not even listed in shadow mode.
    - Live mode needs you to set `POLYBOT_MCP_MODE=live` in the environment that starts your agent.
      Even then every live order waits in the approval queue until you run
      `polybot mcp approve <id>` yourself.
    - The skills tell the agent to ask for explicit confirmation before proposing any real order,
      never to run `polybot mcp approve`, `polybot mcp mode live` or
      `polybot strategy shadow <name> --disable`, and never to ask for, read or print private keys
      or API secrets. Keep those in `.env` or a secret store, not in the conversation.

    Nothing PolyBot or an agent produces is financial advice.

## What you get

| Harness | What you get | Setup |
|---|---|---|
| Claude Code | MCP server, three skills, `/polybot:doctor` and `/polybot:paper-trade` | [Plugin](#claude-code) |
| OpenAI Codex CLI | MCP server and the same skills | [Plugin](#codex) |
| Cursor, VS Code, Claude Desktop, other MCP clients | MCP server | [MCP only](#other-mcp-clients) |

| Component | Name | Use |
|---|---|---|
| MCP server | `polybot` | `polybot mcp start` in your project directory, shadow mode, approval required |
| Skill | `polybot` | Operate PolyBot: markets, strategies, risk, shadow trades, approvals, audit log |
| Skill | `polybot-strategy` | Write and unit-test a `BaseStrategy` subclass and run it in shadow mode |
| Skill | `polybot-review` | Review paper results, AI trade proposals and pending approvals before anyone acts |
| Command | `/polybot:doctor` | Check the install, the mode and running services, without trading or writing anything |
| Command | `/polybot:paper-trade <idea>` | Analyse markets and paper-trade an idea in shadow mode |

## Install PolyBot

The plugin runs the `polybot` command on your `PATH`; it does not download anything.

```bash
uv tool install polybot-trader --with 'mcp<2'    # or: pip install polybot-trader 'mcp<2'
polybot --version
```

The `mcp<2` pin is needed until the fix in [#67](https://github.com/cryptuon/polybot/pull/67) is
released: the current release does not declare an upper bound, and the MCP SDK 2.x removed the
server API it uses.

If `polybot` is installed somewhere that is not on the agent's `PATH` (for example a project
virtualenv), set `POLYBOT_BIN` to its full path, such as `/path/to/polybot/.venv/bin/polybot`.
If it is missing, the plugin's MCP server stops with a message that says how to install it.

Most tools read PolyBot's running services and its `data/` directory. Start them yourself, in
your own terminal, from the same project directory:

```bash
polybot db init
polybot start
```

Without them, the agent can still read the configuration and strategy source, and the doctor
command will tell you which tools are unavailable.

## Claude Code

```bash
claude plugin marketplace add cryptuon/polybot
claude plugin install polybot@polybot
```

or inside a session:

```text
/plugin marketplace add cryptuon/polybot
/plugin install polybot@polybot
```

The marketplace is the polybot repository itself (`.claude-plugin/marketplace.json`). Start a new
session in your project and run `/polybot:doctor`.

To try a local checkout without installing it: `claude --plugin-dir /path/to/polybot`.

## Codex

Codex reads the same marketplace file:

```bash
codex plugin marketplace add cryptuon/polybot
codex plugin add polybot@polybot
```

This installs the `polybot` MCP server and the `polybot`, `polybot-strategy` and
`polybot-review` skills. Pick one from `/skills`, or describe the task and let Codex choose.

To add the skills without the plugin, copy them into your user skills folder:

```bash
git clone --depth 1 https://github.com/cryptuon/polybot /tmp/polybot-src
mkdir -p ~/.agents/skills && cp -R /tmp/polybot-src/skills/polybot* ~/.agents/skills/
```

## Other MCP clients

Harnesses without plugin support get the MCP server only. Set the safety variables in the server's
`env` yourself:

```json
{
  "mcpServers": {
    "polybot": {
      "command": "polybot",
      "args": ["mcp", "start"],
      "env": {
        "MCP_ENABLED": "true",
        "MCP_AI_TRADING_MODE": "shadow",
        "MCP_REQUIRE_APPROVAL": "true"
      }
    }
  }
}
```

Per-client file locations (Cursor, VS Code, Claude Desktop) are covered in the MCP client setup
guide proposed in [#59](https://github.com/cryptuon/polybot/pull/59). Gemini CLI:
`gemini mcp add -s user -e MCP_ENABLED=true -e MCP_AI_TRADING_MODE=shadow -e MCP_REQUIRE_APPROVAL=true polybot polybot mcp start`.

For agents that do not load skills, paste the rules from
[`llms.txt`](https://github.com/cryptuon/polybot/blob/main/llms.txt) into your project's
`AGENTS.md`.

## Configuration

| Variable | Default | Effect |
|---|---|---|
| `POLYBOT_BIN` | `polybot` | Path to the `polybot` command |
| `POLYBOT_MCP_MODE` | `shadow` | `disabled` (read-only), `shadow` (paper) or `live`. The plugin ignores `MCP_AI_TRADING_MODE` from `.env` |
| `MCP_MAX_POSITION_USD` | `100` | Largest single AI trade; read from `.env` as usual |

The plugin always sets `MCP_REQUIRE_APPROVAL=true`. See [AI Agents](ai-agents.md) for the full
list of MCP settings and tools.

## Troubleshooting

| Symptom | Fix |
|---|---|
| The `polybot` MCP server shows as failed | Run `polybot --version` in a new shell. GUI apps may not see your shell's `PATH`: set `POLYBOT_BIN`. Check `/mcp` for the error output. |
| `AttributeError: 'Server' object has no attribute 'list_tools'` | Your install pulled MCP SDK 2.x. Reinstall with `mcp<2` (see [Install PolyBot](#install-polybot)). |
| The client logs non-JSON lines from the server | Startup text goes to stdout on the current release; fixed by [#67](https://github.com/cryptuon/polybot/pull/67). Most clients skip those lines. |
| Tool calls hang | The PolyBot services are not running. Run `polybot start` in another terminal. |
| `list_markets` is empty | The scanner has not stored any markets yet; wait for its first scan. |
| `shadow_buy` fails with `create_shadow_position` | Known bug, [#9](https://github.com/cryptuon/polybot/issues/9). Paper-trade through a strategy in shadow mode meanwhile. |
| Strategy assessment tools fail with `DuckDBStore` | Known bug, [#74](https://github.com/cryptuon/polybot/issues/74). |
