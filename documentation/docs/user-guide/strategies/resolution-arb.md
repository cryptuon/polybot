# Resolution Arbitrage Strategy

The Resolution Arbitrage strategy (`resolution_arb`) looks for markets whose event has already happened, according to a web search, while the winning token still trades well below $1. It buys that token and holds it until the price catches up.

## How It Works

1. **Filter markets**
    - The market is read from the local database. If it has an end date, the strategy skips it when that date has passed or is more than `max_hours_to_resolution` away. A market without an end date is not filtered here.
    - The update's mid price must be at most `1 - min_edge`. The update can be for either token, so one of the two usually passes.
    - These filters only decide whether a new check is started. While a market's last check is newer than `check_interval_sec`, signals come from the cached result and only the ask test in step 3 applies.
2. **Check the event**
    - The strategy asks Perplexity, in the background, whether the event in the market question has happened. The answer is cached per market: resolved or not, the outcome (YES, NO or unknown), a confidence and a short piece of evidence.
    - Each market is checked at most once per `check_interval_sec`. At most `max_checks_per_hour` checks are made per hour. When that limit is reached, the strategy sends no signals until the hour is over.
3. **Buy the winning token**
    - A signal needs a cached result that is resolved with a confidence of at least `min_resolution_confidence`.
    - Only the token that pays out is bought: the YES token for a YES outcome, the NO token for a NO outcome. Updates for the other token are ignored.
    - The ask must be below `1 - min_edge`. The signal is a **BUY** at the ask, sized `order_size` divided by the ask, with a confidence of the check's confidence capped at `min_signal_confidence`.

## When It Exits

`should_exit` returns true when the bid is above 0.98, which means the market price has caught up. There is no stop loss and no time limit.

## Configuration

Defaults come from `ResolutionArbConfig` in `src/polybot/strategies/resolution_arb.py`. They are set in code: there are no environment variables for them.

| Field | Default | Meaning |
|-------|---------|---------|
| `min_edge` | `0.10` | The price must be at most `1 - min_edge` (0.90) |
| `min_resolution_confidence` | `0.85` | Confidence the check needs before a signal |
| `min_signal_confidence` | `0.80` | Upper limit of the signal confidence |
| `order_size` | `50.0` | Order value; size is `order_size / ask` |
| `check_interval_sec` | `300.0` | Minimum time between checks of one market |
| `max_checks_per_hour` | `50` | Perplexity checks per hour |
| `cache_duration_sec` | `600.0` | Not read by the strategy |
| `min_volume_24h` | `1000.0` | Not read by the strategy |
| `max_hours_to_resolution` | `168.0` | Skip markets ending later than this (7 days) |
| `max_position_size` | `100.0` | Inherited from `StrategyConfig`; not read by this strategy |
| `max_positions` | `10` | Inherited from `StrategyConfig`; not read by this strategy |

## External Services

The strategy needs a [Perplexity](https://www.perplexity.ai/) API key. Each check is a paid API call with the `sonar` model.

```bash
PERPLEXITY_API_KEY=your-key
```

Without the key, the client logs a warning, every check comes back as not resolved and the strategy sends no signals.

## Shadow Mode

Run the strategy in shadow mode first, so its signals are recorded without real orders:

```bash
polybot strategy shadow resolution_arb --enable
polybot strategy enable resolution_arb
```

See [Shadow Mode](../shadow-mode.md) for how shadow trades are priced.

In shadow mode the strategy does not see its own positions, so the exit rules above do not run (see Known Limitations).

## Known Limitations

- `should_exit` only runs for positions that were already open when the strategy started. Positions opened later, and all shadow positions, are never checked by the exit rules above, so shadow results show entries only ([#44](https://github.com/cryptuon/polybot/issues/44), part of [#45](https://github.com/cryptuon/polybot/issues/45)).
- Whether an event "has happened" comes from a news search, not from the market's own resolution. Polymarket resolves through UMA, where proposals can be disputed and settlement can take days. The strategy cannot see the proposal or dispute state ([#106](https://github.com/cryptuon/polybot/issues/106)).
- A position stays open until the bid passes 0.98. If the search was wrong or the market resolves the other way, nothing in the strategy closes it.
- The values above can only be changed in code. A `config` saved with `PUT /api/strategies/resolution_arb` is stored in the database, but the strategy does not read it.
- Check results are cached in memory and are lost on restart.
