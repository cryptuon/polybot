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
(`src/polybot/core/websocket.py`), which keeps PolyBot's subscription interface and hands the
transport to `polymarket-client`: `ClobMarketStreamManager` for the market channel and
`ClobUserStreamManager` for the user channel. The SDK owns the socket, the subscription state,
the frames it sends and the reconnect loop; the manager owns the desired set, turns the SDK's
typed events back into the CLOB frame dictionaries the services read, and calls their handlers.

| Channel | URL | Opened by | Initial frame |
|---------|-----|-----------|---------------|
| Market | `{ws_base_url}/market` | `ScannerService` via `subscribe_market(token_ids)` | `{"type": "market", "assets_ids": [...], "custom_feature_enabled": false}` |
| User | `{ws_base_url}/user` | `ExecutorService` via `subscribe_user(market_ids)` | `{"type": "user", "auth": {...}, "markets": [...]}` |

`ws_base_url` is the `WS_BASE_URL` setting (`wss://ws-subscriptions-clob.polymarket.com/ws` by
default). The user channel's `auth` block is the L2 payload from `L2Auth.api_key_creds()`, read
again for every connection, so rotated credentials reach the next one.

### What the handlers receive

The manager maps each SDK event back to the CLOB frame the services were written against: the
`condition_id` and `token_id` aliases are dropped, `matched_at`, `updated_at`, `expires_at` and
`order_event_type` come back as `match_time`, `last_update`, `expiration` and `type`, decimals are
strings again and timestamps are the digit strings the wire sends, with `event_type` added and,
on a trade, the wire's own `type`. One wire field cannot be restored: a trade frame carries no
`fee` amount, only `fee_rate_bps`, which is a rate and which the venue marks deprecated. The
executor therefore records a fill with a zero fee and leaves fee reconciliation to the venue's
records; it does not invent an amount from the rate. Fields the SDK's model does not declare are
dropped before the event reaches the manager, so nothing else can be recovered from the typed
event either.

### Reconnection

The SDK's stream object for each channel reconnects on its own. A close, a failed connect or a
dropped send schedules another attempt with a jittered exponential backoff: a random delay below
0.25 seconds on the first attempt, doubling per attempt, capped at 30 seconds. A long outage
therefore means attempts spread further apart rather than a fixed retry interval, and a
successful connection resets the backoff. Nothing is buffered or replayed: frames the server sent
while the socket was down are gone, so a gap in `book`, `price_change` or `trade` events after a
reconnect is expected. Events the SDK cannot parse are dropped and counted.

### What a reconnect restores

The SDK keeps the subscription state of every open handle and rebuilds the initial frame from it
on each new connection, so neither service has to re-send anything:

- **Market channel.** The frame carries every token id currently subscribed, not only the ones
  added since the last connection. Tokens subscribed while the socket was down are in it.
  Tokens removed with `unsubscribe_market` are not: the removal updates the desired set even when
  there is no connection to carry the frame, and the next initial frame leaves them out.
- **User channel.** The frame carries every market condition id subscribed plus a fresh auth
  payload. There is no `unsubscribe_user`, so user market ids only accumulate: once a market is
  subscribed it stays in the set for the life of the manager and is re-sent on every reconnect.

While a connection is up, subscriptions for ids that are new to the set go out as a delta
(`{"operation": "subscribe", "assets_ids": [...], "custom_feature_enabled": false}` on the market
channel, `{"operation": "subscribe", "markets": [...]}` on the user channel) and removed market
tokens as `{"operation": "unsubscribe", "assets_ids": [...]}`. Ids already in the set are not sent
again, so repeated calls are cheap. A change of the market token set replaces the SDK handle: the
new set is subscribed first and the old handle closed afterwards, which sends exactly the
difference and keeps the socket up. The old handle's reader drains what the SDK had already
queued for it before it closes, so a quote sent just before the change is not lost, and the
unsubscribe delta goes out when that handle closes. On the user channel a set that grows gets one
extra handle for the added markets and keeps the handles it has, so a fill is dispatched once and
a repeated call with an unchanged set touches nothing. A handle opened without a market filter
subscribes to every market: the executor opens one when it starts with no open orders or
positions, and its frame has no `markets` key. That handle already matches every event, so while
it is open the added ids are only recorded and no second handle is opened for them; a second one
would dispatch each of their fills twice. Apart from the throwaway handle that opens a dropped
connection for a waiting caller, no two handles the manager holds match the same event.

The scanner drives the market set from its market load: each refresh diffs the token ids it
knows against the new set and calls `subscribe_market` for the additions and
`unsubscribe_market` for the removals, then lets the SDK carry the result across reconnects.

### User stream readiness

`subscribe_user(..., wait_connected=True)` is what the executor uses before it submits an order:
the executor waits for the subscription frame to be sent before placing the order. The SDK
returns from a subscription once the frame has been written to the socket and never waits for a
server acknowledgement, so a fill can still be missed.

- While the stream is up, the call returns as soon as the subscribe frame has been sent.
- After a drop, the subscription opens the connection itself instead of waiting out the backoff,
  so the ids passed to the call are in that connection's initial frame and the call returns as
  soon as it has been sent, usually well under a second.
- The wait is bounded at 10 seconds (`CONNECT_TIMEOUT_S`). A connection that cannot be
  established raises `TransportError`; running out of that bound raises `TimeoutError`; if the
  manager is not running the call raises `RuntimeError`. A caller that has to proceed anyway
  needs to handle those.
- The default `wait_connected=False` does not wait for the frame, but it is not offline either:
  the subscription opens the connection itself, so it can raise `TransportError` before it
  returns. The ids are recorded and go out in that connection's initial frame. A subscription
  the SDK rejects is not recorded, so the next call retries it.
- Only a reconnect reschedules itself. A subscription that cannot connect is not retried in the
  background: the error reaches the caller, and `start()` leaves the manager stopped, so calling
  it again retries. The executor and the scanner start the manager from a task of their own
  (`start_with_retry`) and retry a failed connection there with a backoff that doubles from 1
  second to a 30 second cap, so a venue outage delays the channels instead of stopping the
  service. Any other error from `start()` is logged once and not retried.

### Heartbeat

The SDK runs an application-level `PING` every 10 seconds on both channels and treats the `PONG`
that comes back as liveness. A connection that has not answered for 30 seconds is closed and
reconnects through the loop above.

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
