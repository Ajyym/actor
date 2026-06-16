const COLORS = {
  reset: '\x1b[0m',
  red: '\x1b[31m',
  green: '\x1b[32m',
  yellow: '\x1b[33m',
  blue: '\x1b[34m',
  magenta: '\x1b[35m',
  cyan: '\x1b[36m',
  gray: '\x1b[90m',
};

function timestamp() {
  return new Date().toISOString().replace('T', ' ').slice(0, 19);
}

const logger = {
  info: (msg, ...args) => console.log(`${COLORS.gray}[${timestamp()}]${COLORS.reset} ${COLORS.blue}INFO${COLORS.reset}  ${msg}`, ...args),
  success: (msg, ...args) => console.log(`${COLORS.gray}[${timestamp()}]${COLORS.reset} ${COLORS.green}OK${COLORS.reset}    ${msg}`, ...args),
  warn: (msg, ...args) => console.log(`${COLORS.gray}[${timestamp()}]${COLORS.reset} ${COLORS.yellow}WARN${COLORS.reset}  ${msg}`, ...args),
  error: (msg, ...args) => console.log(`${COLORS.gray}[${timestamp()}]${COLORS.reset} ${COLORS.red}ERROR${COLORS.reset} ${msg}`, ...args),
  snipe: (msg, ...args) => console.log(`${COLORS.gray}[${timestamp()}]${COLORS.reset} ${COLORS.magenta}SNIPE${COLORS.reset} ${msg}`, ...args),
  trade: (msg, ...args) => console.log(`${COLORS.gray}[${timestamp()}]${COLORS.reset} ${COLORS.cyan}TRADE${COLORS.reset} ${msg}`, ...args),
};

export default logger;
