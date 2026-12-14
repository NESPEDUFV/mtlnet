#!/usr/bin/env python3
"""parse_verdicts.py -- read every verdict file of the JISA study and write build/verdicts.json.
Quotes, never computes: each value is the text printed by the reader. Run from article/ (release layout)."""
import re, json, pathlib, sys
ROOT = pathlib.Path(__file__).resolve().parents[2] / 'results'   # release layout: <repo>/results
STATES = ['alabama', 'arizona', 'istanbul', 'florida', 'california', 'texas']
TOK = {'SUPERIOR': 'superior', 'NON_INFERIOR': 'non-inferior', 'INFERIOR': 'inferior', 'INCONCLUSIVE': 'inconclusive'}
def parse(path, tasks=('cat', 'reg')):
    txt = path.read_text(errors='replace')
    m = re.search(r'família (\S+) \(([0-9a-f]{16})\)', txt)
    if not m: return None
    out = {'family': m.group(1), 'fid': m.group(2), 'file': str(path.relative_to(ROOT.parent))}
    for task in tasks:
        t = re.search(rf'^  pooled (\S+) ([\d.]+) · (\S+) ([\d.]+)\n  {task} (\S+) vs (\S+): ([+-][\d.]+) \[([+-][\d.]+), ([+-][\d.]+)\] 90% .*? · ([A-Z_]+) · δ', txt, re.M)
        if not t: return None
        b, bv, a, av, a2, b2, d, lo, hi, v = t.groups()
        assert a == a2 and b == b2, (path, a, a2, b, b2)
        n = re.search(r'sobre (\d+) execuções', txt[t.end():]).group(1)
        out[task] = {'a': a, 'b': b, 'pooled_a': av, 'pooled_b': bv, 'd': d, 'lo': lo, 'hi': hi, 'verdict': TOK[v], 'P': int(n)}
    c = re.search(r'CO-PRIMÁRIA: (\S+)', txt); out['coprimary'] = c.group(1) if c else None
    return out
res = {}
for st in STATES:
    for base in ('campaign4', 'campaign4_posthoc'):
        d = ROOT / base / st
        if not d.is_dir(): continue
        for p in sorted(d.glob('*.txt')):
            r = parse(p)
            if r is None: continue
            key = f"{st}|{r['family']}"
            res.setdefault(key, []).append(r)
# category classification (one test per file, token `cat`, bootstrap over places): stored under task key 'cls'
for st in STATES:
    d = ROOT / 'campaign4_static' / st
    if not d.is_dir(): continue
    for p in sorted(d.glob('*__static.txt')):
        r = parse(p, tasks=('cat',))
        if r is None: continue
        assert r['family'].endswith('__static'), p
        r['cls'] = r.pop('cat')
        res.setdefault(f"{st}|{r['family']}", []).append(r)
out = pathlib.Path('build/verdicts.json'); out.parent.mkdir(exist_ok=True)
out.write_text(json.dumps(res, indent=1, ensure_ascii=False))
for k, v in res.items():
    print(k, len(v), [tuple((t, x[t]['P'], x[t]['d'], x[t]['verdict']) for t in ('cls', 'cat', 'reg') if t in x) for x in v])
