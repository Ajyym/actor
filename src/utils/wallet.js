import { Keypair, Connection, LAMPORTS_PER_SOL } from '@solana/web3.js';
import bs58 from 'bs58';
import config from '../config.js';

let connection = null;
let keypair = null;

export function getConnection() {
  if (!connection) {
    connection = new Connection(config.rpcUrl, {
      commitment: 'confirmed',
      wsEndpoint: config.wssUrl,
    });
  }
  return connection;
}

export function getKeypair() {
  if (!keypair) {
    if (!config.privateKey) {
      throw new Error('PRIVATE_KEY not set in .env');
    }
    keypair = Keypair.fromSecretKey(bs58.decode(config.privateKey));
  }
  return keypair;
}

export async function getSOLBalance() {
  const conn = getConnection();
  const kp = getKeypair();
  const balance = await conn.getBalance(kp.publicKey);
  return balance / LAMPORTS_PER_SOL;
}

export async function logWalletInfo() {
  const kp = getKeypair();
  const balance = await getSOLBalance();
  console.log(`Wallet: ${kp.publicKey.toBase58()}`);
  console.log(`Balance: ${balance.toFixed(4)} SOL`);
  return { publicKey: kp.publicKey.toBase58(), balance };
}
