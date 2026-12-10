"""Print test status + annotations (findings / perf / a11y) from artifacts/results.json."""
import json, sys
d = json.load(open(sys.argv[1] if len(sys.argv) > 1 else 'artifacts/results.json'))
def walk(s, file=''):
    file = s.get('file', file)
    for sp in s.get('specs', []):
        for t in sp['tests']:
            st = t['results'][-1]['status'] if t['results'] else 'skipped'
            exp = t.get('expectedStatus')
            print(f"[{st}{'(expected-fail)' if exp == 'failed' else ''}] {file} :: {sp['title']}")
            for r in t['results']:
                for a in r.get('annotations', []) + t.get('annotations', []):
                    if a.get('description'): print(f"    {a['type']}: {a['description']}")
                if r.get('error'): print('    ERROR:', r['error'].get('message', '')[:300].replace('\n', ' '))
    for c in s.get('suites', []): walk(c, file)
for s in d['suites']: walk(s)
st = d.get('stats', {}); print('STATS', st)
