# Poll Divergence Strategy

The Poll Divergence strategy (`poll_divergence`) trades political markets when a poll estimate from a web search differs from the market price.

## How It Works

1. **Pick political markets** - The strategy reads the market question from the local database and continues only if it contains one of these words: election, president, senate, house, congress, governor, trump, biden, republican, democrat, gop, vote, primary, candidate, poll.
2. **Get a poll estimate**
    - It asks Perplexity for poll data on a topic. A question that names Trump, Biden, the Senate or the House maps to a fixed topic (for example "Trump presidential election polls"). Any other question is sent as it is.
    - The estimate is the first percentage between 0 and 100 in Perplexity's summary.
    - Each market's estimate is cached and used until it is older than `max_poll_age_hours`. At most `max_polls_per_hour` lookups are made per hour.
3. **Compare and trade**
    - The divergence is the poll estimate minus the update's mid price.
    - When it is at least `min_divergence_pct` in size, a higher poll gives a **BUY** at the ask and a lower poll gives a **SELL** at the bid.
    - The size is `order_size` divided by that price. The confidence is `min_confidence + |divergence|`, capped at 0.85.
    - After such a divergence, the market gets no new signal for `signal_cooldown_sec`.

## When It Exits

`should_exit` compares the cached poll estimate with the update's mid price:

- A BUY position exits when the divergence falls below half of `min_divergence_pct`.
- Any other position is treated as a SELL position and exits when the divergence rises above minus half of `min_divergence_pct`.
- When the market has no cached poll estimate, the position exits once it is more than 24 hours old.

The exit check does not look at the age of the cached estimate, so an old estimate can still decide an exit.

## Configuration

Defaults come from `PollDivergenceConfig` in `src/polybot/strategies/poll_divergence.py`. They are set in code: there are no environment variables for them.

| Field | Default | Meaning |
|-------|---------|---------|
| `min_divergence_pct` | `0.05` | Gap between poll and price needed to enter (5 points) |
| `order_size` | `30.0` | Order value; size is `order_size / price` |
| `poll_refresh_interval_sec` | `3600.0` | Not read by the strategy |
| `max_poll_age_hours` | `48.0` | Fetch a new estimate when the cached one is older |
| `signal_cooldown_sec` | `600.0` | Minimum time between signals for one market |
| `max_polls_per_hour` | `10` | Perplexity lookups per hour |
| `min_confidence` | `0.60` | Base confidence of a signal |
| `max_position_size` | `100.0` | Inherited from `StrategyConfig`; not read by this strategy |
| `max_positions` | `10` | Inherited from `StrategyConfig`; not read by this strategy |

## External Services

The strategy needs a [Perplexity](https://www.perplexity.ai/) API key. Each lookup is a paid API call with the `sonar` model.

```bash
PERPLEXITY_API_KEY=your-key
```

Without the key, the client logs a warning, no poll estimates are fetched and the strategy sends no signals.

## Shadow Mode

Run the strategy in shadow mode first, so its signals are recorded without real orders:

```bash
polybot strategy shadow poll_divergence --enable
polybot strategy enable poll_divergence
```

See [Shadow Mode](../shadow-mode.md) for how shadow trades are priced.

In shadow mode the strategy does not see its own positions, so the exit rules above do not run (see Known Limitations).

## Known Limitations

- `should_exit` only runs for positions that were already open when the strategy started. Positions opened later, and all shadow positions, are never checked by the exit rules above, so shadow results show entries only ([#44](https://github.com/cryptuon/polybot/issues/44), part of [#45](https://github.com/cryptuon/polybot/issues/45)).
- A SELL entry is a short sale of a token the account does not hold. Only shadow mode can simulate it ([#10](https://github.com/cryptuon/polybot/issues/10)).
- The scanner sends updates for both the YES and the NO token. The strategy compares the poll estimate, a YES probability, with whichever token's price arrived, so a NO update can produce a false signal and start the cooldown ([#84](https://github.com/cryptuon/polybot/issues/84)).
- `should_exit` checks `position.side == "BUY"`, but live positions are stored with side `"YES"`, so they go through the SELL exit checks ([#10](https://github.com/cryptuon/polybot/issues/10)).
- Reading the first percentage in a text summary is a rough heuristic. It can pick a number that does not belong to the candidate or outcome in the question.
- The values above can only be changed in code. A `config` saved with `PUT /api/strategies/poll_divergence` is stored in the database, but the strategy does not read it.
- Poll estimates are cached in memory. After a restart, open positions exit through the 24-hour rule until new estimates are fetched.
