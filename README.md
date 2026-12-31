<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset=".github/assets/banner-dark.svg">
    <img src=".github/assets/banner-light.svg" alt="PolyBot: Python framework for AI-agent trading on prediction markets" width="100%">
  </picture>
</p>

<p align="center">
  <a href="https://github.com/cryptuon/polybot/actions/workflows/ci.yml"><img src="https://github.com/cryptuon/polybot/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-blue" alt="License: MIT"></a>
  <a href="#status"><img src="https://img.shields.io/badge/status-alpha-orange" alt="Status: alpha"></a>
  <a href="#status"><img src="https://img.shields.io/badge/token-none-lightgrey" alt="Token: none"></a>
  <a href="https://github.com/cryptuon/polybot/issues?q=is%3Aopen+label%3A%22good+first+issue%22"><img src="https://img.shields.io/github/issues/cryptuon/polybot/good%20first%20issue?label=good%20first%20issues" alt="Good first issues"></a>
  <a href="https://github.com/cryptuon/polybot/discussions"><img src="https://img.shields.io/github/discussions/cryptuon/polybot" alt="Discussions"></a>
  <a href="pyproject.toml"><img src="https://img.shields.io/badge/python-3.11%2B-3776AB" alt="Python 3.11+"></a>
</p>

<p align="center">
  <a href="https://docs.cryptuon.com/polybot/">Docs</a> ·
  <a href="https://polybot.cryptuon.com/">Website</a> ·
  <a href="https://github.com/orgs/cryptuon/projects/1">Roadmap board</a> ·
  <a href="https://github.com/cryptuon/polybot/discussions">Discussions</a> ·
  <a href="CONTRIBUTING.md">Contributing</a> ·
  <a href="https://github.com/cryptuon/talent">Talent hub</a>
</p>

## What and why

PolyBot is a Python framework for **AI-agent trading on prediction markets**, starting with Polymarket. It gives LLM agents, and the humans supervising them, a typed and safe-by-default surface: a market scanner, 10 strategies that **paper-trade (shadow mode) by default**, a platform-wide risk manager, and a guarded **MCP server** where agents can analyse and *propose* while only a human can approve real orders or take a strategy live.

It is for developers and researchers who want to let agents work on event contracts without handing them a funded key and hoping. It is self-hosted and MIT-licensed: your keys, your data. It is not a hosted service, not a signals feed, and not financial advice; **no returns are promised or implied.**

<p align="center">
  <img src=".github/assets/terminal.svg" alt="Terminal session: polybot config, mcp mode live, mcp pending and ai plugins on a fresh checkout with no keys" width="860">
</p>

## Works with

- **Claude Code** — via the bundled plugin (`.claude-plugin/`) and skills (`skills/`), plus the guarded MCP server (`.mcp.json`).
- **Codex** — via `AGENTS.md`, the repo instructions Codex reads before working in this codebase.
- **Any MCP client** — PolyBot ships an MCP server, so MCP-compatible tools can call its market-data and paper-trading tools through the same guardrails.
- **Python 3.11+** — install with `uv` (see Quickstart) and use the `polybot` CLI or import the package directly.

- **OpenTelemetry**: optional traces for the signal-to-order path and MCP tool calls; install the `otel` extra (`uv sync --extra otel`) and set `OTEL_EXPORTER_OTLP_ENDPOINT` (see [docs/configuration.md](docs/configuration.md)).

## Status

PolyBot is **alpha** software (December 2026).

| | |
|---|---|
| ✅ **Works** | Polymarket market data, the scanner, 10 strategies in shadow (paper) mode, risk checks, the read-only / assessment / strategy-management MCP tools, the human approval CLI, audit log, FastAPI + dashboard, Claude Code / Codex plugin |
| 🚧 **In progress** | **Live Polymarket trading is blocked.** PolyBot still uses the archived `py-clob-client`. The [CLOB V2 migration to `polymarket-client`](https://github.com/cryptuon/polybot/issues/8) and a maintainer smoke test with a dedicated wallet are pending. See the [wallet and pUSD guide](documentation/docs/user-guide/venues/polymarket.md#setup). MCP `shadow_*`, `submit_order`, `cancel_order` and `close_position` call client methods that do not exist yet ([#9](https://github.com/cryptuon/polybot/issues/9)). Binance spot is partial. |
| 📋 **Planned** | **Kalshi and Opinion venues are stubs** ([#13](https://github.com/cryptuon/polybot/issues/13), [#103](https://github.com/cryptuon/polybot/issues/103)), and the multi-venue `BaseVenue` layer is not yet wired into the scanner/executor. Enforced daily loss limit for agents ([#11](https://github.com/cryptuon/polybot/issues/11)), a replay/backtest harness ([#14](https://github.com/cryptuon/polybot/issues/14)). |

> [!IMPORTANT]
> - **The HTTP API is not hardened yet; run it on localhost only.** The defaults (`API_HOST=127.0.0.1`, `docker-compose.yml` port bindings) already do this; do not expose it to a network. With `AUTH_ENABLED=true`, `/api` routes and `/ws` need an API key; the API refuses to start with auth off on a non-loopback host (see [Security](documentation/docs/deployment/security.md#authentication)).
> - **Install from source.** A `polybot-trader` 0.1.0 package exists on PyPI, but it has known issues; please don't install it. Use a source checkout (below) until a fixed release ships.
> - **Token:** none. This project has no token, and none is planned.

See the [roadmap board](https://github.com/orgs/cryptuon/projects/1), [ROADMAP.md](ROADMAP.md) and [open issues](https://github.com/cryptuon/polybot/issues).

## How it works

By default, paper buys start at the ask and sells at the bid, with 25 basis points of adverse slippage. Missing quotes fall back to the signal price. Realized PnL deducts price-dependent taker fees on entry and exit, using the market schedule or a fallback rate of 0.07. See [shadow mode settings](documentation/docs/user-guide/shadow-mode.md#fills-and-fees).

Services talk over NNG (nanomsg-next-gen) sockets. Every signal goes through the risk manager, and the executor turns it into a **shadow (paper) fill unless a human has promoted that strategy to live**. If the shadow setting cannot be read, the executor treats the strategy as shadow. Agents reach the system only through the MCP server, and anything that would move real money waits in an approval queue that only a human can clear.

```mermaid
flowchart LR
    PM["Polymarket APIs (core/client.py, core/websocket.py)"]
    SC["Scanner (services/scanner.py)"]
    PL["AI model plugins (plugins/)"]
    ST["10 strategies (strategies/)"]
    RM["Risk manager (risk/manager.py)"]
    EX["Executor (services/executor.py)"]
    SH["Shadow tracker: paper fills (core/shadow_tracker.py)"]
    LIVE["Live orders blocked<br/>CLOB V2 migration and wallet test pending"]
    DB["State + analytics (services/state.py, db/)"]
    API["FastAPI + WebSocket, localhost (api/)"]
    UI["Vue dashboard (frontend/)"]
    VEN["Kalshi / Opinion venues (venues/, stubs)"]

    AG["AI agent (any MCP client)"]
    MCP["Guarded MCP server (mcp/server.py, mcp/tools.py)"]
    AP["Approval queue (mcp/approval.py)"]
    AU["Audit log (mcp/audit.py)"]
    HU["Human operator: polybot mcp approve / reject"]

    PM -->|prices| SC
    SC -->|"PriceUpdate (NNG pub/sub)"| ST
    PL --> ST
    ST -->|"Signal (NNG push)"| EX
    EX -->|pre-trade check| RM
    EX -->|"shadow (default)"| SH
    EX -.->|"live, per strategy"| LIVE
    EX --> DB
    DB --> API --> UI
    VEN -.-> SC

    AG -->|typed tools| MCP
    MCP -->|"read markets, strategies, performance"| DB
    MCP -->|"proposed live order"| AP
    MCP --> AU
    HU -->|"approve / reject"| AP
    AP -.->|"approved order (tools in progress)"| EX

    classDef planned stroke-dasharray: 5 5
    class LIVE,VEN planned
```

Dashed boxes and arrows are blocked or not yet wired. The safety rules (shadow by default, fail closed to shadow, agents may never approve trades, change the AI trading mode or disable shadow mode) are part of the API and covered by tests in `tests/unit/services/` and `tests/unit/mcp/`.

## Features

| Feature | Status | Link |
|---|---|---|
| Polymarket market data (Gamma, CLOB, WebSocket) | ✅ works | [`core/`](src/polybot/core/) |
| 10 strategies, shadow (paper) mode by default | ✅ works | [Strategies](#strategies) |
| Platform-wide risk checks (position, exposure, daily loss, open orders) | ✅ works | [`risk/`](src/polybot/risk/) |
| MCP server: read-only, assessment and strategy-management tools | ✅ works | [AI agents guide](https://docs.cryptuon.com/polybot/user-guide/ai-agents/) |
| Human approval queue and agent audit log | ✅ works | [`mcp/`](src/polybot/mcp/) |
| Claude Code and Codex plugin (3 skills, 2 commands) | ✅ works | [Plugin](#claude-code-and-codex-plugin) |
| FastAPI + WebSocket API and Vue dashboard (localhost only) | ✅ works | [`api/`](src/polybot/api/), [`frontend/`](frontend/) |
| AI model plugins (LLM, Perplexity, baselines) | ✅ works | [`plugins/`](src/polybot/plugins/) |
| MCP paper/live order tools | 🚧 in progress | [#9](https://github.com/cryptuon/polybot/issues/9) |
| Live Polymarket trading (CLOB V2) | 🚧 blocked pending migration and wallet test | [#8](https://github.com/cryptuon/polybot/issues/8) |
| Binance spot venue | 🚧 partial | [`venues/binance.py`](src/polybot/venues/binance.py) |
| Enforced daily loss limit for agents | 📋 planned | [#11](https://github.com/cryptuon/polybot/issues/11) |
| Kalshi and Opinion venues | 📋 planned (stubs) | [#13](https://github.com/cryptuon/polybot/issues/13) |
| Replay / backtest harness | 📋 planned | [#14](https://github.com/cryptuon/polybot/issues/14) |

## Quick start

Prerequisites: Python 3.11+ and [uv](https://docs.astral.sh/uv/). Node 20 only if you want to build the dashboard. Market data and shadow trading need **no wallet and no keys**.

```bash
# Install from source (recommended until a fixed PyPI release ships)
git clone https://github.com/cryptuon/polybot
cd polybot
uv sync

# Configuration: every variable is listed in .env.example.
# Leave all Polymarket credentials and the funder address blank.
# Public market data and shadow trading work without a wallet.
cp .env.example .env

# Initialise the SQLite and DuckDB stores
uv run polybot db init

# Enable a strategy; new strategies start in shadow mode (no real orders)
uv run polybot strategy enable arbitrage
uv run polybot strategy list   # the Shadow column should show a check mark

# Start all services (API binds to 127.0.0.1:8000)
uv run polybot start
```

The dashboard is served at http://localhost:8000/ui once it is built (`cd frontend && npm ci && npm run build`, then copy `frontend/dist` to `src/polybot/ui/dist`). Or build everything in Docker, which binds to localhost only:

```bash
docker compose up -d
```

Contributor checks (the same commands CI runs, see [AGENTS.md](AGENTS.md)):

```bash
uv sync --extra dev
uv run ruff check src/ tests/
uv run ruff format --check src/ tests/
mkdir -p data && AUTH_ENABLED=false POLYMARKET_PRIVATE_KEY= \
  uv run pytest tests/ --cov=src/polybot --cov-fail-under=10
uv run mypy src/polybot/ --ignore-missing-imports   # advisory
```

### Agents: MCP server

```bash
export MCP_ENABLED=true
export MCP_AI_TRADING_MODE=shadow   # the default: agents paper-trade only
uv run polybot mcp start
```

### Claude Code and Codex plugin

The repository is its own plugin marketplace. The plugin starts the MCP server in shadow (paper) mode with human approval required, and adds three skills (`polybot`, `polybot-strategy`, `polybot-review`) plus `/polybot:doctor` and `/polybot:paper-trade`:

```bash
claude plugin marketplace add cryptuon/polybot
claude plugin install polybot@polybot
# Codex: codex plugin marketplace add cryptuon/polybot && codex plugin add polybot@polybot
```

Agents never approve trades, switch to live mode or handle private keys. See [Coding Agents (Plugin)](documentation/docs/user-guide/agent-harnesses.md).

## Project layout

```text
polybot/
├── src/polybot/
│   ├── cli.py          # `polybot` Click CLI
│   ├── config.py       # pydantic-settings; every env var is in .env.example
│   ├── services/       # scanner, strategy_runner, executor, state, analytics, api_service (NNG)
│   ├── strategies/     # one file per strategy, all subclass BaseStrategy
│   ├── risk/           # cross-venue risk manager and exposure tracking
│   ├── mcp/            # MCP server, tools, handlers, approval queue, audit log
│   ├── core/           # Polymarket client, auth, WebSocket, rate limiter, shadow tracker
│   ├── api/            # FastAPI app, routes, WebSocket, metrics
│   ├── db/             # SQLite (state) and DuckDB (analytics) stores + NNG clients
│   ├── plugins/        # AI model plugins (LLM, Perplexity, baselines)
│   └── venues/         # multi-venue layer (Kalshi/Opinion stubs, not yet wired in)
├── frontend/           # Vue 3 + Vite dashboard
├── tests/              # tests/api and tests/unit/<area>; no network, wallet or keys
├── skills/, commands/, .claude-plugin/, .mcp.json   # Claude Code / Codex plugin
├── documentation/      # MkDocs site -> docs.cryptuon.com/polybot
├── docs/               # older Markdown notes
└── deploy/             # Prometheus config for docker-compose
```

## Contributing

PolyBot is the most-starred project in Cryptuon Research, and there is plenty to pick up: venue adapters, the CLOB V2 migration, a replay harness, strategy docs, integrations with agent frameworks, and listings.

- **Start here:** [good first issues](https://github.com/cryptuon/polybot/issues?q=is%3Aopen+label%3A%22good+first+issue%22)
- **Well-specified tasks** for humans or coding agents: [`agent-ready`](https://github.com/cryptuon/polybot/issues?q=is%3Aopen+label%3Aagent-ready) (each names the files and the "Done when" criteria)
- **Everything planned:** the [roadmap board](https://github.com/orgs/cryptuon/projects/1)
- **Questions and ideas:** [Discussions](https://github.com/cryptuon/polybot/discussions)
- **How to work in the repo:** [AGENTS.md](AGENTS.md) (commands, layout, safety rules) and [CONTRIBUTING.md](CONTRIBUTING.md) (PR flow). Security reports: [SECURITY.md](SECURITY.md).
- **Find collaborators and roles** across the org: the [talent hub](https://github.com/cryptuon/talent)

Cryptuon Research is community-driven, with no company behind it; mainnet deployments and tokens happen only by community consensus ([charter](https://github.com/cryptuon/.github/blob/main/CHARTER.md)).

## Contributors

Thanks to everyone who has contributed. Pick an issue labelled [`good first issue`](https://github.com/cryptuon/polybot/issues?q=is%3Aopen+label%3A%22good+first+issue%22)
or browse the [roadmap board](https://github.com/orgs/cryptuon/projects/1) to join them.

[![Contributors](https://contrib.rocks/image?repo=cryptuon/polybot)](https://github.com/cryptuon/polybot/graphs/contributors)

See the [org-wide contributors wall](https://github.com/cryptuon/.github/blob/main/CONTRIBUTORS.md).

---

# Reference

## Why this matters in 2026

Two curves are crossing. Prediction markets went from a niche to one of the most-watched market structures anywhere: election, macro and event contracts now clear real volume across Polymarket, Kalshi and a growing set of on-chain venues. At the same time, LLM agents crossed the threshold where they can genuinely reason over market microstructure, read news and hold a thesis.

The obvious next step, *let an agent trade these markets*, is also the dangerous one. An agent with an API key and no guardrails is a liability, not a product. PolyBot exists for the safe version of that idea: agents as **first-class principals with typed tools, hard risk limits, and mandatory human approval on anything that moves real money.** The default is paper trading. Going live is an explicit, per-strategy decision, and even then an agent proposes while a human disposes.

The interesting engineering problem is not "can the model trade" but "can it trade *safely, auditably, and within limits you set*." That is the problem PolyBot is built around.

**No returns are promised or implied.** Prediction-market trading carries financial risk; PolyBot is infrastructure for doing it carefully, not a strategy for making money.

## Why PolyBot?

Most people building an agent for prediction markets end up hand-writing a bespoke bot per venue: a Polymarket script, a Kalshi script, a fragile LLM prompt, and risk checks copy-pasted into each. PolyBot replaces that with one typed framework.

| Approach | Bespoke bots per venue | PolyBot |
|----------|------------------------|---------|
| **Venues** | One integration per script | Polymarket today; a shared `BaseVenue` interface for Kalshi, Opinion and Binance is in progress |
| **Domain model** | Re-derive markets/orders/positions each time | Shared Pydantic types across every venue and strategy |
| **Risk** | Bolted onto each script, drifts out of sync | Position/exposure/loss caps enforced in the platform, pre-submission |
| **Agent access** | Custom prompt glue, no guardrails | MCP server with typed tools; agents cannot approve their own trades |
| **Safety default** | Usually live from day one | Paper (shadow) mode by default |
| **Audit** | Ad hoc logging, if any | Every signal, order, and tool call logged |
| **License** | Varies | MIT |

*Honest tradeoff:* a bespoke bot for a single venue can be simpler and lower-dependency if you only ever trade that one venue and never involve an agent. PolyBot earns its weight when you want multiple venues, agent access, or shared risk, not before.

- **Agent-native**: an MCP server exposes typed tools so Claude, GPT, or any MCP client can query markets, inspect strategies and analyse performance. Approval-gated order tools are in progress.
- **Human-in-the-loop**: agent-proposed live trades go to an approval queue that only a human (CLI) can clear; agents can put strategies into shadow mode but never take them out.
- **Shadow mode**: every strategy paper-trades by default; a human promotes it to live per-strategy, reversibly. If the stored setting cannot be read, the executor treats the strategy as shadow.
- **Risk controls**: position limits, daily loss limits, exposure caps, enforced platform-wide before submission.
- **Typed**: type hints and Pydantic models throughout; `mypy --strict` is the goal (advisory in CI while existing errors are fixed).
- **Self-hosted**: Docker, Prometheus metrics, structured logging. Your infra, your keys.

## Strategies

PolyBot includes 10 trading strategies for prediction markets:

| Strategy | Description | Risk Level |
|----------|-------------|------------|
| **Arbitrage** | Buy YES + NO when combined price < $1 | Low |
| **Statistical Arbitrage** | Trade correlated markets that diverge | Medium |
| **AI Model** | ML/LLM-predicted probability mispricing | Medium |
| **Spread Farming** | Provide liquidity, capture bid-ask spread | Low |
| **Copy Trading** | Mirror successful whale traders | Medium |
| **Resolution Arb** | Near-expiry mispricing opportunities | Low |
| **Calendar Spread** | Time-based price discrepancies | Medium |
| **Momentum** | Trend-following on price movements | High |
| **Poll Divergence** | Trade when polls diverge from prices | Medium |
| **Volume Spike** | React to unusual volume patterns | High |

Risk levels describe strategy mechanics, not expected returns; every strategy can lose money. The repo does not yet include backtests or published results for any strategy; treat them as starting points to evaluate in shadow mode.

[Full strategy documentation](https://docs.cryptuon.com/polybot/user-guide/strategies/)

## AI agent integration

PolyBot treats AI agents as first-class principals via MCP (Model Context Protocol).

| Feature | Description |
|---------|-------------|
| **Market Analysis** | Query markets, prices, positions |
| **Shadow Trading** | Paper trade without real money |
| **Live Trading** | Real orders with human approval workflow (in progress) |
| **Strategy Assessment** | Analyze performance, suggest improvements |
| **CLI Execution** | Run whitelisted polybot commands programmatically |

### Trading modes

The default mode is `shadow`. An agent cannot move real money until you explicitly switch to `live`, and even then each trade is approval-gated.

| Mode | Description |
|------|-------------|
| `disabled` | AI can only read market data |
| `shadow` | AI can paper trade (no real money): **default** |
| `live` | AI can submit real orders (human approval required; order tools in progress) |

### Safety controls

- **Paper-trading default**: agents start in `shadow`; live trading is opt-in, per-strategy.
- **Human-in-the-loop**: live trades require human approval by default (`MCP_REQUIRE_APPROVAL`).
- **Position limits**: AI order size is checked against `MCP_MAX_POSITION_USD`.
- **Daily loss limit**: new live agent orders are refused once today's realised and unrealised agent loss reaches `MCP_DAILY_LOSS_LIMIT_USD` (`0` turns it off).
- **Approval queue**: pending live trades wait for a human at the CLI.
- **Audit logging**: all AI actions logged for review.
- **CLI whitelist**: only read-only and housekeeping commands are allowed via MCP; `mcp approve/reject/mode` and `strategy shadow` are human-only.

[AI Integration Guide](https://docs.cryptuon.com/polybot/user-guide/ai-agents/)

## Extending PolyBot

Add your own strategies, venues, or AI models.

### Custom strategy

```python
from polybot.strategies.base import BaseStrategy, StrategyConfig
from polybot.models.messages import PriceUpdate, Signal, SignalAction

class MyStrategy(BaseStrategy):
    name = "my_strategy"
    description = "My custom trading strategy"
    
    def _get_config(self) -> StrategyConfig:
        return StrategyConfig(max_position_size=100.0)
    
    async def scan(self, update: PriceUpdate) -> list[Signal]:
        # Your alpha logic here
        if self._found_opportunity(update):
            return [Signal(
                strategy=self.name,
                market_id=update.market_id,
                token_id=update.token_id,
                action=SignalAction.BUY,
                price=update.ask,
                size=50.0,
                reason="Custom signal",
            )]
        return []
    
    async def should_exit(self, position, update) -> bool:
        # Exit when the position is up 10% on cost
        position.update_unrealized_pnl(update.mid)
        return (position.unrealized_pnl or 0) > 0.10 * position.cost_basis
```

### AI model plugin

```python
from polybot.plugins.base import AIModelPlugin, MarketContext, Prediction

class MyAIPlugin(AIModelPlugin):
    name = "my_ai"
    version = "1.0.0"
    
    async def initialize(self, config: dict) -> None:
        self.model = load_my_model(config["model_path"])
    
    async def predict(self, context: MarketContext) -> Prediction:
        prob = self.model.predict(context.question)
        return Prediction(
            yes_probability=prob,
            confidence=0.8,
            reasoning="Model analysis"
        )
    
    async def should_update(self) -> bool:
        return False
```

[Developer Guide](https://docs.cryptuon.com/polybot/developer-guide/)

## CLI reference

```bash
# Service management
polybot start              # Start all services
polybot api                # Run API server only
polybot scanner            # Run scanner only
polybot executor           # Run executor only

# Strategy management
polybot strategy list              # List all strategies
polybot strategy enable <name>     # Enable a strategy
polybot strategy disable <name>    # Disable a strategy
polybot strategy shadow <name>     # Toggle shadow mode
polybot strategy run <name>        # Run single strategy

# AI model tools
polybot ai plugins                 # List AI plugins
polybot ai predict <market_id>     # Test prediction
polybot ai scan                    # Scan for opportunities

# MCP (AI Agent) management
polybot mcp start                  # Start MCP server
polybot mcp status                 # Show status and pending approvals
polybot mcp mode <mode>            # Set AI trading mode
polybot mcp pending                # List pending approvals
polybot mcp approve <id>           # Approve AI trade
polybot mcp reject <id>            # Reject AI trade
polybot mcp audit                  # View AI action audit log

# Database
polybot db init            # Initialize databases
polybot db stats           # Show performance stats

# Configuration
polybot config             # Show current config
polybot auth               # Manage API credentials
```

## Comparison with alternatives

The honest baseline for most teams isn't another framework; it's writing a bespoke bot per venue. PolyBot compares against that and the closest existing tools:

| Feature | PolyBot | Bespoke bots per venue | OctoBot Prediction | Poly-Maker |
|---------|---------|------------------------|-------------------|------------|
| Strategies | 10 built-in | Whatever you write | Copy + Arb | Market Making |
| Multi-venue | Polymarket today; Kalshi/Opinion/Binance in progress | One per bot | No | No |
| Domain model | Shared, typed | Re-derived per bot | Via OctoBot | Ad hoc |
| AI plugins | Any model, typed | DIY prompt glue | Via OctoBot | None |
| **MCP Server** | **Yes: typed tools (order tools in progress)** | No | No | No |
| **Claude Code Skill** | **Yes: /polybot** | No | No | No |
| **AI Trading Modes** | **3 (disabled/shadow/live)** | DIY | N/A | N/A |
| **Approval Workflow** | **Human-in-the-loop queue (in progress)** | DIY | No | No |
| **Audit Logging** | **Full AI action logs** | DIY | Basic | None |
| Paper-trading default | Yes | Rarely | Yes | No |
| License | MIT | Yours | GPL-3.0 | MIT |

*When a bespoke bot wins:* single venue, no agent, minimal dependencies. *When PolyBot wins:* multiple venues, agent access, or a shared risk model you want enforced once rather than re-implemented per script.

## Documentation

- [Installation Guide](https://docs.cryptuon.com/polybot/getting-started/installation/)
- [Configuration Reference](https://docs.cryptuon.com/polybot/getting-started/configuration/)
- [Strategy Deep Dives](https://docs.cryptuon.com/polybot/user-guide/strategies/)
- [Building Custom Strategies](https://docs.cryptuon.com/polybot/developer-guide/extending/custom-strategy/)
- [AI Plugin Development](https://docs.cryptuon.com/polybot/developer-guide/extending/ai-plugins/)
- [Docker Deployment](https://docs.cryptuon.com/polybot/deployment/docker/)
- [API Reference](https://docs.cryptuon.com/polybot/developer-guide/api-reference/)
- [Roadmap](ROADMAP.md) · [Changelog](CHANGELOG.md)

## Disclaimer

This software is for educational and research purposes. Trading on prediction markets involves financial risk. PolyBot makes no representation or warranty about returns. Use at your own discretion. Not financial advice.

---

## Part of Cryptuon Research

`polybot` is one of [20 open-source blockchain-infrastructure projects](https://www.cryptuon.com/projects) from **[Cryptuon Research](https://www.cryptuon.com)**: blockchain theory, shipped as protocols.

**Related projects:** [dgbit](https://dgbit.cryptuon.com/) · [Mentat](https://mentat.cryptuon.com/) · [Moby Market](https://mobymarket.cryptuon.com/)

Docs: [docs.cryptuon.com/polybot](https://docs.cryptuon.com/polybot/) · Contact: [contact@cryptuon.com](mailto:contact@cryptuon.com)

Part of [Cryptuon Research](https://www.cryptuon.com). MIT licensed, see [LICENSE](LICENSE).
