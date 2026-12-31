# Polymarket

Polymarket is the primary venue supported by PolyBot. It's the largest crypto-native prediction market, built on the Polygon blockchain.

!!! warning "Live trading is blocked"
    Use public market data and shadow (paper) trading without a wallet. PolyBot still uses
    the archived `py-clob-client` for live orders. The [CLOB V2 migration](https://github.com/cryptuon/polybot/issues/8)
    to `polymarket-client` is pending. Before release, a maintainer must also verify the
    live order path with a dedicated wallet.

## Execution updates

With wallet credentials configured, the executor subscribes to user updates for markets with open
orders or positions. Before submitting an order it waits for the subscription frame to be sent,
including during reconnects. If the stream is unavailable, submission fails locally. Sending the
frame does not guarantee server acceptance. Read-only startup does not subscribe to the user channel.

Position accounting applies **confirmed** trade executions. Earlier settlement states (`MATCHED`,
`MINED`, `RETRYING`) and failed trades do not change positions. Consequently, order matched quantity
can advance before a confirmed fill appears in the position. Maker executions use each owned order's
matched quantity and price, not the counterparty's aggregate trade size.

A partial sell reduces the position and risk exposure by the sold quantity. Realized PnL accumulates
on that quantity; the position closes only when no shares remain. The user-channel trade frame
carries no fee amount, only `fee_rate_bps`, which is a rate the venue marks deprecated, so a fill
is recorded with a zero fee and the executor does not infer one from that rate. Actual fee
reconciliation against the venue's records remains necessary.

Trade identities include the venue trade ID and owned order ID. The trade and resulting position
are saved in one transaction, so duplicate notifications do not apply the fill again. Completed or
cancelled orders remain in storage for strategy attribution on delayed trade updates. A cancellation
can still receive a higher cumulative matched quantity without reopening the order.

This does not resolve the SDK migration above. Reconnect subscriptions do not replay missed fills;
REST recovery and provisional-fill accounting are not implemented by this change.

## Overview

| Feature | Details |
|---------|---------|
| Type | Crypto prediction market |
| Blockchain | Polygon mainnet (chain ID `137`) |
| Collateral | [pUSD (Polymarket USD)](https://docs.polymarket.com/polymarket-101) |
| Regulation | Offshore (not US-regulated) |
| Volume | $3+ billion monthly |

## Setup

Copy `.env.example` to `.env` and keep the defaults below for public data and shadow trading.
No account, deposit or API credentials are required. Strategies start in shadow mode.

```dotenv
POLYMARKET_PRIVATE_KEY=
POLYMARKET_SIGNATURE_TYPE=2
POLYMARKET_PROXY_ADDRESS=
POLYMARKET_API_KEY=
POLYMARKET_API_SECRET=
POLYMARKET_API_PASSPHRASE=
```

### Wallet and funder

PolyBot currently targets the international CLOB at `https://clob.polymarket.com`
on Polygon. Polymarket US uses a separate API. The wallet options below may change
with the [authenticated client migration](https://github.com/cryptuon/polybot/issues/149).

The **signer** authorizes requests. The **funder** holds the pUSD collateral and outcome
tokens. Choose the signature type that matches the account holding the funds.

| `POLYMARKET_SIGNATURE_TYPE` | Wallet | `POLYMARKET_PROXY_ADDRESS` |
| --- | --- | --- |
| `0` | Externally owned account (EOA) | Leave blank. The signer holds the funds. |
| `1` | `POLY_PROXY` | Proxy wallet address (`0x` prefix) |
| `2` (default) | `GNOSIS_SAFE` | Safe address (`0x` prefix) |

Polymarket also defines [deposit wallets](https://docs.polymarket.com/trading/place-orders)
(`3`, `POLY_1271`). The current PolyBot client does not support them.

### API credentials

`POLYMARKET_PRIVATE_KEY` is the signer's private key (without the `0x` prefix).
Keep it and all API credentials out of version control. For an authenticated client,
use the API key, secret and passphrase for the same signer. Supply all three together
or leave all three blank.

If a private key is configured and the API key is blank, the executor calls
`create_or_derive_api_key()` at startup. It keeps the resulting L2 credentials in
memory for the client and user WebSocket channel. It does not write them to `.env`.
Configuring credentials does not enable live trading.

## API Endpoints

PolyBot uses these Polymarket APIs:

| API | Purpose |
|-----|---------|
| CLOB | Order placement, positions |
| Gamma | Market data, events |
| Data | Historical data, trades |
| WebSocket | Real-time price updates |

## Rate Limits

Polymarket has rate limits per 10-second window:

| Endpoint | Limit |
|----------|-------|
| CLOB General | 9,000 |
| CLOB Order POST | 3,500 |
| CLOB Order DELETE | 3,000 |
| Gamma General | 4,000 |
| Data API | 1,000 |

PolyBot automatically manages rate limiting.

## Market Types

Polymarket offers:

- **Binary markets** - YES/NO outcomes
- **Multi-outcome** - Multiple possible outcomes
- **Scalar markets** - Numeric ranges

Most strategies focus on binary markets.

## Order Types

Supported order types:

- **Limit orders** - Specify price
- **Market orders** - Fill at best available
- **GTC** - Good till cancelled
- **FOK** - Fill or kill

## Fees

- **Maker fee**: 0% (provide liquidity)
- **Taker fee**: ~1% (take liquidity)
- **Gas fees**: Minimal on Polygon

## Best Practices

1. **Use shadow mode** - Test strategies without real trades
2. **Monitor positions** - Check the dashboard regularly
3. **Understand settlement** - Know how markets resolve
4. **Check liquidity** - Ensure sufficient volume before trading

## Troubleshooting

### "Invalid signature" errors

- Match the signature type and funder to the [wallet table](#wallet-and-funder).
- Check that the L2 credentials belong to the signer. Changing credentials cannot
  resolve an incompatible order signature from the archived SDK.

### "Insufficient balance" errors

- For buys, check the available **pUSD** balance on the funder. For type `0` this is
  the signer. For types `1` and `2`, check the proxy or Safe in `POLYMARKET_PROXY_ADDRESS`.
- For sells, check the available shares of the outcome token in that same wallet.

### Orders not filling

- Check if market has sufficient liquidity
- Verify your price is competitive
- Review order book depth
