# Architecture

PolyBot uses a multi-service architecture with NNG (nanomsg-next-gen) for high-performance internal communication.

## System Overview

```
┌─────────────────────────────────────────────────────────────────┐
│                         Frontend (Vue.js)                        │
│                    http://localhost:5173 (dev)                   │
│                    http://localhost:8000/ui (prod)               │
└─────────────────────────────────────────────────────────────────┘
                                │
                                │ HTTP/WebSocket
                                ▼
┌─────────────────────────────────────────────────────────────────┐
│                      API Service (FastAPI)                       │
│                    http://localhost:8000                         │
│              NNG PUB: ipc:///tmp/polybot/api.pub                │
│              NNG SUB: ipc:///tmp/polybot/events.pub             │
└─────────────────────────────────────────────────────────────────┘
            │                    │                    │
            │ NNG REQ/REP        │ NNG PUB/SUB       │
            ▼                    ▼                    ▼
┌───────────────────┐  ┌───────────────────┐  ┌───────────────────┐
│   Scanner Service │  │  Executor Service │  │  Analytics Service│
│                   │  │                   │  │                   │
│ - Market polling  │  │ - Order execution │  │ - DuckDB queries  │
│ - Price tracking  │  │ - Position mgmt   │  │ - Performance     │
│ - WebSocket feed  │  │ - Risk checks     │  │ - Correlations    │
└───────────────────┘  └───────────────────┘  └───────────────────┘
            │                    │                    │
            │ NNG PUB/SUB        │ NNG PUSH/PULL     │
            ▼                    ▼                    ▼
┌─────────────────────────────────────────────────────────────────┐
│                     Strategy Services (multiple)                 │
│                                                                  │
│  ┌──────────┐ ┌──────────┐ ┌──────────┐ ┌──────────┐           │
│  │ Arbitrage│ │ Stat Arb │ │ AI Model │ │ Spread   │  ...      │
│  │ Strategy │ │ Strategy │ │ Strategy │ │ Farm     │           │
│  └──────────┘ └──────────┘ └──────────┘ └──────────┘           │
└─────────────────────────────────────────────────────────────────┘
```

## Services

### Scanner Service

**Responsibility**: Fetch and distribute market data.

- Polls Polymarket APIs for market information
- Maintains price snapshots in DuckDB
- Publishes price updates via NNG PUB/SUB
- Bridges WebSocket feeds for real-time data

### Executor Service

**Responsibility**: Execute trades and manage positions.

- Receives signals from strategies via NNG PUSH/PULL
- Performs risk checks before execution
- Submits orders to venue APIs
- Tracks order status and fills
- Manages position lifecycle

### Analytics Service

**Responsibility**: Performance tracking and analysis.

- Computes market correlations
- Calculates performance metrics
- Maintains historical data in DuckDB
- Provides analytics API

### API Service

**Responsibility**: External interface for dashboard and clients.

- REST API for CRUD operations
- WebSocket for real-time updates
- Bridges NNG messages to WebSocket clients
- Serves bundled Vue.js dashboard

### Strategy Services

**Responsibility**: Generate trading signals.

- Subscribe to price updates
- Implement trading logic
- Generate signals when opportunities found
- Track strategy-specific state

## Communication

### NNG Patterns

| Pattern | Address | Purpose |
|---------|---------|---------|
| PUB/SUB | `ipc:///tmp/polybot/prices.pub` | Price updates |
| PUB/SUB | `ipc:///tmp/polybot/events.pub` | System events |
| REQ/REP | `ipc:///tmp/polybot/state.req` | State queries |
| PUSH/PULL | `ipc:///tmp/polybot/signals.push` | Trading signals |

### Message Format

All messages are msgpack-serialized Python dictionaries:

```python
# Price Update
{
    "type": "price",
    "market_id": "0x...",
    "token_id": "12345",
    "bid": 0.45,
    "ask": 0.46,
    "mid": 0.455,
    "timestamp": 1703001234567
}

# Trading Signal
{
    "type": "signal",
    "strategy": "arbitrage",
    "market_id": "0x...",
    "action": "BUY",
    "token_id": "12345",
    "price": 0.45,
    "size": 100.0,
    "reason": "Arbitrage opportunity",
    "confidence": 0.95
}

# System Event
{
    "type": "event",
    "source": "executor",
    "event_type": "order_filled",
    "data": {"order_id": "...", "fill_price": 0.45},
    "timestamp": 1703001234567
}
```

## WebSocket Streams

Two services hold a long-lived WebSocket connection to Polymarket: the scanner on the market
channel and the executor on the user channel. Both go through `WebSocketManager`
(`src/polybot/core/websocket.py`), which owns the connection, the subscription set and the
reconnect loop. PolyBot talks to the CLOB WebSocket endpoint directly with the `websockets`
client; there is no SDK stream object in between, so the behaviour below is the manager's own.

| Channel | URL | Opened by | Initial frame |
|---------|-----|-----------|---------------|
| Market | `{ws_base_url}/market` | `ScannerService` via `subscribe_market(token_ids)` | `{"type": "market", "assets_ids": [...]}` |
| User | `{ws_base_url}/user` | `ExecutorService` via `subscribe_user(market_ids)` | `{"type": "user", "markets": [...], "auth": {...}}` |

`ws_base_url` is the `WS_BASE_URL` setting (`wss://ws-subscriptions-clob.polymarket.com/ws` by
default). The user channel's `auth` block is the L2 payload from `L2Auth.ws_auth_payload()`.

### Reconnection

Each channel has one `_listen` loop. When the socket closes, the loop logs
`<channel> connection closed, reconnecting...`, drops the connection from `_connections`, and
tries again after 1 second. Any other exception (DNS failure, refused connect, a failing
send) logs `<channel> error: ...` and retries after 5 seconds. The delay is the same on every
attempt rather than a growing backoff, so a long outage means one attempt every 5 seconds per
channel. Nothing is buffered or replayed: frames the server sent while the socket was down are
gone, so a gap in `book`, `price_change` or `trade` events after a reconnect is expected.

### What a reconnect restores

A new connection is not opened with an empty subscription. Once the handshake completes, the
manager rebuilds the initial frame from the subscription set it kept in memory while
disconnected, so neither service has to re-send anything:

- **Market channel.** The frame carries every token id currently in the set, not only the ones
  added since the last connection. Tokens subscribed while the socket was down are in it.
  Tokens removed with `unsubscribe_market` are not: the removal updates the set even when there
  is no connection to carry the frame, and the next initial frame leaves them out. A token
  unsubscribed while connected is likewise absent from every later frame.
- **User channel.** The frame carries every market condition id in the set plus a fresh auth
  payload. There is no `unsubscribe_user`, so user market ids only accumulate: once a market is
  subscribed it stays in the set for the life of the manager and is re-sent on every reconnect.

While a connection is up, subscriptions for ids that are new to the set go out as a delta
(`{"assets_ids": [...], "operation": "subscribe"}` on the market channel,
`{"markets": [...], "operation": "subscribe"}` on the user channel). Ids already in the set are
not sent again, so repeated calls are cheap. The initial frame is built after the handshake and
under the same lock as dynamic subscriptions, which means a subscription made while the
handshake is still in flight lands in that first frame instead of being lost.

The scanner drives the market set from its market load: each refresh diffs the token ids it
knows against the new set and calls `subscribe_market` for the additions and
`unsubscribe_market` for the removals, then lets the manager carry the result across reconnects.

### User stream readiness

`subscribe_user(..., wait_connected=True)` is what the executor uses before it submits an order:
the executor waits for the subscription frame to be sent before placing the order. `_connect`
sets `_user_ready` after `send()` returns and never waits for a server acknowledgement, so a fill
can still be missed.

- While the stream is up, the call returns as soon as the subscribe frame has been sent.
- After a drop, it waits for the next successful connect and returns once that connection's
  initial frame has been sent; the ids passed to the call are already in that frame. With the
  1-second retry that is roughly a second, not a fixed sleep.
- The wait is bounded at 10 seconds. If the stream is still down the call raises `TimeoutError`;
  if the manager is not running it raises `RuntimeError`; if the connection disappeared between
  the wait and the check it raises `ConnectionError`. A caller that has to proceed anyway needs
  to handle those.
- The default `wait_connected=False` returns immediately even when nothing is connected: the ids
  are recorded and go out with the next initial frame.

### Heartbeat

The user channel sends an application-level `PING` every 10 seconds on the live connection and
ignores the `PONG` that comes back. The heartbeat task belongs to one connection and is
cancelled when that connection ends, so it restarts with the next one. The market channel has
no application-level heartbeat and relies on the `websockets` client's own protocol ping.

## Data Flow

### Market Data Flow

```
Polymarket APIs → Scanner → NNG PUB → Strategies
                    │                      │
                    ▼                      ▼
                 DuckDB              Trading Signals
              (price_history)              │
                                          ▼
                                    Executor → Polymarket
```

### Order Flow

```
Strategy → Signal → Executor → Risk Check → Order → CLOB API
                                   │           │
                                   ▼           ▼
                               Reject      SQLite
                                          (orders)
                                              │
                                              ▼
                                      Status Updates
                                              │
                                              ▼
                                    NNG PUB (events)
```

## Databases

### SQLite (Operational)

Path: `./data/polybot.db`

Tables:
- `markets` - Market definitions
- `orders` - Order records
- `positions` - Position tracking
- `trades` - Executed trades
- `strategy_configs` - Strategy settings
- `wallets` - Tracked whale wallets

### DuckDB (Analytics)

Path: `./data/analytics.duckdb`

Tables:
- `price_history` - Time-series prices
- `trade_history` - Historical trades
- `strategy_stats` - Performance metrics
- `market_correlations` - Correlation matrix

### Strategy Logs DuckDB

Path: `./data/strategy_logs.duckdb`

Tables:
- `strategy_runs` - Run sessions
- `strategy_logs` - Detailed logs

## Authentication

### L1 (Wallet)

Used for:
- API key derivation
- Order signing (EIP-712)

### L2 (API)

Used for:
- CLOB API requests
- Order submission
- Position queries

## Rate Limiting

PolyBot implements token bucket rate limiting:

| Endpoint | Limit (per 10s) |
|----------|-----------------|
| CLOB General | 9,000 |
| CLOB Orders | 3,500 |
| Gamma API | 4,000 |
| Data API | 1,000 |

## Error Handling

- **Retry**: Exponential backoff for transient errors
- **Circuit breaker**: Stops after repeated failures
- **Dead letter**: Unprocessable signals logged

## Graceful Shutdown

On SIGTERM/SIGINT:

1. Stop accepting new signals
2. Complete in-flight operations
3. Close NNG sockets
4. Persist state
5. Exit cleanly
