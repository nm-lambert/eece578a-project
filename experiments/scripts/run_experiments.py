import argparse
import csv
import hashlib
import os
import re
import statistics
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from benchmarks_config import (
    ANALYSIS_MODES,
    BUILD_DIR,
    LLVM_SUITE_DIR,
    LLVM_TEST_SUITE_BENCHMARKS,
    PTABEN_DIR,
    PTABEN_SUITES,
    RESULTS_DIR,
    SVF_EXP_BIN,
    VERIFY_RUNTIME_PY,
)

HEX_ADDR_RE = re.compile(r"0x[0-9a-fA-F]+")

TRIAL_METRIC_KEYS = [
    "pag_build_time_us",
    "aux_time_us",
    "svfg_build_time_us",
    "solve_time_us",
    "total_time_us",
    "peak_rss_mb",
]

SVF_BASE_KEYS = [
    "mode",
    "pag_build_time_us",
    "aux_time_us",
    "svfg_build_time_us",
    "solve_time_us",
    "total_time_us",
    "peak_rss_mb",
    "num_queried_ptrs",
    "num_load_store_ptrs",
    "num_toplvl_ptrs",
    "avg_queried_pts_size",
    "avg_load_store_pts_size",
    "avg_toplvl_pts_size",
    "num_stores",
    "num_singleton_stores",
    "num_strong_update_stores",
    "svfg_strong_updates",
    "alias_queries_total",
    "alias_queries_no_alias",
    "no_alias_fraction",
    "ind_call_edges_resolved",
    "oob_queries",
]

VAR_STAT_KEYS = ["n", "mean", "std", "cv_pct", "median", "iqr", "min", "max"]
VAR_COLUMNS = [f"{mk}_{sk}" for mk in TRIAL_METRIC_KEYS for sk in VAR_STAT_KEYS]

MODE_CSV_FIELDS = (
    ["mode", "status", "error", "timeout_s"] + [k for k in SVF_BASE_KEYS if k != "mode"] + VAR_COLUMNS
)

VERIFY_FIELDS = [
    "total_observed_pairs",
    "program_alloc_pairs",
    "program_alloc_contained",
    "program_alloc_violations",
    "external_pairs",
    "external_wildcard_covered",
    "external_uncovered",
    "missing_deref_sites",
    "sound_on_program_allocs",
    "sample_program_violations",
    "sample_external_uncovered",
]

LLVM_RESULTS_FIELDS = (
    [
        "suite",
        "name",
        "mode",
        "status",
        "error",
        "timeout_s",
        "o0_compile_time_us",
        "o3_compile_time_us",
        "o3_bitcode_compile_us",
        "o0_rc",
        "o3_rc",
        "instr_rc",
        "o0_runtime_us",
        "o3_runtime_us",
        "instr_runtime_us",
        "instr_used_small_args",
        "o3_vs_o0_ok",
        "o3_vs_o0_mode",
        "ref_ok",
        "ref_mode",
        "instr_vs_o3_ok",
        "instr_vs_o3_mode",
    ]
    + [k for k in SVF_BASE_KEYS if k != "mode"] + VAR_COLUMNS + VERIFY_FIELDS
)

PTABEN_RESULTS_FIELDS = ["suite", "name"] + MODE_CSV_FIELDS


def write_csv_rows(path, fieldnames, rows):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def read_single_csv_row(path):
    with open(path, "r", newline="") as f:
        return next(csv.DictReader(f), {})


def tokens_match(a, b, fp_tol):
    toks_a, toks_b = a.split(), b.split()
    if len(toks_a) != len(toks_b):
        return False
    for ta, tb in zip(toks_a, toks_b):
        if ta == tb:
            continue
        try:
            if abs(float(ta) - float(tb)) <= fp_tol:
                continue
        except ValueError:
            pass
        return False
    return True


def compare_outputs(a, b, fp_tol=None):
    # Compare outputs exact-first, then allow float tolerance or normalized pointer addresses.
    if a == b:
        return True, "exact"
    if fp_tol is not None and tokens_match(a, b, fp_tol):
        return True, f"fp_tol({fp_tol})"
    if HEX_ADDR_RE.sub("0xADDR", a) == HEX_ADDR_RE.sub("0xADDR", b):
        return True, "normalized_addr"
    return False, "mismatch"


def read_stdin_bytes(stdin_path):
    if not stdin_path:
        return None
    with open(stdin_path, "rb") as f:
        return f.read()


def check_reference_output(b, src_dir, bin_path, args, stdin_data, rc):
    # Check <bench>.reference_output (used by llvm-test-suite)
    ref_path = os.path.join(src_dir, f"{b['name']}.reference_output")
    if not os.path.exists(ref_path):
        return True, "no_ref"
    merged_proc = subprocess.run(
        [bin_path, *args],
        cwd=src_dir,
        input=stdin_data,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )
    combined_bytes = merged_proc.stdout + f"exit {rc}\n".encode("utf-8")
    with open(ref_path, "r", errors="replace") as f:
        ref_text = f.read()
    if b["hashed_ref"]:
        digest = hashlib.md5(combined_bytes).hexdigest()
        return digest == ref_text.strip(), f"md5:{digest}"
    ref_text = ref_text.removesuffix("exit 0\n").removesuffix("exit 0")
    return compare_outputs(merged_proc.stdout.decode("utf-8", errors="replace"), ref_text, b["fp_tolerance"])


def exec_bench(bin_path, args, cwd, stdin_data=None, env=None, timeout_s=60):
    t0 = time.perf_counter_ns()
    proc = subprocess.run(
        [bin_path, *args],
        cwd=cwd,
        input=stdin_data,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
        timeout=timeout_s,
    )
    elapsed_us = (time.perf_counter_ns() - t0) / 1000.0
    return proc.returncode, proc.stdout, proc.stderr, elapsed_us


def summarize_var(vals):
    if not vals:
        return {k: "" for k in VAR_STAT_KEYS}
    s = sorted(vals)
    n = len(s)
    mean = statistics.mean(s)
    std = statistics.stdev(s) if n >= 2 else 0.0
    cv_pct = (100.0 * std / mean) if mean > 0 else 0.0
    return {
        "n": n,
        "mean": round(mean, 4),
        "std": round(std, 4),
        "cv_pct": round(cv_pct, 3),
        "median": round(statistics.median(s), 4),
        "iqr": round(s[(3 * n) // 4] - s[n // 4], 4),
        "min": round(s[0], 4),
        "max": round(s[-1], 4),
    }


def make_error_row(mode, error, timeout_s=""):
    row = {k: "" for k in MODE_CSV_FIELDS}
    row["mode"] = mode
    row["status"] = "error"
    row["error"] = error
    row["timeout_s"] = timeout_s
    return row


def load_cached_mode_result(csv_out, resume, trials):
    if not (resume and os.path.exists(csv_out)):
        return None
    cached = read_single_csv_row(csv_out)
    if cached.get("status") == "error":
        return cached
    completed_trials = int(float(cached.get("total_time_us_n", 0) or 0))
    if cached.get("status") == "ok" and completed_trials >= trials:
        return cached
    return None


def run_svf_exp_trials(mode, bc_path, csv_out, trials, timeout_s, static_pts_out=None, log_prefix=""):
    trials_csv_out = csv_out.removesuffix(".csv") + ".trials.csv"
    trial_records = []
    base_metrics = None
    for t in range(trials):
        cmd = [
            SVF_EXP_BIN,
            "-alias-check=false",
            "-stat=false",
            f"-exp-mode={mode}",
            f"-exp-csv={csv_out}",
        ]
        if t == 0 and static_pts_out:
            cmd.append(f"-exp-static-pts={static_pts_out}")
        cmd.append(bc_path)
        try:
            proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=timeout_s)
        except subprocess.TimeoutExpired:
            print(f"  TIMEOUT ({timeout_s}s): {log_prefix} {mode} (trial {t+1}/{trials})", file=sys.stderr)
            if t == 0:
                err_row = make_error_row(mode, "timeout", timeout_s)
                write_csv_rows(csv_out, MODE_CSV_FIELDS, [err_row])
                return err_row
            break
        if proc.returncode != 0:
            print(f"  ERROR: {log_prefix} {mode} failed (rc={proc.returncode}, trial {t+1})", file=sys.stderr)
            if proc.stderr:
                print(proc.stderr, file=sys.stderr)
            if t == 0:
                err_row = make_error_row(mode, f"rc={proc.returncode}")
                write_csv_rows(csv_out, MODE_CSV_FIELDS, [err_row])
                return err_row
            break
        m = read_single_csv_row(csv_out)
        if base_metrics is None:
            base_metrics = dict(m)
        rec = {"trial": t + 1, **{k: float(m[k]) for k in TRIAL_METRIC_KEYS}}
        trial_records.append(rec)
    if not trial_records or base_metrics is None:
        err_row = make_error_row(mode, "no_trials")
        write_csv_rows(csv_out, MODE_CSV_FIELDS, [err_row])
        return err_row
    write_csv_rows(trials_csv_out, ["trial"] + TRIAL_METRIC_KEYS, trial_records)
    row = {**base_metrics, "status": "ok", "error": "", "timeout_s": ""}
    for k in TRIAL_METRIC_KEYS:
        vals = [tr[k] for tr in trial_records]
        row[k] = round(statistics.median(vals), 4)
        for sk, sv in summarize_var(vals).items():
            row[f"{k}_{sk}"] = sv
    write_csv_rows(csv_out, MODE_CSV_FIELDS, [row])
    return row


def load_bench_manifest():
    manifest_path = os.path.join(BUILD_DIR, "benchmarks_manifest.csv")
    with open(manifest_path, "r", newline="") as f:
        return {(row["suite"], row["name"]): row for row in csv.DictReader(f)}


def run_llvm_test_suite(trials=5, timeout_s=180, resume=False, benchmark=None):
    manifest = load_bench_manifest()
    suite_out_dir = os.path.join(RESULTS_DIR, "llvm_test_suite")
    os.makedirs(suite_out_dir, exist_ok=True)
    summary_rows = []

    for b in LLVM_TEST_SUITE_BENCHMARKS:
        if benchmark and b["name"] != benchmark:
            continue
        m = manifest[(b["suite"], b["name"])]
        src_dir = os.path.join(LLVM_SUITE_DIR, b["rel_dir"])
        stdin_data = read_stdin_bytes(os.path.join(src_dir, b["stdin"]) if b["stdin"] else None)
        b_res_dir = os.path.join(suite_out_dir, b["suite"], b["name"])
        os.makedirs(b_res_dir, exist_ok=True)

        print(f"[llvm-test-suite] {b['suite']}/{b['name']}...", flush=True)

        # Measure uninstrumented -O0 and -O3 runtimes (skipping extra trials if >=5s) and verify outputs
        rc0, out0, _, t0_us = exec_bench(m["o0_bin"], b["args"], src_dir, stdin_data)
        rc3, out3, _, t3_us = exec_bench(m["o3_bin"], b["args"], src_dir, stdin_data)
        o0_times = [round(t0_us, 2)]
        o3_times = [round(t3_us, 2)]

        extra_exec = (trials - 1) if max(t0_us, t3_us) < 5_000_000 else 0
        for _ in range(extra_exec):
            _, _, _, t0_i = exec_bench(m["o0_bin"], b["args"], src_dir, stdin_data)
            _, _, _, t3_i = exec_bench(m["o3_bin"], b["args"], src_dir, stdin_data)
            o0_times.append(round(t0_i, 2))
            o3_times.append(round(t3_i, 2))

        o3_vs_o0_ok, o3_vs_o0_mode = compare_outputs(out3.decode("utf-8", errors="replace"), out0.decode("utf-8", errors="replace"), b["fp_tolerance"])
        ref_ok, ref_mode = check_reference_output(b, src_dir, m["o3_bin"], b["args"], stdin_data, rc3)

        # Run the instrumented binary with EXP_LOG_OUT to record observed runtime pointer targets.
        obs_path = os.path.join(b_res_dir, "runtime_obs.txt")
        env = {**os.environ, "EXP_LOG_OUT": obs_path}
        used_small = False
        try:
            rci, outi, _, ti_us = exec_bench(m["instr_bin"], b["args"], src_dir, stdin_data, env=env, timeout_s=450)
            ref_out_for_instr = out3
        except subprocess.TimeoutExpired:
            if "small_args" not in b:
                raise
            used_small = True
            rci, outi, _, ti_us = exec_bench(m["instr_bin"], b["small_args"], src_dir, stdin_data, env=env, timeout_s=60)
            _, ref_out_for_instr, _, _ = exec_bench(m["o3_bin"], b["small_args"], src_dir, stdin_data)
        instr_vs_o3_ok, instr_vs_o3_mode = compare_outputs(
            outi.decode("utf-8", errors="replace"),
            ref_out_for_instr.decode("utf-8", errors="replace"),
            b["fp_tolerance"],
        )

        exec_info = {
            "suite": b["suite"],
            "name": b["name"],
            "o0_compile_time_us": m["o0_compile_time_us"],
            "o3_compile_time_us": m["o3_compile_time_us"],
            "o3_bitcode_compile_us": m["o3_bitcode_compile_us"],
            "o0_rc": rc0,
            "o3_rc": rc3,
            "instr_rc": rci,
            "o0_runtime_us": round(statistics.median(o0_times), 2),
            "o3_runtime_us": round(statistics.median(o3_times), 2),
            "instr_runtime_us": round(ti_us, 2),
            "instr_used_small_args": used_small,
            "o3_vs_o0_ok": o3_vs_o0_ok,
            "o3_vs_o0_mode": o3_vs_o0_mode,
            "ref_ok": ref_ok,
            "ref_mode": ref_mode,
            "instr_vs_o3_ok": instr_vs_o3_ok,
            "instr_vs_o3_mode": instr_vs_o3_mode,
        }

        for mode in ANALYSIS_MODES:
            csv_out = os.path.join(b_res_dir, f"{mode}.csv")
            static_pts_out = os.path.join(b_res_dir, f"{mode}.static_pts.txt")
            verify_out = os.path.join(b_res_dir, f"{mode}.verify.csv")
            metrics = load_cached_mode_result(csv_out, resume, trials)
            if metrics is None:
                metrics = run_svf_exp_trials(
                    mode=mode,
                    bc_path=m["tagged_bc"],
                    csv_out=csv_out,
                    trials=trials,
                    timeout_s=timeout_s,
                    static_pts_out=static_pts_out,
                    log_prefix=f"{b['suite']}/{b['name']}",
                )
            if metrics.get("status") == "ok":
                total_ms = float(metrics.get("total_time_us", 0)) / 1000.0
                avg_pts = metrics.get("avg_queried_pts_size", 0)
                no_alias = metrics.get("no_alias_fraction", 0)
                print(f"  {mode:12s} total_time={total_ms:.2f}ms   avg_queried_pts={avg_pts}   no_alias={no_alias}")
            else:
                print(f"  {mode:12s} ERROR: {metrics.get('error', 'unknown')}")
            merged = {**exec_info, **metrics}
            if metrics.get("status") == "ok":
                if not (resume and os.path.exists(verify_out)):
                    subprocess.run(
                        [sys.executable, VERIFY_RUNTIME_PY, static_pts_out, obs_path, verify_out],
                        stdout=subprocess.PIPE,
                        stderr=subprocess.PIPE,
                        text=True,
                    )
                merged.update(read_single_csv_row(verify_out))
            else:
                for vf in VERIFY_FIELDS:
                    merged[vf] = ""
            summary_rows.append(merged)

    out_summary = os.path.join(RESULTS_DIR, "llvm_test_suite_results.csv")
    write_csv_rows(out_summary, LLVM_RESULTS_FIELDS, summary_rows)
    print(f"Saved llvm-test-suite results -> {out_summary}")


def run_ptaben(trials=3, timeout_s=30, resume=False):
    ptaben_out_dir = os.path.join(RESULTS_DIR, "ptaben")
    os.makedirs(ptaben_out_dir, exist_ok=True)
    rows = []
    for suite in PTABEN_SUITES:
        suite_dir = os.path.join(PTABEN_DIR, "test_cases_bc", suite)
        bc_files = sorted(f for f in os.listdir(suite_dir) if f.endswith(".bc"))
        print(f"[PTABen] {suite} ({len(bc_files)} bitcodes, {trials} trials)...", flush=True)
        for bc_name in bc_files:
            bc_path = os.path.join(suite_dir, bc_name)
            for mode in ANALYSIS_MODES:
                csv_out = os.path.join(ptaben_out_dir, f"{suite}__{bc_name}__{mode}.csv")
                metrics = load_cached_mode_result(csv_out, resume, trials)
                if metrics is None:
                    metrics = run_svf_exp_trials(mode=mode, bc_path=bc_path, csv_out=csv_out, trials=trials, timeout_s=timeout_s, log_prefix=f"{suite}/{bc_name}")
                rows.append({"suite": suite, "name": bc_name, **metrics})

    out_summary = os.path.join(RESULTS_DIR, "ptaben_results.csv")
    write_csv_rows(out_summary, PTABEN_RESULTS_FIELDS, rows)
    print(f"Saved PTABen results -> {out_summary}")


def main():
    parser = argparse.ArgumentParser(description="Run pointer analysis experiments.")
    parser.add_argument("--trials-llvm", type=int, default=5, help="Trials per mode for llvm-test-suite")
    parser.add_argument("--trials-ptaben", type=int, default=3, help="Trials per mode for PTABen")
    parser.add_argument("--llvm-timeout", type=int, default=180, help="Timeout (s) per svf-exp run for llvm-test-suite")
    parser.add_argument("--ptaben-timeout", type=int, default=30, help="Timeout (s) per svf-exp run for PTABen")
    parser.add_argument("--only", choices=["all", "llvm", "ptaben"], default="all", help="Which suite to run")
    parser.add_argument("--benchmark", type=str, default=None, help="Run only this benchmark (e.g., 'health')")
    parser.add_argument("--resume", action="store_true", help="Reuse completed per-mode CSV results if present")
    args = parser.parse_args()

    os.makedirs(RESULTS_DIR, exist_ok=True)
    if args.only in ("all", "llvm"):
        run_llvm_test_suite(trials=args.trials_llvm, timeout_s=args.llvm_timeout, resume=args.resume, benchmark=args.benchmark)
    if args.only in ("all", "ptaben"):
        run_ptaben(trials=args.trials_ptaben, timeout_s=args.ptaben_timeout, resume=args.resume)
    meta_fields = ["trials_llvm", "trials_ptaben", "llvm_timeout_s", "ptaben_timeout_s", "timestamp"]
    meta = {
        "trials_llvm": args.trials_llvm,
        "trials_ptaben": args.trials_ptaben,
        "llvm_timeout_s": args.llvm_timeout,
        "ptaben_timeout_s": args.ptaben_timeout,
        "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
    }
    write_csv_rows(os.path.join(RESULTS_DIR, "experiment_metadata.csv"), meta_fields, [meta])


if __name__ == "__main__":
    main()
