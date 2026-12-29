"""Compare only matched V4 study archives; report all failures and no fabricated results."""
import argparse,csv,json,statistics,zipfile
from pathlib import Path

def read_study(path):
    path=Path(path)
    if path.is_dir():
        return json.loads((path/'manifest.json').read_text()),json.loads((path/'results.json').read_text())
    with zipfile.ZipFile(path) as z:
        def get(name):
            matches=[n for n in z.namelist() if n.endswith('/'+name) and n.count('/')==1]
            if len(matches)!=1:raise ValueError(f'Expected exactly one top-level study {name} in {path.name}')
            return json.loads(z.read(matches[0]))
        return get('manifest.json'),get('results.json')

def compare(cloud,docker):
    m1,r1=read_study(cloud);m2,r2=read_study(docker)
    if m1.get('execution')!='cloud' or m2.get('execution')!='docker':raise ValueError('Provide cloud then Docker study')
    invariants=['protocol_version','profile','protocol_settings','harness_sha256','source_sha256','public_input_sha256','issue_sha256','original_public_sha256','oracle_sha256','dependency_lock_sha256','public_reproduction_sha256','starter_commit',
        'model','configurations','issues','seeds','jobs','temperature','context_length','thinking','graph_retrieval',
        'retrieval_characters','max_output_tokens_per_call','max_calls_per_run','aggregate_token_cap_per_run','max_repair_rounds']
    mismatch=[k for k in invariants if m1.get(k)!=m2.get(k)]
    if m1.get('protocol_version') not in ('4.1','4.2','4.3'):raise ValueError('V4.1/V4.2/V4.3 only; do not combine historical experiments')
    for k in ['model','digest','ollama_version','hardware','context_length','thinking','recorded_at_utc']:
        if m1.get('model_provenance',{}).get(k)!=m2.get('model_provenance',{}).get(k):mismatch.append('model_provenance.'+k)
    if mismatch:raise ValueError('Unmatched experiment settings: '+', '.join(mismatch))
    if m2.get('test_backend_provenance',{}).get('execution')!='docker' or not m2['test_backend_provenance'].get('image_id'):
        raise ValueError('Docker runtime evidence missing')
    def key(r):return (r['phase'],r['issue'],r['seed'],r['config'])
    left={key(r):r for r in r1};right={key(r):r for r in r2}
    expected={key(j) for j in m1['jobs']}
    if set(left)!=expected or set(right)!=expected or len(left)!=len(r1) or len(right)!=len(r2):raise ValueError('Incomplete or duplicate study rows')
    rows=[]
    for k in sorted(left):
        a,b=left[k],right[k]
        row=dict(zip(['phase','issue','seed','config'],k))
        for mode,r in [('cloud',a),('docker',b)]:
            for field in ['status','public_pass','oracle_pass','public_tests_unchanged','tokens_accounted','seconds','llm_calls','diff_sha256']:
                row[mode+'_'+field]=r.get(field)
        rows.append(row)
    summary=[]
    for config in m1['configurations']:
        group=[r for r in rows if r['phase']=='paired' and r['config']==config]
        for mode in ('cloud','docker'):
            summary.append({'config':config,'execution':mode,'attempts':len(group),
                'external_successes':sum(bool(r[mode+'_oracle_pass']) for r in group),
                'public_successes':sum(bool(r[mode+'_public_pass']) for r in group),
                'infra_errors':sum(r[mode+'_status'] in {'infrastructure_error','error','oracle_infrastructure_error'} for r in group),
                'mean_tokens':round(statistics.mean(r[mode+'_tokens_accounted'] for r in group),2),
                'mean_seconds':round(statistics.mean(r[mode+'_seconds'] for r in group),3)})
    return rows,summary,{'cloud':m1.get('test_backend_provenance'),'docker':m2.get('test_backend_provenance')}

def main():
    p=argparse.ArgumentParser();p.add_argument('cloud');p.add_argument('docker');p.add_argument('--output',default='deployment_comparison')
    a=p.parse_args();rows,summary,backend=compare(a.cloud,a.docker)
    out=Path(a.output);out.mkdir(parents=True,exist_ok=True)
    for name,data in [('matched_attempts',rows),('comparison_summary',summary)]:
        with (out/(name+'.csv')).open('w',newline='') as f:
            w=csv.DictWriter(f,fieldnames=list(data[0]));w.writeheader();w.writerows(data)
    note=['# Matched-protocol deployment comparison','', '|Config|Backend|External pass|Public pass|Infrastructure errors|Mean tokens|Mean seconds|','|---|---|---:|---:|---:|---:|---:|']
    for r in summary:note.append(f"|{r['config']}|{r['execution']}|{r['external_successes']}/{r['attempts']}|{r['public_successes']}/{r['attempts']}|{r['infra_errors']}|{r['mean_tokens']}|{r['mean_seconds']}|")
    note+=['','Coverage attempts are listed separately in matched_attempts.csv. No causal Docker-only claim: controller location, Python, test container resource limits, tunnel latency, environment and run order may differ. Model/provider seeds are settings, not a determinism guarantee. Infrastructure failures remain visible. This is post-development evaluation of the same issues, not a held-out benchmark.','', 'Test backend provenance: '+json.dumps(backend,ensure_ascii=False)]
    (out/'comparison.md').write_text('\n'.join(note),encoding='utf-8')
    print('\n'.join(note))
if __name__=='__main__':main()
