import axios from 'axios';
import { VersionedTransaction } from '@solana/web3.js';
import config from '../config.js';
import { getConnection, getKeypair } from '../utils/wallet.js';
import logger from '../utils/logger.js';

export async function getQuote(inputMint, outputMint, amountLamports) {
  const params = {
    inputMint,
    outputMint,
    amount: amountLamports.toString(),
    slippageBps: config.slippageBps,
    onlyDirectRoutes: false,
  };

  const { data } = await axios.get(`${config.jupiterApiUrl}/quote`, { params });
  return data;
}

export async function getSwapTransaction(quoteResponse) {
  const kp = getKeypair();

  const { data } = await axios.post(`${config.jupiterApiUrl}/swap`, {
    quoteResponse,
    userPublicKey: kp.publicKey.toBase58(),
    wrapAndUnwrapSol: true,
    dynamicComputeUnitLimit: true,
    prioritizationFeeLamports: config.priorityFeeMicroLamports,
  });

  return data;
}

export async function executeSwap(inputMint, outputMint, amountLamports) {
  const conn = getConnection();
  const kp = getKeypair();

  logger.trade(`Getting quote: ${inputMint.slice(0, 8)}... -> ${outputMint.slice(0, 8)}... (${amountLamports} lamports)`);

  const quote = await getQuote(inputMint, outputMint, amountLamports);

  if (!quote || !quote.routePlan?.length) {
    throw new Error('No route found for swap');
  }

  const inAmount = parseInt(quote.inAmount);
  const outAmount = parseInt(quote.outAmount);
  const priceImpact = parseFloat(quote.priceImpactPct || '0');

  logger.trade(`Quote: in=${inAmount} out=${outAmount} impact=${priceImpact.toFixed(2)}%`);

  if (priceImpact > 10) {
    throw new Error(`Price impact too high: ${priceImpact.toFixed(2)}%`);
  }

  const swapData = await getSwapTransaction(quote);
  const swapTransactionBuf = Buffer.from(swapData.swapTransaction, 'base64');
  const transaction = VersionedTransaction.deserialize(swapTransactionBuf);

  transaction.sign([kp]);

  const rawTransaction = transaction.serialize();
  const txid = await conn.sendRawTransaction(rawTransaction, {
    skipPreflight: true,
    maxRetries: 3,
  });

  logger.trade(`Tx sent: ${txid}`);

  const confirmation = await conn.confirmTransaction(txid, 'confirmed');

  if (confirmation.value.err) {
    throw new Error(`Transaction failed: ${JSON.stringify(confirmation.value.err)}`);
  }

  logger.success(`Swap confirmed: https://solscan.io/tx/${txid}`);

  return { txid, inAmount, outAmount, priceImpact };
}

export async function buyToken(tokenMint, solAmount) {
  const amountLamports = Math.floor(solAmount * config.LAMPORTS_PER_SOL);
  return executeSwap(config.SOL_MINT, tokenMint, amountLamports);
}

export async function sellToken(tokenMint, tokenAmount) {
  return executeSwap(tokenMint, config.SOL_MINT, tokenAmount);
}
