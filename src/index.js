import config from './config.js';
import logger from './utils/logger.js';
import { logWalletInfo, getSOLBalance } from './utils/wallet.js';
import { buyToken } from './services/jupiter.js';
import { checkTokenSafety, checkPoolLiquidity } from './services/tokenFilter.js';
import { startPoolMonitor, pollNewTokens } from './services/poolMonitor.js';
import { trackPosition, startAutoSell, getPositions } from './services/autoSell.js';

const snipedTokens = new Set();

async function handleNewPool(poolInfo, signature) {
  const tokenMint =
    poolInfo.quoteMint === config.SOL_MINT ? poolInfo.baseMint : poolInfo.quoteMint;

  if (tokenMint === config.SOL_MINT) {
    logger.warn('Both sides are SOL, skipping');
    return;
  }

  if (snipedTokens.has(tokenMint)) {
    logger.info(`Already sniped ${tokenMint.slice(0, 8)}..., skipping`);
    return;
  }

  logger.snipe(`New token detected: ${tokenMint}`);

  const balance = await getSOLBalance();
  if (balance < config.buyAmountSol + 0.01) {
    logger.error(`Insufficient SOL balance: ${balance.toFixed(4)} SOL`);
    return;
  }

  const safety = await checkTokenSafety(tokenMint);
  if (!safety.safe) {
    logger.warn(`Skipping unsafe token: ${tokenMint.slice(0, 8)}...`);
    return;
  }

  const liquidity = await checkPoolLiquidity({
    quoteVault: poolInfo.quoteVault,
  });
  if (!liquidity.pass) {
    logger.warn(`Skipping low-liquidity pool`);
    return;
  }

  snipedTokens.add(tokenMint);

  try {
    logger.snipe(`BUYING ${config.buyAmountSol} SOL worth of ${tokenMint.slice(0, 8)}...`);
    const result = await buyToken(tokenMint, config.buyAmountSol);

    trackPosition(tokenMint, result.inAmount, result.outAmount);

    logger.success(`Sniped ${tokenMint.slice(0, 8)}... | tx: ${result.txid}`);
  } catch (err) {
    logger.error(`Failed to snipe ${tokenMint.slice(0, 8)}...: ${err.message}`);
    snipedTokens.delete(tokenMint);
  }
}

async function main() {
  console.log('');
  console.log('==============================================');
  console.log('       SOLANA TOKEN SNIPER BOT');
  console.log('==============================================');
  console.log('');

  if (!config.privateKey) {
    logger.error('PRIVATE_KEY is not set. Copy .env.example to .env and configure it.');
    process.exit(1);
  }

  const mode = process.argv.includes('--mode')
    ? process.argv[process.argv.indexOf('--mode') + 1]
    : 'snipe';

  logger.info(`Mode: ${mode}`);
  logger.info(`Buy amount: ${config.buyAmountSol} SOL`);
  logger.info(`Slippage: ${config.slippageBps / 100}%`);
  logger.info(`Take profit: +${config.takeProfitPct}% | Stop loss: -${config.stopLossPct}%`);
  console.log('');

  await logWalletInfo();
  console.log('');

  const cleanups = [];

  if (mode === 'snipe' || mode === 'monitor') {
    let stopMonitor;
    try {
      stopMonitor = startPoolMonitor(handleNewPool);
    } catch {
      logger.warn('WebSocket monitoring failed, falling back to polling...');
      stopMonitor = await pollNewTokens(handleNewPool, 3000);
    }
    cleanups.push(stopMonitor);
  }

  if (mode === 'snipe' || mode === 'sell') {
    const stopAutoSell = startAutoSell(10000);
    cleanups.push(stopAutoSell);
  }

  if (mode === 'monitor') {
    logger.info('Monitor-only mode: will detect but not buy tokens');
  }

  const shutdown = () => {
    logger.info('Shutting down...');
    cleanups.forEach((fn) => fn());

    const positions = getPositions();
    if (positions.size > 0) {
      console.log('');
      logger.info(`Open positions (${positions.size}):`);
      for (const [mint, pos] of positions) {
        logger.info(`  ${mint.slice(0, 12)}... | cost: ${pos.buyPriceLamports} lamports`);
      }
    }

    process.exit(0);
  };

  process.on('SIGINT', shutdown);
  process.on('SIGTERM', shutdown);

  logger.success('Bot is running. Press Ctrl+C to stop.');
}

main().catch((err) => {
  logger.error(`Fatal error: ${err.message}`);
  console.error(err);
  process.exit(1);
});
