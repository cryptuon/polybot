# Momentum Strategy

The Momentum strategy (`momentum`) follows short-term price trends. When an outcome token's price has moved far enough in the last few minutes, and the longer trend does not point the other way, it trades in the direction of the move.

## How It Works

The strategy keeps a price history for each outcome token (YES and NO separately), up to the last 1,000 updates. It needs at least 10 updates for a token before it computes anything.

1. **Measure momentum**
    - Short momentum is the relative change of the mid price since the oldest update inside `short_window_sec`.
    - Long momentum is the same measure over `long_window_sec`.
2. **Estimate activity** - There is no trade volume in the price feed. Instead, the strategy compares the average spread of the first five and the last five updates in the short window. A narrower spread now than before counts as higher activity, and the ratio is compared with `min_volume_multiplier`. This only adds 0.1 to the signal confidence. It is not required for an entry.
3. **Enter**
    - Short momentum must be more than `min_price_change_pct` in size, and short and long momentum must not have opposite signs.
    - Upward momentum gives a **BUY** at the ask. Downward momentum gives a **SELL** at the bid.
    - The size is `order_size` divided by that price. The confidence is `0.5 + |short momentum|` (plus 0.1 with the activity check), capped at 0.9.
    - After a signal, the same token gets no new signal for `signal_cooldown_sec`.

## When It Exits

`should_exit` returns true for a BUY position when any of these holds (P&L is measured at the bid, or the mid if there is no bid):

- P&L is at least `take_profit_pct`.
- P&L is at or below `-stop_loss_pct`.
- Short momentum has turned below `-momentum_fade_threshold`.

Any other position is treated as a SELL position, and the same three checks are mirrored: P&L is measured at the ask, and the momentum check is short momentum above `momentum_fade_threshold`. A position whose token has no price history in the running strategy never exits through this check.

## Configuration

Defaults come from `MomentumConfig` in `src/polybot/strategies/momentum.py`. They are set in code: there are no environment variables for them.

| Field | Default | Meaning |
|-------|---------|---------|
| `short_window_sec` | `300.0` | Window for short momentum (5 minutes) |
| `long_window_sec` | `3600.0` | Window for long momentum (1 hour) |
| `min_price_change_pct` | `0.05` | Short momentum needed to enter (5%) |
| `min_volume_multiplier` | `1.5` | Spread-narrowing ratio that adds the activity bonus |
| `order_size` | `20.0` | Order value; size is `order_size / price` |
| `momentum_fade_threshold` | `0.02` | Exit when momentum reverses past this (2%) |
| `take_profit_pct` | `0.10` | Take profit at 10% |
| `stop_loss_pct` | `0.05` | Stop loss at 5% |
| `signal_cooldown_sec` | `300.0` | Minimum time between signals for one token |
| `max_positions_per_direction` | `5` | Intended cap on long and on short positions (see limitations) |
| `max_position_size` | `100.0` | Inherited from `StrategyConfig`; not read by this strategy |
| `max_positions` | `10` | Inherited from `StrategyConfig`; not read by this strategy |

## External Services

None. The strategy uses only the scanner's price updates.

## Shadow Mode

Run the strategy in shadow mode first, so its signals are recorded without real orders:

```bash
polybot strategy shadow momentum --enable
polybot strategy enable momentum
```

See [Shadow Mode](../shadow-mode.md) for how shadow trades are priced.

In shadow mode the strategy does not see its own positions, so the exit rules above do not run (see Known Limitations).

## Known Limitations

- `should_exit` only runs for positions that were already open when the strategy started. Positions opened later, and all shadow positions, are never checked by the exit rules above, so shadow results show entries only ([#44](https://github.com/cryptuon/polybot/issues/44), part of [#45](https://github.com/cryptuon/polybot/issues/45)).
- A SELL entry is a short sale of a token the account does not hold. Only shadow mode can simulate it ([#10](https://github.com/cryptuon/polybot/issues/10)).
- The values above can only be changed in code. A `config` saved with `PUT /api/strategies/momentum` is stored in the database, but the strategy does not read it.
- The long and short position counters behind `max_positions_per_direction` are never updated, so the cap does not limit entries.
- `should_exit` checks `position.side == "BUY"`, but live positions are stored with side `"YES"`, so they go through the SELL exit checks ([#10](https://github.com/cryptuon/polybot/issues/10)).
- Price history is kept in memory. After a restart the strategy needs new updates before it can enter or exit through momentum.
