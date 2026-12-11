import json,sys
d=json.load(open('results/results.json'))
def walk(s,pre=''):
    for sp in s.get('specs',[]):
        for t in sp['tests']:
            r=t['results'][-1] if t['results'] else {}
            st=r.get('status','?'); exp=t.get('expectedStatus')
            mark = 'PASS' if st==exp and st!='skipped' else ('SKIP' if st=='skipped' else 'FAIL')
            if exp=='failed' and st=='failed': mark='KNOWN-BUG(confirmed)'
            print(f"{mark:22} [{t['projectName']}] {sp['title']}")
            for a in t.get('annotations',[])+r.get('annotations',[]):
                if a.get('description'): print(f"{'':24}- {a['type']}: {a['description'][:300]}")
            for e in r.get('errors',[]): print(f"{'':24}! {e.get('message','').splitlines()[0][:250] if e.get('message') else ''}")
    for c in s.get('suites',[]): walk(c)
for s in d['suites']: walk(s)
