#!/usr/bin/env bash
# Live verification of AERE against a local Ollama server. Run it on your own machine.
#
#   scripts/verify-ollama.sh [MODEL]          # default MODEL: qwen2.5:1.5b
#
# What it does, in order (stops at the first failure):
#   1. checks that ollama and aere are installed and the Ollama server answers
#   2. pulls MODEL if it is not present (asks first: it downloads about 1 GB)
#   3. runs the opt-in live test (tests/test_live.py) against Ollama's /v1 endpoint
#   4. runs the failure-triage dataset against the model
#   5. applies the failure-triage quality gate and writes reports/ollama-<model>/
#
# Nothing leaves your machine: Ollama is local, and AERE is limited to localhost here.
# Exit code: 0 when the live test passes and the run completes. The gate verdict is
# printed, not enforced: a small local model failing the gate is a result, not an error.
set -euo pipefail

MODEL="${1:-qwen2.5:1.5b}"
BASE_URL="${OLLAMA_BASE_URL:-http://localhost:11434}"
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
SAFE_MODEL="${MODEL//[:\/]/-}"
OUT="$ROOT/reports/ollama-$SAFE_MODEL"
export AERE_DATABASE_URL="${AERE_DATABASE_URL:-sqlite:///$ROOT/.aere/ollama-verify.db}"
export AERE_ALLOWED_HOSTS="localhost,127.0.0.1"

say() { printf '\n== %s\n' "$*"; }
die() { printf 'verify-ollama: %s\n' "$*" >&2; exit 2; }

say "1/5 Tools and Ollama server"
command -v ollama >/dev/null || die "ollama is not installed. See https://ollama.com/download"
command -v aere >/dev/null || die "aere is not installed. Run: pip install -e '.[dev]'"
curl -fsS "$BASE_URL/api/version" || die "no Ollama server at $BASE_URL. Start it with: ollama serve"
echo

say "2/5 Model $MODEL"
if ! ollama list | awk 'NR>1 {print $1}' | grep -qx "$MODEL"; then
  read -r -p "Model $MODEL is not present. Pull it now? [y/N] " answer
  [[ "$answer" =~ ^[Yy]$ ]] || die "model not pulled; nothing else was run"
  ollama pull "$MODEL"
fi
ollama show "$MODEL" | sed -n '1,12p'

say "3/5 Live adapter test (tests/test_live.py)"
AERE_RUN_LIVE_TESTS=1 AERE_LIVE_MODEL="$MODEL" AERE_LIVE_BASE_URL="$BASE_URL/v1" \
  python -m pytest -m live -q "$ROOT/tests/test_live.py"

say "4/5 Failure-triage run"
mkdir -p "$OUT" "$ROOT/.aere"
aere dataset import "$ROOT/examples/failure-triage/dataset.yaml" >/dev/null
RUN_JSON="$OUT/run.json"
aere run --dataset failure-triage \
  --provider-config "$ROOT/examples/failure-triage/ollama.example.yaml" \
  --model "$MODEL" --base-url "$BASE_URL/v1" \
  --concurrency 1 --timeout 180 --max-attempts 2 \
  --label "system=ollama" --label "model=$MODEL" --label "host=$(uname -sm | tr ' ' '-')" \
  -q --json > "$RUN_JSON"
RUN_ID="$(python -c 'import json,sys;print(json.load(open(sys.argv[1]))["run"]["id"])' "$RUN_JSON")"

say "5/5 Gate and reports"
set +e
aere gate --run "$RUN_ID" --policy "$ROOT/examples/failure-triage/policy.yaml" \
  --markdown "$OUT/report.md" --json-out "$OUT/gate.json"
GATE=$?
set -e
python - "$RUN_JSON" "$GATE" <<'PY'
import json, sys
run = json.load(open(sys.argv[1]))
m, c = run["metrics"], run["metrics"].get("classification") or {}
verdict = {0: "PASS", 1: "FAIL", 3: "ERROR"}.get(int(sys.argv[2]), sys.argv[2])
print(f"cases {m['total']}  errors {m['errored']}  p50 {m['latency_ms_p50']} ms  p95 {m['latency_ms_p95']} ms")
print(f"tokens in/out {m['input_tokens']}/{m['output_tokens']}  cost: local, no API spend")
if c:
    f1 = c["macro_f1"]
    print(f"accuracy {c['accuracy']:.3f}  macro F1 {f1 if f1 is None else round(f1, 3)}  invalid outputs {c['invalid_outputs']}")
print(f"gate: {verdict}")
PY
echo "Reports: $OUT"
