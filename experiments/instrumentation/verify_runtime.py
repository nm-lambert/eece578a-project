"""
Verify runtime pointer-target containment against static analysis results.

Reads static points-to sets from svf-exp output (keyed by !exp_site metadata IDs)
and runtime observed pairs from exp_runtime library.
Checks that every observed (deref_site, alloc_site) pair is contained in the
static points-to set for that deref_site.
"""

import argparse
import csv
import os
import re
import sys

STATIC_DEREF_RE = re.compile(r"^DEREF\s+(\d+)\s+(\d+)(?:\s+(\d+))*$")
RUNTIME_OBS_RE = re.compile(r"^OBS\s+(\d+)\s+(\d+)$")

def parse_static_pts(path):
    """
    Parse static points-to file from svf-exp.
    Returns: dict deref_site -> (has_wildcard, set of alloc_site_ids)
    """
    static = {}
    with open(path, "r") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            m = STATIC_DEREF_RE.match(line)
            if not m:
                continue
            deref_site = int(m.group(1))
            has_wildcard = int(m.group(2)) == 1
            alloc_sites = set()
            if m.group(3):
                parts = line.split()
                for p in parts[3:]:
                    try:
                        alloc_sites.add(int(p))
                    except ValueError:
                        pass
            static[deref_site] = (has_wildcard, alloc_sites)
    return static


def parse_runtime_obs(path):
    """
    Parse runtime observed pairs from exp_runtime.
    Returns: list of (deref_site, alloc_site)
    """
    obs = []
    with open(path, "r") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            m = RUNTIME_OBS_RE.match(line)
            if not m:
                continue
            deref_site = int(m.group(1))
            alloc_site = int(m.group(2))
            obs.append((deref_site, alloc_site))
    return obs


def verify_containment(static_pts, runtime_pairs):
    """
    Check containment of runtime pairs in static points-to sets.
    Returns dict with verification metrics.
    """
    total_obs = len(runtime_pairs)
    program_alloc_pairs = 0
    program_alloc_contained = 0
    program_alloc_violations = []
    external_pairs = 0
    external_wildcard_covered = 0
    external_uncovered = 0
    missing_deref_sites = set()

    for deref_site, alloc_site in runtime_pairs:
        if deref_site not in static_pts:
            missing_deref_sites.add(deref_site)
            external_pairs += 1
            continue

        has_wildcard, static_allocs = static_pts[deref_site]

        if alloc_site in static_allocs:
            program_alloc_pairs += 1
            program_alloc_contained += 1
        else:
            program_alloc_pairs += 1
            program_alloc_violations.append((deref_site, alloc_site))
            if has_wildcard:
                external_wildcard_covered += 1
            else:
                external_uncovered += 1

    external_pairs = total_obs - program_alloc_pairs

    return {
        "total_observed_pairs": total_obs,
        "program_alloc_pairs": program_alloc_pairs,
        "program_alloc_contained": program_alloc_contained,
        "program_alloc_violations": len(program_alloc_violations),
        "external_pairs": external_pairs,
        "external_wildcard_covered": external_wildcard_covered,
        "external_uncovered": external_uncovered,
        "missing_deref_sites": len(missing_deref_sites),
        "sound_on_program_allocs": program_alloc_violations == 0,
        "sample_program_violations": program_alloc_violations[:5],
        "sample_external_uncovered": [],
    }


def main():
    parser = argparse.ArgumentParser(
        description="Verify runtime pointer-target containment against static analysis"
    )
    parser.add_argument("static_pts", help="Static points-to file from svf-exp (-exp-static-pts)")
    parser.add_argument("runtime_obs", help="Runtime observed pairs file (EXP_LOG_OUT)")
    parser.add_argument("output_csv", help="Output CSV file")
    args = parser.parse_args()

    if not os.path.exists(args.static_pts):
        print(f"Error: static pts file not found: {args.static_pts}", file=sys.stderr)
        sys.exit(1)
    if not os.path.exists(args.runtime_obs):
        print(f"Error: runtime obs file not found: {args.runtime_obs}", file=sys.stderr)
        sys.exit(1)

    static_pts = parse_static_pts(args.static_pts)
    runtime_pairs = parse_runtime_obs(args.runtime_obs)
    results = verify_containment(static_pts, runtime_pairs)

    with open(args.output_csv, "w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=results.keys())
        writer.writeheader()
        writer.writerow(results)

    print(f"Verification complete. Results written to {args.output_csv}")
    print(f"  Total observed pairs: {results['total_observed_pairs']}")
    print(f"  Program alloc pairs: {results['program_alloc_pairs']}")
    print(f"  Contained: {results['program_alloc_contained']}")
    print(f"  Violations: {results['program_alloc_violations']}")
    print(f"  Sound on program allocs: {results['sound_on_program_allocs']}")


if __name__ == "__main__":
    main()