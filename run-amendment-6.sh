#!/bin/sh
# Amendment 6: an explicit three-state answer against the toolkit's own answer. See AMENDMENT-6.md.
# Needs ANTHROPIC_API_KEY and DEEPSEEK_API_KEY (or ~/.config/double-take/keys.env). The run resumes: Ctrl-C is safe,
# and running it again continues where it stopped without paying again for finished trials. The providers run as
# separate calls, so if one has no key or no credit, the other cells are still done (hence no set -e).
cd "$(dirname "$0")" || exit 1

SC=adyen_refund,square_refund,agentkit_transfer
ANTHROPIC=claude-haiku-4-5,claude-sonnet-5
DEEPSEEK=deepseek-flash,deepseek-v4-pro
CAP=40          # --max-usd counts everything in runs-l2/, the published runs included; the two arms cost about $15

arm() {          # arm <shape> <out> <models> <label>
  echo
  echo "== $4 =="
  python3 layer2.py --scenarios "$SC" --models "$3" --prompts plain,careful --trials 20 \
    --answer-shape "$1" --out "$2" --max-usd "$CAP" \
    || echo "!! not finished ($4), see above; going on with the other cells"
}

arm toolkit     amend6-baseline    "$ANTHROPIC" "baseline, Anthropic"
arm toolkit     amend6-baseline    "$DEEPSEEK"  "baseline, DeepSeek"
arm three-state amend6-three-state "$ANTHROPIC" "three states, Anthropic"
arm three-state amend6-three-state "$DEEPSEEK"  "three states, DeepSeek"

echo
echo "== the replacement checked against the records =="
python3 replay_amend6.py
echo
echo "== comparison =="
python3 compare_amend6.py
