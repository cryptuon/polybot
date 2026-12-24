# Kalshi demo fixtures

Sanitized Kalshi demo API responses for offline tests of the ccxt prediction venue
(#142). The values are illustrative demo recordings, not live quotes, and contain no
credentials, account identifiers or other account-specific data.

- `kalshi_demo_fetch_markets.json`: a `GET /markets` page (status=open) with two binary
  markets whose YES and NO outcomes quote distinct prices.
- `kalshi_demo_orderbook_<TICKER>.json`: a `GET /markets/{ticker}/orderbook` response per
  market. `yes_dollars` holds YES-side bids, `no_dollars` holds NO-side bids.
