#!/usr/bin/env bash
set -eo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
EXPERIMENTS_DIR="$(dirname "$SCRIPT_DIR")"
SVF_DIR="$(dirname "$EXPERIMENTS_DIR")"

# Initialize library path variables to avoid unbound variable errors when sourcing setup.sh
export LD_LIBRARY_PATH="${LD_LIBRARY_PATH:-}"
export DYLD_LIBRARY_PATH="${DYLD_LIBRARY_PATH:-}"

# Source SVF environment for llvm-config, svf-exp, etc.
source "$SVF_DIR/setup.sh" Release

echo "[1/2] Running llvm-test-suite and PTABen experiments..."
python3 "$SCRIPT_DIR/run_experiments.py"

if [[ -f "$SCRIPT_DIR/analyze_and_plot.py" ]]; then
    echo "[2/2] Generating analysis summaries and plots..."
    python3 "$SCRIPT_DIR/analyze_and_plot.py"
fi

echo "Experiments complete. Outputs written to results/"
