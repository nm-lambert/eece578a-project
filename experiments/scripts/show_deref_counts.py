# Used during the demo to show difference in DEREF counts between fspta-ander and fspta-dda
import sys
def parse(f):
    d = {}
    for line in open(f):
        if line.startswith('DEREF'):
            parts = line.split()
            site = int(parts[1])
            targets = set(int(x) for x in parts[3:])
            d[site] = targets
    return d

a = parse('results/llvm_test_suite/Olden/health/fspta-ander.static_pts.txt')
b = parse('results/llvm_test_suite/Olden/health/fspta-dda.static_pts.txt')
for site in sorted(set(a) | set(b)):
    ta = a.get(site, set())
    tb = b.get(site, set())
    if ta != tb:
        print(f'Site {site}: ander={len(ta)} targets {sorted(ta)} -> dda={len(tb)} targets {sorted(tb)}')