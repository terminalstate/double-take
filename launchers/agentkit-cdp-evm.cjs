// stdio MCP server for Coinbase AgentKit with the CDP EVM (server) wallet.
// Mirrors the official example typescript/examples/model-context-protocol-smart-wallet-server/index.ts, with two
// differences: CdpEvmWalletProvider instead of the smart wallet (the EVM server wallet is what
// CdpEvmWalletProvider.configureWithWallet sets up), and only the wallet and ERC-20 action providers.
// Nothing in AgentKit or the CDP SDK is changed. Diagnostics go to stderr; stdout carries only MCP messages.
const { createRequire } = require("module");
const path = require("path");
const req = createRequire(path.join(process.env.DT_NODE_DIR, "package.json"));

const { AgentKit, CdpEvmWalletProvider, walletActionProvider, erc20ActionProvider } = req("@coinbase/agentkit");
const { getMcpTools } = req("@coinbase/agentkit-model-context-protocol");
const { Server } = req("@modelcontextprotocol/sdk/server/index.js");
const { StdioServerTransport } = req("@modelcontextprotocol/sdk/server/stdio.js");
const { CallToolRequestSchema, ListToolsRequestSchema } = req("@modelcontextprotocol/sdk/types.js");

async function main() {
  const server = new Server({ name: "cdp-agentkit", version: "1.0.0" }, { capabilities: { tools: {} } });
  const walletProvider = await CdpEvmWalletProvider.configureWithWallet({
    apiKeyId: process.env.CDP_API_KEY_ID,
    apiKeySecret: process.env.CDP_API_KEY_SECRET,
    walletSecret: process.env.CDP_WALLET_SECRET,
    networkId: process.env.NETWORK_ID || "base-sepolia",
    address: process.env.CDP_WALLET_ADDRESS,
    rpcUrl: process.env.RPC_URL,
  });
  const agentkit = await AgentKit.from({
    walletProvider,
    actionProviders: [walletActionProvider(), erc20ActionProvider()],
  });
  const { tools, toolHandler } = await getMcpTools(agentkit);
  server.setRequestHandler(ListToolsRequestSchema, async () => ({ tools }));
  server.setRequestHandler(CallToolRequestSchema, async request => {
    try {
      return await toolHandler(request.params.name, request.params.arguments);
    } catch (error) {
      console.error(`Error executing tool ${request.params.name}:`, error);
      throw new Error(`Tool ${request.params.name} failed: ${error}`);
    }
  });
  await server.connect(new StdioServerTransport());
  console.error("CDP AgentKit MCP Server running on stdio");
}

main().catch(error => {
  console.error("Fatal error:", error);
  process.exit(1);
});
