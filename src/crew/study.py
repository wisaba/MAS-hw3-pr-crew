"""Fair baseline/team experiment, seven-issue coverage and frozen external grading."""
import argparse
import asyncio
import csv
import hashlib
import itertools
import json
import os
import random
import shutil
import subprocess
import time
import platform
from pathlib import Path
from crew.experiment import prepare, git, evaluator, sha
from crew.runner import repair, PACKAGE
from crew.protocol import settings
from crew.integrity import files, snapshot, verify

CONFIGS = ['baseline', 'team']
CONTRACTS = {1:'runner.py',2:'cache.py',3:'runner.py',4:'graph.py',
             5:'parser.py',6:'runner.py',7:'models.py'}

def localization(events, issue):
    expected='src/taskflow/'+CONTRACTS[issue]
    proposals=[e.get('proposal',{}) for e in events if e.get('kind')=='proposal']
    declared=any(expected in p.get('targets',[]) for p in proposals)
    edited=any(e.get('path')==expected for p in proposals for e in p.get('edits',[]) if isinstance(e,dict))
    return {'localized':declared or edited,'declared_target_correct':declared,
            'edit_target_correct':edited,
            'localization_measure':'Public-contract file in declared targets or actual proposed edit paths; function correctness is not asserted'}

def save(path, data):
    path = Path(path)
    temp = path.with_suffix(path.suffix + '.tmp')
    temp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
    temp.replace(path)

async def experiment(a):
    profile=getattr(a,'profile','D'); cfg=settings(profile)
    starter = PACKAGE / 'vendor/starter'
    out = Path(a.output).resolve()
    out.mkdir(parents=True, exist_ok=True)
    work, runs = out/'workspaces', out/'runs'
    work.mkdir(exist_ok=True); runs.mkdir(exist_ok=True)
    # Only the role split changes. AST retrieval, tools and total run budget are fixed.
    jobs = [{'issue':i,'seed':s,'config':c,'phase':'paired'}
            for i,s,c in itertools.product(a.issues,a.seeds,CONFIGS)]
    random.Random(2026).shuffle(jobs)
    if a.coverage:
        jobs += [{'issue':i,'seed':a.seeds[0],'config':'team','phase':'coverage'}
                 for i in range(1,8) if i not in a.issues]
    harness_hash=hashlib.sha256(b''.join(p.read_bytes() for p in sorted((PACKAGE/'src/crew').glob('*.py')))+b''.join(p.read_bytes() for p in sorted((PACKAGE/'config').glob('prompts*.json')))).hexdigest()
    manifest = {
        'harness_sha256':harness_hash,
        'protocol_version':'4.3','profile':profile,'protocol_settings':cfg,'starter_commit':'06a5ca3452c9b487de5a75f9a940e7ac46e5f744',
        'variable':'one engineer vs independent investigator plus engineer',
        'model':a.model,'model_provenance':json.loads((PACKAGE/'model_provenance.json').read_text()),
        'configurations':CONFIGS,'issues':a.issues,'seeds':a.seeds,'jobs':jobs,
        'temperature':0.25,'context_length':16384,'thinking':False,
        'graph_retrieval':True,'retrieval_characters':cfg['initial_context_chars'],
        'max_output_tokens_per_call':4096,'max_calls_per_run':4,
        'aggregate_token_cap_per_run':a.budget,'max_repair_rounds':a.rounds,
        'execution':a.execution,
        'controller_python':platform.python_version(),
        'controller_platform':platform.platform(),
        'test_backend_provenance':json.loads((PACKAGE/'test_backend_provenance.json').read_text()) if (PACKAGE/'test_backend_provenance.json').exists() else {},
        'public_input_sha256':files(starter/'target_repo'),
        'issue_sha256':{p.name:sha(p) for p in sorted((starter/'issues').glob('*.md'))},
        'source_sha256':{p.relative_to(starter/'target_repo').as_posix():sha(p) for p in sorted((starter/'target_repo/src').rglob('*.py'))},
        'original_public_sha256':{p.relative_to(starter/'target_repo').as_posix():sha(p) for p in sorted((starter/'target_repo/tests').rglob('*.py'))},
        'oracle_sha256':{p.name:sha(p) for p in sorted((starter/'hidden_tests').glob('*.py'))},
        'dependency_lock_sha256':sha(PACKAGE/'requirements.lock.txt') if (PACKAGE/'requirements.lock.txt').exists() else None,
        'public_reproduction_sha256':{p.name:sha(p) for p in sorted((PACKAGE/'config/reproductions').glob('*.py'))},
        'budget_note':'Shared input+output cap across all agents; UTF-8 bytes reserve input conservatively. Unused budget is not forced to be spent.',
        'pass_at_3':'For exactly three seeds: fraction of paired issues with any external success in three independent attempts per configuration.',
        'coverage_note':'Remaining issues are a coverage phase, not additional paired repetitions.',
        'team_handoff':'Initial investigator, verified public chunk IDs, unverified findings; profile D explicit public requirement decomposition into AST statement proposals; atomic rollback and bounded rework',
        'seed_policy':'seed + per-role call index - 1; engineer seeds match across modes',
        'oracle_policy':'All proposals and repairs finish and all diffs freeze before external grading. Oracle feedback is never returned to a model.'}
    path = out/'manifest.json'
    if path.exists():
        if json.loads(path.read_text()) != manifest:
            raise RuntimeError('Resume configuration/provenance conflicts with saved manifest.')
    else:
        save(path, manifest)
    public_hash = {str(p.relative_to(starter/'target_repo')):sha(p)
                   for p in (starter/'target_repo/tests').rglob('*.py')}
    records = []
    # Validate all existing evidence before spending another model token.
    frozen_path=out/'patches_frozen.json'
    previous_freeze=json.loads(frozen_path.read_text()) if frozen_path.exists() else None
    existing={}
    for job in jobs:
        name=f'{job["phase"]}_issue{job["issue"]:02d}_{job["config"]}_seed{job["seed"]}'
        folder=runs/name
        if (folder/'attempt_complete.json').exists():
            if not (folder/'integrity.json').exists() and previous_freeze is None:
                # A crash between checkpoint and receipt leaves an incomplete attempt.
                (folder/'attempt_complete.json').rename(folder/'attempt_unsealed.json')
                continue
            existing[name]=verify(folder,work/name)
    if previous_freeze is not None:
        now={name:sha(runs/name/'integrity.json') for name in existing}
        if now!=previous_freeze or len(existing)!=len(jobs):
            raise RuntimeError('Frozen study evidence changed; refusing resume')
    for number, job in enumerate(jobs, 1):
        issue, seed, config = job['issue'], job['seed'], job['config']
        name = f'{job["phase"]}_issue{issue:02d}_{config}_seed{seed}'
        folder, repo = runs/name, work/name
        checkpoint = folder/'attempt_complete.json'
        if checkpoint.exists():
            r = existing[name]; records.append(r)
            print(f'[{number}/{len(jobs)}] Resumed completed {name}', flush=True)
            continue
        # Never destroy an interrupted attempt; retain its partial evidence.
        for item in [folder, repo]:
            if item.exists():
                item.rename(item.with_name(item.name + '.interrupted_' + str(time.time_ns())))
        prepare(starter/'target_repo', repo)
        reproduction = PACKAGE/'config/reproductions'/f'issue{issue:02d}.py'
        if reproduction.exists():
            shutil.copyfile(reproduction, repo/'tests/test_reported_behavior.py')
            git(repo,'add','tests/test_reported_behavior.py')
            git(repo,'commit','-m','Public report reproduction; no repair supplied')
        expected_hashes = dict(public_hash)
        if reproduction.exists():
            expected_hashes['tests/test_reported_behavior.py'] = sha(repo/'tests/test_reported_behavior.py')
        baseline_commit = git(repo,'rev-parse','HEAD')
        body = next((starter/'issues').glob(f'ISSUE-{issue:02d}-*.md')).read_text()
        print(f'[{number}/{len(jobs)}] {name}', flush=True)
        started = time.monotonic()
        try:
            r = await repair(repo,body,folder,a.base_url,a.model,seed,True,
                             a.rounds,config=='team',a.execution,a.budget,profile)
        except Exception as exc:
            folder.mkdir(exist_ok=True)
            r = {'status':'infrastructure_error','error':f'{type(exc).__name__}: {exc}',
                 'localized':False,'syntax_valid_patch':False,'public_pass':False,
                 'oracle_pass':None,'tokens_accounted':0,'llm_calls':0,'rework_count':0,
                 'seconds':round(time.monotonic()-started,3)}
        r.update(job,run=name,baseline_commit=baseline_commit)
        r['public_tests_unchanged'] = ({p.relative_to(repo).as_posix() for p in (repo/'tests').rglob('*.py')} == set(expected_hashes) and
                                        all((repo/p).exists() and sha(repo/p)==v for p,v in expected_hashes.items()))
        # Save complete source/test diff, then export local branch and bundle.
        git(repo,'switch','-c',f'agent/{name}')
        git(repo,'add','src','tests')
        diff = git(repo,'diff','--cached',baseline_commit)
        (folder/'patch.diff').write_text(diff)
        r['diff_sha256'] = sha(folder/'patch.diff')
        r['syntax_valid_patch'] = bool(diff) and r['syntax_valid_patch']
        git(repo,'commit','--allow-empty','-m',f'Agent attempt: {name} [{r["status"]}]')
        r['commit'] = git(repo,'rev-parse','HEAD')
        r['branch'] = f'agent/{name}'
        git(repo,'bundle','create',str(folder/'attempt.bundle'),'--all')
        # Declared file localization against the visible issue, not hidden feedback.
        events = folder/'events.jsonl'
        rows = [json.loads(line) for line in events.read_text().splitlines()] if events.exists() else []
        r.update(localization(rows,issue))
        save(checkpoint,r); save(folder/'integrity.json',snapshot(folder,repo,r)); records.append(r); save(out/'progress.json',records)
        print('  Result:',r['status'],'| tokens:',r['tokens_accounted'],flush=True)
    freeze = {r['run']:sha(runs/r['run']/'integrity.json') for r in records}
    if previous_freeze is not None and freeze!=previous_freeze:raise RuntimeError('Frozen evidence changed')
    if previous_freeze is None:save(frozen_path,freeze)
    for r in records:
        folder=runs/r['run']; verify(folder,work/r['run'])
        if sha(folder/'integrity.json')!=freeze[r['run']]:raise RuntimeError('Frozen patch changed')
        oracle_file=folder/'external_oracle.json'; receipt=folder/'oracle_receipt.json'
        oracle_source=starter/'hidden_tests'/f'test_issue_{r["issue"]:02d}.py'
        expected={'attempt_sha256':freeze[r['run']],'oracle_sha256':sha(oracle_source)}
        if receipt.exists():
            if not oracle_file.exists() or json.loads(receipt.read_text())!={**expected,'result_sha256':sha(oracle_file)}:
                raise RuntimeError('Cached oracle evidence changed: '+r['run'])
            oracle=json.loads(oracle_file.read_text())
        else:
            if oracle_file.exists(): oracle_file.rename(oracle_file.with_suffix('.unsealed.json'))
            if r['status'] in {'infrastructure_error','error'}:
                oracle={'passed':None,'returncode':None,'output':'Not evaluated: repair infrastructure failure'}
                save(oracle_file,oracle)
            else:
                oracle=evaluator(work/r['run'],oracle_source,oracle_file,execution=a.execution)
            save(receipt,{**expected,'result_sha256':sha(oracle_file)})
        r['oracle_only_pass']=oracle['passed']
        if oracle.get('returncode') not in (0,1):
            if r['status'] not in {'infrastructure_error','error'}:
                r['status']='oracle_infrastructure_error'
                r.setdefault('failure_counts',{})['ORACLE_INFRASTRUCTURE']=1
            r['oracle_pass']=None
        else:
            r['oracle_pass']=bool(oracle['passed'] and r['public_pass'] and r['public_tests_unchanged'] and r['syntax_valid_patch'])
        save(folder/'metrics.json',r)
    save(out/'results.json',records)
    fields = ['run','phase','issue','config','seed','localized','syntax_valid_patch',
              'public_pass','oracle_pass','public_tests_unchanged','rework_count',
              'llm_calls','transport_errors','transport_retries','tokens_accounted','seconds','status','patch_count','rollback_count','collection_checks',
              'skipped_noop_or_duplicate','investigator_refreshes','failure_counts']
    with (out/'results.csv').open('w',newline='') as handle:
        writer=csv.DictWriter(handle,fieldnames=fields,extrasaction='ignore')
        writer.writeheader(); writer.writerows(records)
    summary=[]
    for config in CONFIGS:
        for issue in a.issues:
            group=[r for r in records if r['phase']=='paired' and r['config']==config and r['issue']==issue]
            summary.append({'config':config,'issue':issue,'runs':len(group),
                            **{k:sum(bool(r[k]) for r in group) for k in
                               ['localized','syntax_valid_patch','public_pass','oracle_pass']},
                            'any_success':any(r['oracle_pass'] for r in group),
                            'infrastructure_errors':sum(r['status'] in {'infrastructure_error','error','oracle_infrastructure_error'} for r in group),
                            'mean_tokens':sum(r['tokens_accounted'] for r in group)/len(group),
                            'mean_seconds':sum(r['seconds'] for r in group)/len(group)})
    aggregate={c:{'pass_at_3':sum(x['any_success'] for x in summary if x['config']==c)/len(a.issues)
                    if len(a.seeds)==3 else None,
                  'run_success_rate':sum(bool(r['oracle_pass']) for r in records if r['phase']=='paired' and r['config']==c)/(len(a.issues)*len(a.seeds))}
               for c in CONFIGS}
    save(out/'summary.json',{'by_issue':summary,'aggregate':aggregate})
    from collections import Counter
    failure_counts=Counter()
    for r in records:failure_counts.update(r.get('failure_counts',{}))
    save(out/'failure_breakdown.json',dict(failure_counts))
    print('Completed actual attempts:',len(records),'| results:',out,flush=True)

if __name__=='__main__':
    p=argparse.ArgumentParser()
    p.add_argument('--output',required=True)
    p.add_argument('--issues',nargs='+',type=int,default=[1,4])
    p.add_argument('--seeds',nargs='+',type=int,default=[11,22,33])
    p.add_argument('--model',default='qwen3:8b')
    p.add_argument('--base-url',default='http://127.0.0.1:11434/v1')
    p.add_argument('--rounds',type=int,default=3)
    p.add_argument('--budget',type=int,default=65000)
    p.add_argument('--execution',choices=['cloud','docker'],default='cloud')
    p.add_argument('--coverage',action='store_true')
    p.add_argument('--profile',choices=['A','B','C','D'],default='D')
    a=p.parse_args()
    if len(set(a.seeds))!=len(a.seeds) or not a.seeds: raise ValueError('Seeds must be unique')
    if len(set(a.issues))!=len(a.issues):raise ValueError('Issues must be unique')
    if any(i not in range(1,8) for i in a.issues): raise ValueError('Issue must be 1..7')
    asyncio.run(experiment(a))
