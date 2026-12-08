"""
Shared benchmark definitions for Ptrdist, Olden, and PTABen.

Benchmarks configured to match llvm-test-suite CMakeLists.txt build settings
"""

import os

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
EXPERIMENTS_DIR = os.path.join(ROOT_DIR, "experiments")
LLVM_SUITE_DIR = os.path.join(EXPERIMENTS_DIR, "benchmarks", "llvm-test-suite", "MultiSource", "Benchmarks")
PTABEN_DIR = os.path.join(EXPERIMENTS_DIR, "benchmarks", "PTABen")
BUILD_DIR = os.path.join(EXPERIMENTS_DIR, "build")
RESULTS_DIR = os.path.join(EXPERIMENTS_DIR, "results")

# SVF experiment driver and instrumentation artifacts
SVF_BIN_DIR = os.path.join(ROOT_DIR, "Release-build", "bin")
SVF_EXP_BIN = os.path.join(SVF_BIN_DIR, "svf-exp")
INSTR_PLUGIN = os.path.join(EXPERIMENTS_DIR, "instrumentation", "libExpInstr.so")
INSTR_RUNTIME_OBJ = os.path.join(EXPERIMENTS_DIR, "instrumentation", "exp_runtime.o")
VERIFY_RUNTIME_PY = os.path.join(EXPERIMENTS_DIR, "instrumentation", "verify_runtime.py")

# Four pointer analysis modes evaluated in the paper
ANALYSIS_MODES = ["ander", "cxt", "fspta-ander", "fspta-dda"]

# Matches llvm-test-suite/MultiSource/Benchmarks/{Ptrdist,Olden}/*/CMakeLists.txt
LLVM_TEST_SUITE_BENCHMARKS = [
    # Ptrdist benchmarks (5)
    {
        "suite": "Ptrdist",
        "name": "anagram",
        "rel_dir": "Ptrdist/anagram",
        "cflags": ["-Wno-implicit-function-declaration", "-std=gnu17"],
        "ldflags": [],
        "args": ["words", "2"],
        "stdin": "input.OUT",
        "hashed_ref": False,
        "fp_tolerance": None,
    },
    {
        "suite": "Ptrdist",
        "name": "bc",
        "rel_dir": "Ptrdist/bc",
        "cflags": ["-Wno-implicit-int", "-Wno-implicit-function-declaration", "-Wno-return-type", "-std=gnu89"],
        "ldflags": [],
        "args": [],
        "stdin": "primes.b",
        "hashed_ref": True,
        "fp_tolerance": None,
    },
    {
        "suite": "Ptrdist",
        "name": "ft",
        "rel_dir": "Ptrdist/ft",
        "cflags": ["-Wno-implicit-int", "-Wno-implicit-function-declaration", "-std=gnu89"],
        "ldflags": [],
        "args": ["1500", "100000"],
        "stdin": None,
        "hashed_ref": True,
        "fp_tolerance": None,
    },
    {
        "suite": "Ptrdist",
        "name": "ks",
        "rel_dir": "Ptrdist/ks",
        "cflags": ["-Wno-format", "-std=gnu17"],
        "ldflags": [],
        "args": ["KL-4.in"],
        "stdin": None,
        "hashed_ref": False,
        "fp_tolerance": None,
    },
    {
        "suite": "Ptrdist",
        "name": "yacr2",
        "rel_dir": "Ptrdist/yacr2",
        "cflags": ["-DTODD", "-Wno-implicit-function-declaration", "-Wno-return-type", "-std=gnu17"],
        "ldflags": [],
        "args": ["input2.in"],
        "stdin": None,
        "hashed_ref": True,
        "fp_tolerance": None,
    },
    # Olden benchmarks (10)
    {
        "suite": "Olden",
        "name": "bh",
        "rel_dir": "Olden/bh",
        "cflags": ["-fcommon", "-DTORONTO", "-Wno-implicit-int", "-Wno-implicit-function-declaration", "-std=gnu17"],
        "ldflags": ["-lm"],
        "args": ["20000", "20"],
        "small_args": ["2000", "5"],
        "stdin": None,
        "hashed_ref": False,
        "fp_tolerance": None,
    },
    {
        "suite": "Olden",
        "name": "bisort",
        "rel_dir": "Olden/bisort",
        "cflags": ["-DTORONTO", "-Wno-implicit-function-declaration", "-std=gnu17"],
        "ldflags": ["-lm"],
        "args": ["700000"],
        "stdin": None,
        "hashed_ref": False,
        "fp_tolerance": None,
    },
    {
        "suite": "Olden",
        "name": "em3d",
        "rel_dir": "Olden/em3d",
        "cflags": ["-DTORONTO", "-Wno-implicit-function-declaration", "-std=gnu17"],
        "ldflags": [],
        "args": ["1024", "1000", "125"],
        "small_args": ["256", "250", "35"],
        "stdin": None,
        "hashed_ref": False,
        "fp_tolerance": None,
    },
    {
        "suite": "Olden",
        "name": "health",
        "rel_dir": "Olden/health",
        "cflags": ["-DTORONTO", "-Wno-implicit-function-declaration", "-std=gnu17"],
        "ldflags": ["-lm"],
        "args": ["9", "20", "1"],
        "small_args": ["8", "15", "1"],
        "stdin": None,
        "hashed_ref": False,
        "fp_tolerance": 0.001,
    },
    {
        "suite": "Olden",
        "name": "mst",
        "rel_dir": "Olden/mst",
        "cflags": ["-DTORONTO", "-Wno-implicit-function-declaration", "-std=gnu17"],
        "ldflags": [],
        "args": ["1000"],
        "stdin": None,
        "hashed_ref": False,
        "fp_tolerance": None,
    },
    {
        "suite": "Olden",
        "name": "perimeter",
        "rel_dir": "Olden/perimeter",
        "cflags": ["-DTORONTO", "-Wno-implicit-function-declaration", "-std=gnu17"],
        "ldflags": [],
        "args": ["10"],
        "small_args": ["9"],
        "stdin": None,
        "hashed_ref": False,
        "fp_tolerance": None,
    },
    {
        "suite": "Olden",
        "name": "power",
        "rel_dir": "Olden/power",
        "cflags": ["-DTORONTO", "-Wno-implicit-function-declaration", "-std=gnu17"],
        "ldflags": ["-lm"],
        "args": [],
        "stdin": None,
        "hashed_ref": False,
        "fp_tolerance": 0.00001,
    },
    {
        "suite": "Olden",
        "name": "treeadd",
        "rel_dir": "Olden/treeadd",
        "cflags": ["-DTORONTO", "-Wno-implicit-function-declaration", "-std=gnu17"],
        "ldflags": [],
        "args": ["22"],
        "small_args": ["20"],
        "stdin": None,
        "hashed_ref": False,
        "fp_tolerance": None,
    },
    {
        "suite": "Olden",
        "name": "tsp",
        "rel_dir": "Olden/tsp",
        "cflags": ["-DTORONTO", "-Wno-implicit-function-declaration", "-std=gnu17"],
        "ldflags": ["-lm"],
        "args": ["1024000"],
        "small_args": ["102400"],
        "stdin": None,
        "hashed_ref": False,
        "fp_tolerance": None,
    },
    {
        "suite": "Olden",
        "name": "voronoi",
        "rel_dir": "Olden/voronoi",
        "cflags": ["-DTORONTO", "-Wno-implicit-function-declaration", "-std=gnu17"],
        "ldflags": ["-lm"],
        "args": ["100000", "20", "32", "7"],
        "small_args": ["10000", "20", "32", "7"],
        "stdin": None,
        "hashed_ref": True,
        "fp_tolerance": None,
    },
]

# Core pointer/alias analysis test suites in PTABen
PTABEN_SUITES = [
    "basic_c_tests",
    "basic_cpp_tests",
    "complex_tests",
    "cs_tests",
    "fs_tests",
    "path_tests",
]
