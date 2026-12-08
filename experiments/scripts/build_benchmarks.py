"""
Compile Ptrdist and Olden benchmarks to -O0, -O3, tagged -O3 bitcode,
and runtime-instrumented binaries, recording -O3 compile-time overhead.

For each benchmark:
1. Compile C sources to -O0 binary (baseline correctness)
2. Compile each source to -O3 -emit-llvm bitcode
3. Link bitcodes with llvm-link
4. Compile -O3 native binary (baseline performance)
5. Run opt -passes=exp-tag on linked BC (attach !exp_site metadata)
6. Run opt -passes=exp-instr on tagged BC (insert runtime tracking calls)
7. Link instrumented BC with exp_runtime.o -> instrumented binary

Outputs CSV with paths to all artifacts and compile-time measurements.
"""

import csv
import glob
import os
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from benchmarks_config import (
    BUILD_DIR,
    INSTR_PLUGIN,
    INSTR_RUNTIME_OBJ,
    LLVM_SUITE_DIR,
    LLVM_TEST_SUITE_BENCHMARKS,
)


def run_cmd(cmd, cwd=None):
    """Run command, return elapsed time in microseconds. Exit on failure."""
    t0 = time.perf_counter_ns()
    proc = subprocess.run(cmd, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    t1 = time.perf_counter_ns()
    if proc.returncode != 0:
        print(f"Command failed ({proc.returncode}): {' '.join(cmd)}", file=sys.stderr)
        if proc.stdout:
            print(proc.stdout, file=sys.stderr)
        if proc.stderr:
            print(proc.stderr, file=sys.stderr)
        sys.exit(1)
    return (t1 - t0) / 1000.0  # microseconds


def build_benchmark(b):
    """Build all variants for a single benchmark configuration."""
    src_dir = os.path.join(LLVM_SUITE_DIR, b["rel_dir"])
    sources = sorted(glob.glob(os.path.join(src_dir, "*.c")))
    if not sources:
        raise RuntimeError(f"No C sources in {src_dir}")

    out_dir = os.path.join(BUILD_DIR, "benchmarks", b["suite"], b["name"])
    os.makedirs(out_dir, exist_ok=True)

    cflags = b["cflags"] + ["-I" + src_dir]
    ldflags = b["ldflags"]

    # Compile -O0 binary (unoptimized baseline for correctness)
    o0_bin = os.path.join(out_dir, f"{b['name']}.O0")
    o0_time_us = run_cmd(["clang", "-O0", *cflags, *sources, *ldflags, "-o", o0_bin])

    # Compile each source to -O3 bitcode
    bc_files = []
    o3_bc_compile_us = 0.0
    for src in sources:
        base = os.path.splitext(os.path.basename(src))[0]
        bc_path = os.path.join(out_dir, f"{base}.O3.bc")
        o3_bc_compile_us += run_cmd(
            ["clang", "-O3", "-emit-llvm", "-c", *cflags, src, "-o", bc_path]
        )
        bc_files.append(bc_path)

    # Link bitcodes into whole-program bitcode
    linked_bc = os.path.join(out_dir, f"{b['name']}.O3.bc")
    link_us = run_cmd(["llvm-link", *bc_files, "-o", linked_bc])

    # Compile -O3 native binary (optimized baseline for performance)
    o3_bin = os.path.join(out_dir, f"{b['name']}.O3")
    o3_native_us = run_cmd(["clang", "-O3", *cflags, *sources, *ldflags, "-o", o3_bin])

    # Run exp-tag pass: attach !exp_site metadata IDs to all pointers
    tagged_bc = os.path.join(out_dir, f"{b['name']}.O3.tagged.bc")
    tag_us = run_cmd([
        "opt",
        f"-load-pass-plugin={INSTR_PLUGIN}",
        "-passes=exp-tag",
        linked_bc,
        "-o",
        tagged_bc,
    ])

    # Run exp-instr pass: insert runtime tracking calls using !exp_site IDs
    instr_bc = os.path.join(out_dir, f"{b['name']}.O3.instr.bc")
    instr_pass_us = run_cmd([
        "opt",
        f"-load-pass-plugin={INSTR_PLUGIN}",
        "-passes=exp-instr",
        tagged_bc,
        "-o",
        instr_bc,
    ])

    # Link instrumented bitcode with runtime library
    instr_bin = os.path.join(out_dir, f"{b['name']}.instr")
    instr_link_us = run_cmd([
        "clang++", "-O3", instr_bc, INSTR_RUNTIME_OBJ, *ldflags, "-o", instr_bin
    ])

    return {
        "suite": b["suite"],
        "name": b["name"],
        "num_sources": len(sources),
        "o0_compile_time_us": round(o0_time_us, 2),
        "o3_compile_time_us": round(o3_native_us, 2),
        "o3_bitcode_compile_us": round(o3_bc_compile_us + link_us, 2),
        "tag_pass_us": round(tag_us, 2),
        "instr_build_us": round(instr_pass_us + instr_link_us, 2),
        "tagged_bc": tagged_bc,
        "o0_bin": o0_bin,
        "o3_bin": o3_bin,
        "instr_bin": instr_bin,
    }


def main():
    os.makedirs(BUILD_DIR, exist_ok=True)
    records = []
    for b in LLVM_TEST_SUITE_BENCHMARKS:
        print(f"Building {b['suite']}/{b['name']}...", flush=True)
        rec = build_benchmark(b)
        records.append(rec)

    manifest_path = os.path.join(BUILD_DIR, "benchmarks_manifest.csv")
    fieldnames = [
        "suite",
        "name",
        "num_sources",
        "o0_compile_time_us",
        "o3_compile_time_us",
        "o3_bitcode_compile_us",
        "tag_pass_us",
        "instr_build_us",
        "tagged_bc",
        "o0_bin",
        "o3_bin",
        "instr_bin",
    ]
    with open(manifest_path, "w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(records)
    print(f"Built {len(records)} benchmarks -> {manifest_path}")


if __name__ == "__main__":
    main()
