---
description: Check that PolyBot and its MCP server are installed and safely configured, without trading or changing anything
allowed-tools: Bash(polybot --version), Bash(command -v polybot), Bash(curl -s -m 3 http://127.0.0.1:8000/health/live)
---

Check the PolyBot setup and report each step as ok, warning or failed, with the fix for anything that is not ok. This is read-only: do not call `shadow_buy`, `shadow_sell`, `submit_order`, `strategy_enable`, `run_cli` or any other tool that changes state, do not run `polybot mcp status` (it can expire approvals in the state DB), and do not open or print `.env` or any key.

1. Run `polybot --version`. If it fails, the fix is `uv tool install polybot-trader --with 'mcp<2'` (or `pip install polybot-trader 'mcp<2'`), or set `POLYBOT_BIN` to the full path of the `polybot` command, then restart the session. Stop here if it is missing.
2. Check that the polybot MCP tools are available to you (for example `get_config`, `list_markets`, `get_strategies`, `get_risk_status`). If they are not, say so and suggest `/mcp` to see the server's status and error output. `AttributeError: 'Server' object has no attribute 'list_tools'` there means MCP SDK 2.x is installed: reinstall with `mcp<2`.
3. Call `get_config` and report `mcp.ai_trading_mode` and the risk limits. `shadow` or `disabled` is ok. If it is `live`, report a **warning** in bold: the agent can propose real orders, which still need human approval with `polybot mcp approve`.
4. Run `curl -s -m 3 http://127.0.0.1:8000/health/live` (the API's default address; use the host and port from `get_config` if they differ). If nothing answers, report a warning: the PolyBot services are not running, so market, strategy, position and shadow-trade tools will hang or fail until the user runs `polybot start` in their own terminal. Do not start it yourself.
5. Only if step 4 answered: call `get_strategies` and list each strategy's `enabled` and `shadow` flags. Any strategy with `enabled: true` and `shadow: false` trades real money: report it as a **warning**.

End with one line: ready for read-only analysis, ready for paper trading, or not ready (and why).
