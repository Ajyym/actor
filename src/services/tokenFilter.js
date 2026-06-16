import { PublicKey } from '@solana/web3.js';
import { getMint } from '@solana/spl-token';
import { getConnection } from '../utils/wallet.js';
import config from '../config.js';
import logger from '../utils/logger.js';

export async function checkTokenSafety(mintAddress) {
  const conn = getConnection();
  const reasons = [];

  try {
    const mintPubkey = new PublicKey(mintAddress);
    const mintInfo = await getMint(conn, mintPubkey);

    if (config.skipFreezeAuthority && mintInfo.freezeAuthority) {
      reasons.push(`freeze authority active: ${mintInfo.freezeAuthority.toBase58()}`);
    }

    if (config.skipMintAuthority && mintInfo.mintAuthority) {
      reasons.push(`mint authority active: ${mintInfo.mintAuthority.toBase58()}`);
    }

    if (mintInfo.decimals === 0) {
      reasons.push('zero decimals (likely NFT)');
    }
  } catch (err) {
    reasons.push(`failed to fetch mint info: ${err.message}`);
  }

  const safe = reasons.length === 0;
  if (!safe) {
    logger.warn(`Token ${mintAddress.slice(0, 8)}... failed safety: ${reasons.join(', ')}`);
  }
  return { safe, reasons };
}

export async function checkPoolLiquidity(poolKeys) {
  const conn = getConnection();

  try {
    const solVaultBalance = await conn.getBalance(new PublicKey(poolKeys.quoteVault));
    const liquiditySol = solVaultBalance / config.LAMPORTS_PER_SOL;

    if (liquiditySol < config.minLiquiditySol) {
      logger.warn(`Pool liquidity too low: ${liquiditySol.toFixed(4)} SOL (min: ${config.minLiquiditySol})`);
      return { pass: false, liquiditySol };
    }

    logger.info(`Pool liquidity: ${liquiditySol.toFixed(4)} SOL`);
    return { pass: true, liquiditySol };
  } catch (err) {
    logger.error(`Failed to check liquidity: ${err.message}`);
    return { pass: false, liquiditySol: 0 };
  }
}
