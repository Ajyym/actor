import { PublicKey } from '@solana/web3.js';
import { getAccount, getAssociatedTokenAddress } from '@solana/spl-token';
import { getConnection, getKeypair } from '../utils/wallet.js';
import { sellToken, getQuote } from './jupiter.js';
import config from '../config.js';
import logger from '../utils/logger.js';

const activePositions = new Map();

export function trackPosition(tokenMint, buyPriceLamports, tokenAmount) {
  activePositions.set(tokenMint, {
    buyPriceLamports,
    tokenAmount,
    entryTime: Date.now(),
  });
  logger.info(`Tracking position: ${tokenMint.slice(0, 8)}... | amount=${tokenAmount} | cost=${buyPriceLamports}`);
}

export function getPositions() {
  return new Map(activePositions);
}

export async function getTokenBalance(tokenMint) {
  const conn = getConnection();
  const kp = getKeypair();

  try {
    const ata = await getAssociatedTokenAddress(new PublicKey(tokenMint), kp.publicKey);
    const account = await getAccount(conn, ata);
    return Number(account.amount);
  } catch {
    return 0;
  }
}

async function checkAndSell(tokenMint) {
  const position = activePositions.get(tokenMint);
  if (!position) return;

  try {
    const currentBalance = await getTokenBalance(tokenMint);
    if (currentBalance <= 0) {
      logger.info(`No balance for ${tokenMint.slice(0, 8)}..., removing position`);
      activePositions.delete(tokenMint);
      return;
    }

    const quote = await getQuote(tokenMint, config.SOL_MINT, currentBalance);
    const currentValueLamports = parseInt(quote.outAmount);
    const pnlPct = ((currentValueLamports - position.buyPriceLamports) / position.buyPriceLamports) * 100;

    if (pnlPct >= config.takeProfitPct) {
      logger.trade(`TAKE PROFIT on ${tokenMint.slice(0, 8)}... | PnL: +${pnlPct.toFixed(1)}%`);
      const result = await sellToken(tokenMint, currentBalance);
      activePositions.delete(tokenMint);
      logger.success(`Sold! tx: ${result.txid}`);
      return;
    }

    if (pnlPct <= -config.stopLossPct) {
      logger.trade(`STOP LOSS on ${tokenMint.slice(0, 8)}... | PnL: ${pnlPct.toFixed(1)}%`);
      const result = await sellToken(tokenMint, currentBalance);
      activePositions.delete(tokenMint);
      logger.success(`Sold! tx: ${result.txid}`);
      return;
    }

    logger.info(`${tokenMint.slice(0, 8)}... PnL: ${pnlPct >= 0 ? '+' : ''}${pnlPct.toFixed(1)}%`);
  } catch (err) {
    logger.error(`Auto-sell check failed for ${tokenMint.slice(0, 8)}...: ${err.message}`);
  }
}

export function startAutoSell(intervalMs = 10000) {
  logger.info(`Auto-sell monitor started (TP: +${config.takeProfitPct}% / SL: -${config.stopLossPct}%)`);

  const interval = setInterval(async () => {
    for (const tokenMint of activePositions.keys()) {
      await checkAndSell(tokenMint);
    }
  }, intervalMs);

  return () => {
    clearInterval(interval);
    logger.info('Auto-sell monitor stopped');
  };
}
