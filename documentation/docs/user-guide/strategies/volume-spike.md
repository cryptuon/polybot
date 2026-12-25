# Volume Spike Strategy

The Volume Spike strategy (`volume_spike`) trades against sharp moves. When an outcome token's price jumps within a few minutes while its spread is much tighter than usual, the strategy expects the move to partly reverse and trades the other way.

## How It Works

The strategy keeps a history of mid prices and spreads for each outcome token (YES and NO separately), up to the last 500 updates. It needs at least 20 updates for a token before it looks for spikes.

1. **Build a baseline** - From updates older than `spike_window_sec` but inside `lookback_window_sec`, it computes the average price, its standard deviation and the average spread. At least 10 such updates are needed.
2. **Detect a spike**
    - At least 5 updates must fall inside the last `spike_window_sec`.
    - The current mid must have moved by at least `price_spike_threshold` from the first of them.
    - The current spread must be at most `1 / spread_spike_multiplier` of the baseline spread (half of it with the default). There is no trade volume in the price feed, so a tight spread stands in for heavy activity.
3. **Trade the reversion**
    - An upward spike gives a **SELL** at the bid. A downward spike gives a **BUY** at the ask.
    - The size is `order_size` divided by that price. The confidence is `0.5 + the size of the move`, capped at 0.8.
    - After a detected spike, the same token gets no new signal for `signal_cooldown_sec`, even if no signal was sent because the bid or ask was missing.

## When It Exits

`should_exit` returns true when any of these holds:

- The position is older than `max_hold_hours`.
- P&L is at least `reversion_target_pct × price_spike_threshold` (4% with the defaults). The target is a fraction of the threshold, not of the actual spike.
- P&L is at or below `-stop_loss_pct`.

P&L is measured at the bid for a BUY position. Any other position is treated as a SELL position and measured at the ask. Either price falls back to the mid when it is missing.

## Configuration

Defaults come from `VolumeSpikeConfig` in `src/polybot/strategies/volume_spike.py`. They are set in code: there are no environment variables for them.

| Field | Default | Meaning |
|-------|---------|---------|
| `price_spike_threshold` | `0.08` | Move inside the spike window that counts as a spike (8%) |
| `spread_spike_multiplier` | `2.0` | The spread must be this many times tighter than the baseline |
| `lookback_window_sec` | `3600.0` | Baseline window (1 hour) |
| `spike_window_sec` | `300.0` | Spike window (5 minutes) |
| `order_size` | `25.0` | Order value; size is `order_size / price` |
| `reversion_target_pct` | `0.5` | Take profit at this fraction of `price_spike_threshold` |
| `stop_loss_pct` | `0.08` | Stop loss at 8% |
| `max_hold_hours` | `4.0` | Maximum hold time |
| `signal_cooldown_sec` | `600.0` | Minimum time between signals for one token |
| `max_positions` | `5` | Intended cap on open positions (see limitations) |
| `max_position_size` | `100.0` | Inherited from `StrategyConfig`; not read by this strategy |

## External Services

None. The strategy uses only the scanner's price updates.

## Shadow Mode

Run the strategy in shadow mode first, so its signals are recorded without real orders:

```bash
polybot strategy shadow volume_spike --enable
polybot strategy enable volume_spike
```

See [Shadow Mode](../shadow-mode.md) for how shadow trades are priced.

In shadow mode the strategy does not see its own positions, so the exit rules above do not run (see Known Limitations).

## Known Limitations

- `should_exit` only runs for positions that were already open when the strategy started. Positions opened later, and all shadow positions, are never checked by the exit rules above, so shadow results show entries only ([#44](https://github.com/cryptuon/polybot/issues/44), part of [#45](https://github.com/cryptuon/polybot/issues/45)).
- A SELL entry is a short sale of a token the account does not hold. Only shadow mode can simulate it ([#10](https://github.com/cryptuon/polybot/issues/10)).
- The values above can only be changed in code. A `config` saved with `PUT /api/strategies/volume_spike` is stored in the database, but the strategy does not read it.
- The open-position counter behind `max_positions` is never updated, so the cap does not limit entries.
- The hold time compares a naive UTC `opened_at` with the update's timestamp, so on a host not set to UTC the `max_hold_hours` exit fires early or late ([#19](https://github.com/cryptuon/polybot/issues/19)).
- `should_exit` checks `position.side == "BUY"`, but live positions are stored with side `"YES"`, so they go through the SELL exit checks ([#10](https://github.com/cryptuon/polybot/issues/10)).
- Price history is kept in memory. After a restart the strategy needs at least 20 new updates per token before it can enter again.
