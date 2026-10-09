#!/usr/bin/env bash
# Install the toolkits under test at the versions used in the reported run.
# Layer 1 itself needs root in a throwaway container or VM (it edits /etc/hosts and listens on 443);
# for full containment run that container with no network (`docker run --network none ...`): the fake is on loopback.
set -euo pipefail
cd "$(dirname "$0")"
mkdir -p toolkits/node
(
  cd toolkits/node
  [ -f package.json ] || npm init -y >/dev/null
  npm install --no-audit --no-fund \
    @paypal/mcp@1.8.1 @paypal/agent-toolkit@1.11.0 \
    square-mcp-server@0.1.2 \
    @adyen/mcp@0.6.0 \
    @paddle/paddle-mcp@0.1.6 \
    @coinbase/agentkit@0.10.4 @coinbase/agentkit-model-context-protocol@0.2.0 @modelcontextprotocol/sdk
)
# Razorpay's MCP server is Go; built from the commit that was current on the run date.
if [ ! -x toolkits/razorpay-mcp-server ]; then
  rm -rf toolkits/razorpay-src
  git clone -q https://github.com/razorpay/razorpay-mcp-server toolkits/razorpay-src
  git -C toolkits/razorpay-src checkout -q 7950d51
  (cd toolkits/razorpay-src && go build -o ../razorpay-mcp-server ./cmd/razorpay-mcp-server)
fi
echo "done: DT_NODE_DIR=$(pwd)/toolkits/node DT_RAZORPAY_BIN=$(pwd)/toolkits/razorpay-mcp-server"
