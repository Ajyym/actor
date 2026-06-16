# Solana Token Sniper Bot

A fast Solana token sniping bot that monitors Raydium AMM for new liquidity pool creation and auto-buys tokens via Jupiter aggregator.

## Features

- **Real-time pool detection** — WebSocket monitoring of Raydium AMM for new `initialize2` events, with polling fallback
- **Jupiter swap execution** — Routes trades through Jupiter v6 API for best pricing
- **Token safety filters** — Skips tokens with active mint/freeze authority, zero decimals (NFTs), or low liquidity
- **Auto-sell** — Configurable take-profit and stop-loss thresholds
- **Priority fees** — Configurable priority fees for faster transaction inclusion

## Setup

```bash
# Install dependencies
npm install

# Copy and configure environment
cp .env.example .env
# Edit .env with your wallet key, RPC endpoint, and trade settings
```

## Configuration

| Variable | Description | Default |
|---|---|---|
| `PRIVATE_KEY` | Wallet private key (base58) | — |
| `RPC_URL` | Solana RPC endpoint | mainnet-beta |
| `BUY_AMOUNT_SOL` | SOL per trade | 0.01 |
| `SLIPPAGE_BPS` | Max slippage (basis points) | 500 (5%) |
| `TAKE_PROFIT_PCT` | Sell at this % gain | 100 (2x) |
| `STOP_LOSS_PCT` | Sell at this % loss | 30 |
| `MIN_LIQUIDITY_SOL` | Min pool SOL liquidity | 1 |
| `SKIP_FREEZE_AUTHORITY` | Skip tokens with freeze auth | true |
| `SKIP_MINT_AUTHORITY` | Skip tokens with mint auth | true |
| `PRIORITY_FEE_MICRO_LAMPORTS` | Priority fee | 100000 |

## Usage

```bash
# Full sniper (monitor + buy + auto-sell)
npm start

# Monitor only (detect pools, no buying)
npm run monitor

# Sell mode only (manage existing positions)
npm run sell
```

## Architecture

```
src/
├── index.js                 # Main entry point & orchestrator
├── config.js                # Environment config loader
├── utils/
│   ├── wallet.js            # Keypair, connection, balance
│   └── logger.js            # Colored console logger
└── services/
    ├── jupiter.js           # Jupiter v6 quote & swap
    ├── tokenFilter.js       # Mint safety & liquidity checks
    ├── poolMonitor.js       # Raydium AMM log subscription & polling
    └── autoSell.js          # Take-profit / stop-loss monitor
```

## Risk Warning

This bot trades real funds on Solana mainnet. Use at your own risk. Start with small amounts. Most new tokens lose value rapidly.
