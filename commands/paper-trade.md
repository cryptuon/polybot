---
description: Analyse prediction markets and paper-trade an idea with PolyBot in shadow mode (no real money)
argument-hint: <idea, e.g. "markets on the Fed decision where YES + NO < 0.98">
---

Paper-trade this idea with PolyBot in shadow (paper) mode only: $ARGUMENTS

Follow the polybot skill. First call `get_config` and stop if `ai_trading_mode` is `live` until the user confirms they want to continue in a live-capable session; never call `submit_order`, `close_position` or any live tool from this command. Find the relevant markets with `list_markets` and `get_market`, state the thesis and the exact paper trades you would make (market, side, size in USD within `MCP_MAX_POSITION_USD`, reason), place them with `shadow_buy` / `shadow_sell` if those tools work, and report the paper positions. If the shadow tools fail (issue #9), say so and show the trades as a plan instead. Label every result as paper, and say that it is not financial advice. If no idea was given, ask for one first.
