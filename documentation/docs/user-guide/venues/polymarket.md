# Polymarket

Polymarket is the primary venue supported by PolyBot. It's the largest crypto-native prediction market, built on the Polygon blockchain.

!!! warning "Live trading blocked on CLOB V2 migration"
    Polymarket moved to CLOB V2 on 28 April 2026 (new order struct and EIP-712 domain, pUSD
    collateral) and archived `py-clob-client`, which PolyBot still uses for order placement.
    Market data and shadow (paper) trading work; live orders will not until PolyBot migrates to
    the official `polymarket-client` SDK. See the
    [Polymarket changelog](https://docs.polymarket.com/changelog) and the PolyBot issue tracker.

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
on that quantity; the position closes only when no shares remain. Explicit fee amounts are deducted
when supplied. The executor does not interpret `fee_rate_bps` as a cash fee or infer a missing fee
amount from it; actual fee reconciliation remains necessary when that amount is absent.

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
| Blockchain | Polygon (MATIC) |
| Settlement | pUSD (USDC-backed, since CLOB V2) |
| Regulation | Offshore (not US-regulated) |
| Volume | $3+ billion monthly |

## Setup

### 1. Create a Polymarket Account

1. Visit [polymarket.com](https://polymarket.com)
2. Connect your Ethereum wallet
3. Deposit USDC to your Polymarket proxy wallet

### 2. Get Your Credentials

```bash
# Your wallet private key (keep secret!)
POLYMARKET_PRIVATE_KEY=your_private_key_without_0x

# Your proxy address (shown in Polymarket profile)
POLYMARKET_PROXY_ADDRESS=0x...
```

### 3. Generate API Credentials

```bash
# Auto-generate L2 API credentials
polybot auth --derive
```

This will output:
```
API Key: ...
Secret: ...
Passphrase: ...
```

Add these to your `.env`:
```bash
POLYMARKET_API_KEY=...
POLYMARKET_API_SECRET=...
POLYMARKET_API_PASSPHRASE=...
```

## Configuration

```bash
# Signature type (most users use 2)
# 0=EOA, 1=POLY_PROXY, 2=GNOSIS_SAFE
POLYMARKET_SIGNATURE_TYPE=2
```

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

1. **Start with testnet** - Practice before using real funds
2. **Use shadow mode** - Test strategies without real trades
3. **Monitor positions** - Check the dashboard regularly
4. **Understand settlement** - Know how markets resolve
5. **Check liquidity** - Ensure sufficient volume before trading

## Troubleshooting

### "Invalid signature" errors

- Verify `POLYMARKET_SIGNATURE_TYPE` matches your wallet type
- Regenerate API credentials with `polybot auth --derive`

### "Insufficient balance" errors

- Check your USDC balance on Polymarket
- Ensure funds are in your proxy wallet, not main wallet

### Orders not filling

- Check if market has sufficient liquidity
- Verify your price is competitive
- Review order book depth
