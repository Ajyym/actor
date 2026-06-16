import { PublicKey } from '@solana/web3.js';
import { getConnection } from '../utils/wallet.js';
import config from '../config.js';
import logger from '../utils/logger.js';

const RAYDIUM_AMM = new PublicKey(config.raydiumAmmProgram);

const RAYDIUM_INIT_LOG_PREFIX = 'initialize2';

export function startPoolMonitor(onNewPool) {
  const conn = getConnection();

  logger.info(`Monitoring Raydium AMM: ${RAYDIUM_AMM.toBase58()}`);
  logger.info('Listening for new liquidity pool creation...');

  const subscriptionId = conn.onLogs(
    RAYDIUM_AMM,
    async (logInfo) => {
      try {
        if (logInfo.err) return;

        const isInit = logInfo.logs.some(
          (log) => log.includes(RAYDIUM_INIT_LOG_PREFIX) || log.includes('InitializeInstruction2')
        );

        if (!isInit) return;

        const signature = logInfo.signature;
        logger.snipe(`New pool detected! tx: ${signature}`);

        const txDetail = await conn.getParsedTransaction(signature, {
          maxSupportedTransactionVersion: 0,
          commitment: 'confirmed',
        });

        if (!txDetail || !txDetail.meta) {
          logger.warn('Could not fetch pool creation tx details');
          return;
        }

        const poolInfo = extractPoolInfo(txDetail);
        if (!poolInfo) {
          logger.warn('Could not extract pool info from tx');
          return;
        }

        logger.snipe(
          `Pool: ${poolInfo.baseMint.slice(0, 8)}... / ${poolInfo.quoteMint.slice(0, 8)}... | AMM: ${poolInfo.ammId.slice(0, 8)}...`
        );

        onNewPool(poolInfo, signature);
      } catch (err) {
        logger.error(`Error processing pool log: ${err.message}`);
      }
    },
    'confirmed'
  );

  logger.success('Pool monitor started');

  return () => {
    conn.removeOnLogsListener(subscriptionId);
    logger.info('Pool monitor stopped');
  };
}

function extractPoolInfo(txDetail) {
  const accounts = txDetail.transaction.message.accountKeys.map((k) =>
    typeof k === 'string' ? k : k.pubkey?.toBase58?.() || k.pubkey || k.toString()
  );

  const innerInstructions = txDetail.meta?.innerInstructions || [];
  const instructions = txDetail.transaction.message.instructions || [];

  const raydiumIx = instructions.find((ix) => {
    const programId = typeof ix.programId === 'string' ? ix.programId : ix.programId?.toBase58?.() || ix.programId?.toString();
    return programId === config.raydiumAmmProgram;
  });

  if (!raydiumIx) return null;

  const ixAccounts = raydiumIx.accounts?.map((a) =>
    typeof a === 'string' ? a : a.toBase58?.() || a.toString()
  ) || [];

  if (ixAccounts.length < 20) return null;

  return {
    ammId: ixAccounts[4],
    ammAuthority: ixAccounts[5],
    ammOpenOrders: ixAccounts[6],
    lpMint: ixAccounts[7],
    baseMint: ixAccounts[8],
    quoteMint: ixAccounts[9],
    baseVault: ixAccounts[10],
    quoteVault: ixAccounts[11],
    marketId: ixAccounts[16],
    marketProgramId: ixAccounts[15],
    signature: txDetail.transaction.signatures?.[0],
  };
}

export async function pollNewTokens(onNewToken, intervalMs = 5000) {
  const conn = getConnection();
  const seenSignatures = new Set();

  logger.info(`Polling Raydium AMM every ${intervalMs / 1000}s for new pools...`);

  const poll = async () => {
    try {
      const signatures = await conn.getSignaturesForAddress(RAYDIUM_AMM, { limit: 10 }, 'confirmed');

      for (const sigInfo of signatures) {
        if (seenSignatures.has(sigInfo.signature)) continue;
        seenSignatures.add(sigInfo.signature);

        if (seenSignatures.size > 1000) {
          const entries = [...seenSignatures];
          entries.slice(0, 500).forEach((s) => seenSignatures.delete(s));
        }

        const tx = await conn.getParsedTransaction(sigInfo.signature, {
          maxSupportedTransactionVersion: 0,
          commitment: 'confirmed',
        });

        if (!tx) continue;

        const isInit = tx.meta?.logMessages?.some(
          (log) => log.includes(RAYDIUM_INIT_LOG_PREFIX) || log.includes('InitializeInstruction2')
        );

        if (!isInit) continue;

        const poolInfo = extractPoolInfo(tx);
        if (poolInfo) {
          logger.snipe(`[Poll] New pool: ${poolInfo.baseMint.slice(0, 8)}...`);
          onNewToken(poolInfo, sigInfo.signature);
        }
      }
    } catch (err) {
      logger.error(`Poll error: ${err.message}`);
    }
  };

  await poll();
  const interval = setInterval(poll, intervalMs);

  return () => {
    clearInterval(interval);
    logger.info('Polling stopped');
  };
}
