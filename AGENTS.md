# AGENTS.md

Notes for coding agents (and humans) working on PolyBot, a Python framework for agent-driven trading on prediction markets (Polymarket today), with a FastAPI backend, NNG-connected services, an MCP server and a Vue dashboard.

This file is for changing PolyBot. If you are an agent *using* PolyBot to analyse markets or paper-trade, read the skills in [`skills/`](skills/) (`polybot`, `polybot-strategy`, `polybot-review`) and [Coding Agents (Plugin)](documentation/docs/user-guide/agent-harnesses.md) instead.

## Commands

These match `.github/workflows/ci.yml` (Python 3.11, `uv`). Dev tools are an optional extra, so use `--extra dev`, not `--dev`.

```sh
uv sync --extra dev                       # install package + dev tools
uv run ruff check src/ tests/             # lint (CI gate)
uv run ruff format --check src/ tests/    # format check (CI gate)
mkdir -p data && AUTH_ENABLED=false POLYMARKET_PRIVATE_KEY= \
  uv run pytest tests/ --cov=src/polybot --cov-fail-under=10   # tests (CI gate)
uv run mypy src/polybot/ --ignore-missing-imports               # advisory, not yet clean
uvx bandit -r src/polybot/ -ll                                  # advisory security scan
uv build                                                        # wheel + sdist
docker build -t polybot .                                       # image (CI builds it on main)
cd documentation && uv run --extra docs mkdocs build --strict   # docs site
cd frontend && npm ci && npm run build                          # dashboard (not yet in CI)
```

Tests must not need network access, a wallet, or API keys. Never put real keys in tests, fixtures or `.env` files you commit.

## Layout

- `src/polybot/cli.py`: the `polybot` Click CLI (entry point `polybot.cli:main`).
- `src/polybot/config.py`: pydantic-settings config; every env var is listed in `.env.example`.
- `src/polybot/services/`: long-running services (`scanner`, `executor`, `state`, `analytics`, `strategy_runner`, `api_service`) talking over NNG (`core/nng.py`).
- `src/polybot/services/executor.py`: turns signals into shadow (paper) fills or live orders. `_is_shadow_mode` must fail closed.
- `src/polybot/core/`: Polymarket client (`client.py`, wraps `py-clob-client`), L1/L2 auth (`auth.py`), WebSocket manager, rate limiter, shadow tracker.
- `src/polybot/strategies/`: one file per strategy, all subclass `BaseStrategy` (`scan`, `should_exit`); registered in `strategies/__init__.py`.
- `src/polybot/venues/`: multi-venue abstraction. Kalshi and Opinion are stubs; this layer is not yet used by the services.
- `src/polybot/risk/`: cross-venue risk manager and exposure tracking.
- `src/polybot/mcp/`: MCP server (`server.py`), tool schemas and dispatch (`tools.py`), handlers (`handlers.py`), human approval queue (`approval.py`), audit log (`audit.py`).
- `src/polybot/api/`: FastAPI app, routes, WebSocket, metrics. `src/polybot/db/`: SQLite (state) and DuckDB (analytics, strategy logs) stores plus NNG clients for them.
- `tests/`: `tests/api/` (FastAPI TestClient) and `tests/unit/<area>/`. Shared fixtures in `tests/conftest.py`.
- `frontend/`: Vue 3 + Vite dashboard; built assets are copied to `src/polybot/ui/dist` at release time.
- `.claude-plugin/`, `.mcp.json`, `skills/`, `commands/`: the Claude Code / Codex plugin and its marketplace entry. `.mcp.json` starts `polybot mcp start` with `MCP_AI_TRADING_MODE=shadow` (or `$POLYBOT_MCP_MODE`) and `MCP_REQUIRE_APPROVAL=true`; keep those defaults. When you add, rename or change the gating of an MCP tool in `src/polybot/mcp/tools.py`, update the skills and `llms.txt` too. Check with `claude plugin validate .` if you have the `claude` CLI.
- `documentation/`: mkdocs site published at https://docs.cryptuon.com/polybot/. `docs/`: older Markdown notes.

## Conventions

- Python 3.11+, type hints on new code, Pydantic models for anything crossing a service boundary.
- Ruff rules are configured in `pyproject.toml`; do not widen the ignore list to make a change pass.
- Safety defaults are part of the API: strategies start in shadow mode, missing/failed lookups mean shadow, and agents (MCP) may never approve trades, change the AI trading mode, or disable shadow mode. Changes to these paths need a test in `tests/unit/services/` or `tests/unit/mcp/`.
- Position `side` values are currently mixed (`YES`/`NO` for live, `BUY`/`SELL` for shadow); check both when touching PnL or exit logic.
- Keep GitHub Actions pinned by commit SHA, as in the existing workflows.
- Add tests for behaviour changes.

## Do not touch

- Strategy performance or "risk level" claims in `README.md` and the docs. Do not add returns, win rates or latency figures without a reproducible backtest or benchmark in the repo.
- `.github/workflows/publish.yml` (PyPI trusted publishing) unless the issue is about releases.
- `uv.lock` and `frontend/package-lock.json` beyond what your change needs.
- Anything that places real orders. Do not run the executor against Polymarket with a funded wallet as part of a change; use shadow mode.

## Picking work

- Look for issues labelled [`agent-ready`](https://github.com/cryptuon/polybot/issues?q=is%3Aissue+is%3Aopen+label%3Aagent-ready): they name the files involved and list "Done when" criteria.
- All open work is on the roadmap board: https://github.com/orgs/cryptuon/projects/1
- Comment on the issue to claim it, keep the PR to one issue, and link it with `Fixes #N`.
- See `CONTRIBUTING.md` for the PR flow and `SECURITY.md` for reporting vulnerabilities (public issues with the `security` label by default; private reporting when a finding must stay private).
