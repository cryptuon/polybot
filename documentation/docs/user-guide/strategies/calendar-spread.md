# Calendar Spread Strategy

The Calendar Spread strategy (`calendar_spread`) looks for pairs of markets whose prices must keep a fixed order, such as the same event with two deadlines. When the order is broken by more than a threshold, it buys the market that is too cheap.

For example, "BTC above $100k by March" can never be more likely than "BTC above $100k by June". If March trades at 0.20 and June at 0.15, June is underpriced.

## How It Works

The strategy works only with YES-token prices. Updates for NO tokens are ignored. At start it loads the questions of up to 500 active markets from the local database.

1. **Find candidate pairs**
    - From the current market's question it takes key terms: bitcoin or btc, trump, election, month names and four-digit years.
    - Other markets whose questions contain at least two of those terms are candidates. Only the first three candidates are considered, and they are the same three on every update, so a market gets at most three pairs per run.
    - Each pair is analysed once while the strategy runs. The `max_analyses_per_hour` limit is checked before each batch of up to three analyses, so it can be exceeded by two.
2. **Analyse the relationship** - Perplexity is asked how the two markets relate. A pair is kept when Perplexity calls the markets related with a confidence of at least `min_relationship_confidence`. The answer gives a relationship type and a price constraint between the market whose update started the analysis (A) and the candidate (B). Only the constraints `A <= B` and `A >= B` are traded.
3. **Trade a broken constraint**
    - Only pairs of type `CALENDAR` or `IMPLIES` are traded, and both markets need a YES price.
    - With the constraint `A <= B`, a price of A above B plus `min_spread` gives a **BUY** of B at its ask.
    - With `A >= B`, a price of A below B minus `min_spread` gives a **BUY** of A at its ask.
    - The size is `order_size` divided by the ask. The confidence is the relationship confidence times 0.8.
    - After a signal, the market whose update triggered it gets no new signal for `signal_cooldown_sec`. The cooldown is not on the market bought, so the same leg can be bought again when the other market's next update arrives.

The strategy only buys the underpriced leg. It does not sell the other market.

## When It Exits

`should_exit` always returns false. The strategy never closes its positions; they are held until the markets resolve or are closed by hand.

## Configuration

Defaults come from `CalendarSpreadConfig` in `src/polybot/strategies/calendar_spread.py`. They are set in code: there are no environment variables for them.

| Field | Default | Meaning |
|-------|---------|---------|
| `min_spread` | `0.03` | How far the constraint must be broken before a trade |
| `order_size` | `25.0` | Order value; size is `order_size / ask` |
| `relationship_cache_hours` | `24.0` | Not read by the strategy |
| `max_pairs_to_analyze` | `100` | Not read by the strategy |
| `signal_cooldown_sec` | `300.0` | Minimum time between signals for one market |
| `max_analyses_per_hour` | `20` | Perplexity pair analyses per hour |
| `min_relationship_confidence` | `0.75` | Confidence a pair needs to be kept and traded |
| `max_position_size` | `100.0` | Inherited from `StrategyConfig`; not read by this strategy |
| `max_positions` | `10` | Inherited from `StrategyConfig`; not read by this strategy |

## External Services

The strategy needs a [Perplexity](https://www.perplexity.ai/) API key to analyse pairs. Each analysis is a paid API call with the `sonar` model.

```bash
PERPLEXITY_API_KEY=your-key
```

Without the key, the client logs a warning, no pairs are found and the strategy sends no signals.

## Shadow Mode

Run the strategy in shadow mode first, so its signals are recorded without real orders:

```bash
polybot strategy shadow calendar_spread --enable
polybot strategy enable calendar_spread
```

See [Shadow Mode](../shadow-mode.md) for how shadow trades are priced.

In shadow mode the strategy does not see its own positions, so the exit rules above do not run (see Known Limitations).

## Known Limitations

- `should_exit` only runs for positions that were already open when the strategy started. Positions opened later, and all shadow positions, are never checked by the exit rules above, so shadow results show entries only ([#44](https://github.com/cryptuon/polybot/issues/44), part of [#45](https://github.com/cryptuon/polybot/issues/45)).
- There is no exit rule, so every position stays open until resolution.
- Candidates come from plain substring matching on a few words (bitcoin or btc, trump, election, month names, years). Unrelated markets that share a month and a year become candidates, and related markets without two shared terms are never paired.
- Pairs are kept in memory and are lost on restart. A pair is not analysed again in the same run, even if the first analysis failed.
- The values above can only be changed in code. A `config` saved with `PUT /api/strategies/calendar_spread` is stored in the database, but the strategy does not read it.
