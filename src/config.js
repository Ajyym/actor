import 'dotenv/config';

const config = {
  rpcUrl: process.env.RPC_URL || 'https://api.mainnet-beta.solana.com',
  wssUrl: process.env.WSS_URL || 'wss://api.mainnet-beta.solana.com',
  privateKey: process.env.PRIVATE_KEY || '',

  buyAmountSol: parseFloat(process.env.BUY_AMOUNT_SOL || '0.01'),
  slippageBps: parseInt(process.env.SLIPPAGE_BPS || '500', 10),
  priorityFeeMicroLamports: parseInt(process.env.PRIORITY_FEE_MICRO_LAMPORTS || '100000', 10),

  takeProfitPct: parseFloat(process.env.TAKE_PROFIT_PCT || '100'),
  stopLossPct: parseFloat(process.env.STOP_LOSS_PCT || '30'),

  minLiquiditySol: parseFloat(process.env.MIN_LIQUIDITY_SOL || '1'),
  skipFreezeAuthority: process.env.SKIP_FREEZE_AUTHORITY !== 'false',
  skipMintAuthority: process.env.SKIP_MINT_AUTHORITY !== 'false',

  raydiumAmmProgram: process.env.RAYDIUM_AMM_PROGRAM || '675kPX9MHTjS2zt1qfr1NYHuzeLXfQM9H24wFSUt1Mp8',
  jupiterApiUrl: process.env.JUPITER_API_URL || 'https://quote-api.jup.ag/v6',

  SOL_MINT: 'So11111111111111111111111111111111111111112',
  LAMPORTS_PER_SOL: 1_000_000_000,
};

export default config;
