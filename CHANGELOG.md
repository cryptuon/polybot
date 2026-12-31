# Changelog

All notable changes to PolyBot will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added
- Nano (XNO) as a crypto asset: the `xno` ticker maps to `XNO` and hedges on Binance `XNOUSDT`
  spot. The bare word "nano" is left unmapped, since it also turns up in model names (#168).
- `PriceUpdate` now carries the token's `outcome` (`YES` or `NO`), so strategies can tell
  the two tokens of a market apart (#26).
- Optional OpenTelemetry traces for signal execution, MCP tools and LLM calls (`otel` extra).

### Changed
- Migrated Polymarket positions, trades and leaderboard reads to Data API v2. Copy trading now
  checks all pages of open positions and uses leaderboard volume measured in shares.
- Updated PyPI package metadata in `pyproject.toml` to reflect the project's current alpha status (description, `Development Status :: 3 - Alpha`, and trimmed keywords).
- Shadow trades now cross the spread by default, respect price bounds and known ticks, and deduct taker fees from realized PnL. Configure these assumptions with `SHADOW_*` settings (#39).

### Fixed
- `polybot --log-level` now rejects unknown logging levels with a Click usage error
  instead of an `AttributeError` (#127).
- `MomentumStrategy` and `VolumeSpikeStrategy` now count the positions loaded in strategy
  state against their position caps, so the caps and `get_stats()` no longer report zero
  positions (#176).
- `polybot ai predict --config` now rejects malformed JSON and non-object values with a Click
  usage error before opening the database (#128).
- `polybot start --no-api` now starts every registered service except the API; the state,
  strategy runner and strategy logs services were left out before (#126).
- MCP paper orders use the executor's shadow tracker. Live tools use the `mcp_agent`
  strategy, which defaults to shadow mode. Failed executions are recorded as failed
  in the human approval queue (#9).
- `GET /api/markets` applies `search` and `tag` before paging, so later pages are no longer empty and
  `total` counts every match.
- MCP approvals now use the SQLite state database so concurrent approvals execute at most once.
  `polybot mcp pending` shows seconds remaining. Pending requests in the old JSON file must be resubmitted.
- Live YES and NO holdings now use long exit rules and close with a sell. Position direction and token outcome are tracked separately.
- MCP guardrails `MCP_RATE_LIMIT_PER_MIN` and `MCP_MAX_DAILY_TRADES` are now enforced: tool calls over
  the per-minute limit and agent trades (`shadow_buy`, `shadow_sell`, `submit_order`) over the daily
  limit return an error and are audit-logged. Closing and cancelling stay available. The daily
  limit fails closed: trades are refused when audit logging is off or the log cannot be read, a
  trade whose audit entry cannot be written is not made, and concurrent trade calls are serialised.
- Scanner polls and streams both outcome tokens, publishes quotes from `price_change` events,
  subscribes markets added on refresh and drops closed ones, and no longer publishes one-sided books.
- Clarify that `mcp mode` configures the next MCP server start and cannot change an already-running server.
- Deliver WebSocket events in order when multiple events arrive in one JSON array.
- Authenticate and maintain executor user-channel subscriptions, including newly traded markets.
- Apply confirmed fills once per order leg, preserve partial-sell positions and strategy attribution,
  and update persisted positions and risk exposure without double-counting realized PnL.
- Remove successfully cancelled stale orders from pending state while retaining their order history.
- MCP strategy-assessment tools (`get_strategy_logs`, `get_strategy_signals`, `get_strategy_performance`,
  `analyze_strategy`, `compare_strategies`, `suggest_strategy_improvements`) return JSON instead of
  failing with `AttributeError`; when the strategy logs or state service is not running they return an
  error field after 5 seconds instead of waiting forever. `get_shadow_performance` now says it does not
  separate shadow and live.
- `.env.example` and the docs now use the `RISK_` names that `RiskConfig` reads
  (`RISK_MAX_POSITION_SIZE_USD`, `RISK_MAX_TOTAL_EXPOSURE_USD`, `RISK_DAILY_LOSS_LIMIT_USD`,
  `RISK_MAX_OPEN_ORDERS`); the unprefixed names were silently ignored. `.env.example` drops the
  `*_ENABLED` strategy lines (strategies are enabled with `polybot strategy enable`), lists every
  setting, and `tests/unit/test_env_example.py` keeps it in step with `Settings`.
- CLOB requests no longer send a browser `User-Agent`: the patch of `py-clob-client` request
  headers is removed, so the library's own header is sent (#12).
- The MCP tools `get_positions` and `get_risk_status` now see stored positions. They passed
  `open`/`closed`/`all` to a store that keeps `OPEN`/`CLOSED`, so both always found none.
  `get_positions` also filters by strategy in the query and returns positions as JSON, and
  `get_risk_status` counts every open position, without the 100-row limit (#181).

### Added
- Read-only `CcxtPredictionVenue` adapter for Kalshi markets and quotes through the optional
  `ccxt` extra; trading and order methods raise `NotImplementedError` until #103 (#142).
- Optional `ccxt` extra (`pip install "polybot-trader[ccxt]"`; ccxt >= 4.5.66 for the prediction
  namespace) plus sanitized Kalshi demo fixtures under `tests/fixtures/ccxt/` for offline venue tests.
- LLM plugin budget and model allow-list: `max_tokens_per_day` (resets at UTC midnight) and
  `max_requests_per_hour` return a no-trade prediction once used up, `allowed_models` rejects other
  models at start-up, and the Prometheus counters `polybot_llm_tokens_total` and
  `polybot_llm_budget_exhausted_total` report usage. Perplexity grounding tokens count towards the
  daily budget, and a response without usable `usage` counts a conservative estimate.
- Initial public release
- 10 trading strategies: Arbitrage, Statistical Arbitrage, AI Model, Spread Farming, Copy Trading, Resolution Arb, Calendar Spread, Momentum, Poll Divergence, Volume Spike
- Multi-venue support: Polymarket, Kalshi, Binance (for hedging)
- AI plugin system for custom prediction models
- Vue.js dashboard with real-time updates
- Shadow mode for paper trading
- Risk management: position limits, daily loss limits, exposure caps
- CLI for strategy and service management
- Docker and Docker Compose support
- Prometheus metrics and Grafana dashboards
- MkDocs documentation

## [0.1.0] - 2026-04-15

### Added
- Initial release of PolyBot trading system
- Core trading infrastructure with NNG messaging
- FastAPI REST API and WebSocket gateway
- SQLite for operational data, DuckDB for analytics
- Comprehensive test suite
- CI/CD with GitHub Actions

[Unreleased]: https://github.com/cryptuon/polybot/compare/v0.1.0...HEAD
[0.1.0]: https://github.com/cryptuon/polybot/releases/tag/v0.1.0
