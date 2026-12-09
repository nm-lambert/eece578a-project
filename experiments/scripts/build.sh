#!/usr/bin/env bash
set -eo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
EXPERIMENTS_DIR="$(dirname "$SCRIPT_DIR")"
SVF_DIR="$(dirname "$EXPERIMENTS_DIR")"
BENCHMARKS_DIR="$EXPERIMENTS_DIR/benchmarks"

# Initialize library path variables to avoid unbound variable errors when sourcing setup.sh
export LD_LIBRARY_PATH="${LD_LIBRARY_PATH:-}"
export DYLD_LIBRARY_PATH="${DYLD_LIBRARY_PATH:-}"

echo "[1/3] Building SVF (including svf-exp)..."
# Use nortti to get generic Linux LLVM 22 binary (works on Fedora, Ubuntu, etc.)
cd "$SVF_DIR"
./build.sh nortti
cd "$EXPERIMENTS_DIR"

echo "[2/3] Building code in experiments/instrumentation directory..."
# Source SVF environment to get correct llvm-config in PATH
source "$SVF_DIR/setup.sh" Release
make -C "$EXPERIMENTS_DIR/instrumentation"

if [ ! -d "$BENCHMARKS_DIR/PTABen" ]; then
	echo "PTABen not found locally, fetching benchmark..."
	git clone https://github.com/SVF-tools/Test-Suite.git "$BENCHMARKS_DIR/PTABen"
fi

if [ ! -d "$BENCHMARKS_DIR/llvm-test-suite" ]; then
	echo "llvm-test-suite not found locally, fetching benchmark..."
	git clone https://github.com/llvm/llvm-test-suite.git "$BENCHMARKS_DIR/llvm-test-suite"
fi

echo "[3/3] Building PTABen..."
# Source SVF environment for clang/clang++ in PATH
source "$SVF_DIR/setup.sh" Release
cd "$BENCHMARKS_DIR/PTABen"
./generate_bc.sh
cd "$EXPERIMENTS_DIR"

echo "[4/4] Building llvm-test-suite (Ptrdist and Olden benchmark)s..."
python3 "$SCRIPT_DIR/build_benchmarks.py"

echo "Build complete."
