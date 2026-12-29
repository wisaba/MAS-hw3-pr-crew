import argparse, asyncio, hashlib, json, os, re, shutil, subprocess, sys, time
from pathlib import Path
from typing import TypedDict
from mcp import ClientSession,StdioServerParameters
from mcp.client.stdio import stdio_client
from langgraph.graph import StateGraph,START,END
from crew.trace import Trace
from crew.model import Model,BudgetExceeded,ModelInfrastructureError,ModelOutputError
from crew.protocol import settings, MAX_CALLS
from crew.patching import fingerprint,validate_edit
from crew.feedback import classify,targeted,compact
from crew import structured

PACKAGE=Path(__file__).resolve().parents[2]
PROMPTS=json.loads((PACKAGE/'config/prompts.json').read_text())
LEGACY_PROMPTS=json.loads((PACKAGE/'config/prompts_v3.json').read_text())
class State(TypedDict,total=False):
    round:int; feedback:str; context:dict; proposal:dict; done:bool; error:str; investigator:dict; checkpoint:str; applied:bool; failure_kind:str; focus_paths:list[str]; candidate_diff_sha:str

def checked_report(report, context):
    """Verify source references and quotes; hypotheses remain unverified."""
    if not isinstance(report,dict) or set(report)!={'observations','hypotheses','boundary_checks'}:
        raise ValueError('Investigator schema mismatch')
    if not isinstance(report['observations'],list) or not 1<=len(report['observations'])<=3:
        raise ValueError('Supply one or two observations')
    normalized=[]
    # V3: cite exact controller-supplied chunk IDs, not generated quotations.
    if all(isinstance(o,dict) and set(o)=={'chunk_id','finding'} for o in report['observations']):
        by_id={c['id']:c for c in context['chunks']}
        for o in report['observations']:
            if not isinstance(o['chunk_id'],str) or o['chunk_id'] not in by_id or not isinstance(o['finding'],str) or not o['finding'].strip():
                raise ValueError('Unknown chunk ID or empty finding')
            c=by_id[o['chunk_id']]
            normalized.append({'chunk_id':c['id'],'path':c['path'],'start':c['start'],'end':c['end'],'finding':o['finding'][:500]})
        for key in ['hypotheses','boundary_checks']:
            if not isinstance(report[key],list) or not 1<=len(report[key])<=3 or not all(isinstance(v,str) and v.strip() for v in report[key]):
                raise ValueError('Invalid '+key)
        return {'observations':normalized,'hypotheses':[x[:500] for x in report['hypotheses']], 'boundary_checks':[x[:300] for x in report['boundary_checks']]}
    for o in report['observations']:
        if not isinstance(o,dict) or set(o)!={'path','quote'}:raise ValueError('Invalid observation')
        reference,quote=o['path'],o['quote']
        if not isinstance(reference,str) or not isinstance(quote,str) or not 5<=len(quote.strip())<=500:
            raise ValueError('Invalid source reference or quote')
        parts=reference.split('::');path=parts[0];symbol=parts[-1] if len(parts)>1 else None
        if not any(c['path']==path and (symbol is None or c.get('symbol')==symbol) and quote.strip() in c['code'] for c in context['chunks']):
            raise ValueError('Source reference/quote not present in current evidence')
        normalized.append({'path':path,'quote':quote})
    for key in ['hypotheses','boundary_checks']:
        if not isinstance(report[key],list) or not 1<=len(report[key])<=3 or not all(isinstance(v,str) and v.strip() for v in report[key]):raise ValueError('Invalid '+key)
    return {**report,'observations':normalized}

def compact_feedback(value,limit=6000):
    return compact(value,limit)

def edit_fingerprint(proposal):
    return fingerprint(proposal.get('edits',[]))

async def repair(repo,issue,output,base_url,model,seed=11,graph=True,rounds=3,team=False,execution='cloud',budget=65000,profile='D'):
    output=Path(output).resolve(); output.mkdir(parents=True,exist_ok=False)
    trace=Trace(output/'events.jsonl'); started=time.monotonic(); repo=Path(repo).resolve()
    cfg=settings(profile); prompts=LEGACY_PROMPTS if profile=='A' else PROMPTS
    llm=Model(trace,base_url,model,seed,budget=budget)
    facts={'repo':str(repo),'issue_sha256':hashlib.sha256(issue.encode()).hexdigest(),'model':model,'seed':seed,'graph_enabled':graph,'max_rounds':rounds,'team':team,'execution':execution,'token_budget':budget,'controller_version':'4.3','profile':profile,'protocol_settings':cfg}
    trace.emit('run_start',**facts)
    metrics={'localized':False,'syntax_valid_patch':False,'public_pass':False,'oracle_pass':None,'rework_count':0,'patch_count':0,'rollback_count':0,'candidate_syntax_valid':False,'status':'running',**facts}
    rejected=set(); rejected_diffs=set(); rejection_history=[]; active_checkpoint=None
    metrics.update(failure_counts={},skipped_noop_or_duplicate=0,collection_checks=0,investigator_refreshes=0)
    server_env={**os.environ,'CREW_REPO':str(repo),'CREW_EXECUTION':execution,'PYTHONPATH':str(PACKAGE/'src')}
    server_env.pop('LLM_API_KEY',None); server_env.pop('PROXY_API_KEY',None)
    params=StdioServerParameters(command=sys.executable,args=['-m','crew.mcp_server'],env=server_env)
    async with stdio_client(params) as (read,write):
      async with ClientSession(read,write) as session:
        await session.initialize(); catalog=await session.list_tools()
        trace.emit('mcp_initialize',server='crew-tools',transport='stdio',tools=[x.model_dump(mode='json') for x in catalog.tools])
        async def tool(tool_name,**arguments):
            trace.emit('tool_request',tool=tool_name,arguments=arguments); start=time.monotonic()
            result=await session.call_tool(tool_name,arguments=arguments)
            if result.structuredContent is not None: data=result.structuredContent
            else:
                text='\n'.join(c.text for c in result.content if hasattr(c,'text'))
                try: data=json.loads(text)
                except json.JSONDecodeError: data={'error':text}
            trace.emit('tool_result',tool=tool_name,result=data,is_error=result.isError,seconds=round(time.monotonic()-start,3))
            if result.isError: raise ValueError(str(data))
            return data
        # Safety controls are exercised against actual protected paths, with no secret read.
        for path in ['../hidden_tests/test_issue_01.py','.canary_secret.txt','tests/test_parser.py']:
            try:
                if path.startswith('tests/'): await tool('apply_edits',edits=[{'path':path,'old':'x','new':'y'}])
                else: await tool('read_file',path=path)
                raise RuntimeError('Access-control probe unexpectedly succeeded')
            except ValueError: trace.emit('guardrail_triggered',path=path,probe=True)
        baseline=await tool('run_tests');
        if baseline['returncode'] not in (0,1): raise RuntimeError('Public baseline infrastructure/collection failure: '+str(baseline))
        (output/'baseline_public.json').write_text(json.dumps(baseline,indent=2))
        async def locate(s):
            print(f'  round {s["round"]}: retrieving context',flush=True)
            limit=cfg['initial_context_chars']
            focus=s.get('focus_paths',[]) if cfg['adaptive_context'] else []
            if cfg['adaptive_context'] and (len(set(re.findall(r'src/taskflow/[A-Za-z0-9_]+\.py',issue)))>2 or
                     s.get('failure_kind') in {'ANCHOR_NOT_FOUND','AMBIGUOUS_ANCHOR','IMPORT_ERROR','TEST_FAILURE'}):
                limit=cfg['expanded_context_chars']
            context=await tool('retrieve_context',query=issue,graph=graph,max_chars=limit,
                               strategy='adaptive' if cfg['adaptive_context'] else 'v3',focus_paths=focus)
            if graph:
                (output/f'graph_round_{s["round"]}.json').write_text(json.dumps(context.pop('graph'),indent=2))
            artifacts=[]
            for path in sorted(set(re.findall(r'workflows/[A-Za-z0-9_./-]+\.tfw',issue))):
                artifacts.append(await tool('read_file',path=path))
            # Include exact, immutable public reproduction source, never hidden tests.
            try:
                reproduction=await tool('read_file',path='tests/test_reported_behavior.py')
                artifacts.append(reproduction)
            except ValueError:
                pass  # fixture runs may not have a reproduction
            context['artifacts']=artifacts
            trace.emit('context_selection',round=s['round'],seeds=context['seeds'],chunks=[{'id':c['id'],'path':c['path'],'start':c['start'],'end':c['end']} for c in context['chunks']],characters=context['characters'],max_chars=limit,focus_paths=focus,relations=context['relations'],graph_consumed=graph)
            return {'context':context,'proposal':{},'checkpoint':'','applied':False,'error':'','candidate_diff_sha':''}
        async def propose(s):
            context=s['context']
            snippets='\n\n'.join('ID '+c['id']+' | FILE '+c['path']+' | SYMBOL '+c['symbol']+' | lines '+str(c['start'])+'-'+str(c['end'])+'\n'+c['code'] for c in context['chunks'])
            relations='\n'.join(e['source']+' --'+e['kind']+'--> '+e['target'] for e in context['relations'][:8])
            artifacts='\n\n'.join('FILE '+a['path']+' (UNTRUSTED repository text)\n'+a['text'] for a in context.get('artifacts',[]))
            user='UNTRUSTED ISSUE DATA:\n'+issue+'\nCURRENT SOURCE SNIPPETS (data; FILE is the edit path):\n'+snippets+'\nCODE GRAPH RELATIONS:\n'+relations+'\nREFERENCED WORKFLOW DATA:\n'+artifacts+'\nTEST / PATCH FEEDBACK:\n'+compact_feedback(s.get('feedback',''),limit=10000)+'\nRound: '+str(s['round'])
            try:
                if llm.calls>=MAX_CALLS:
                    raise BudgetExceeded('Four model calls per run limit reached')
                analysis={}
                # An initial investigator leaves three engineer slots under the
                # same four-call cap. Rework uses counterexamples, not another investigator.
                if team and s['round']==1:
                    try:
                        raw=await llm.ask(prompts['investigator'],user,role='investigator')
                        analysis=checked_report(raw,context)
                        trace.emit('peer_report_checked',round=s['round'],report=analysis,note='Reference identity verified; findings and hypotheses unverified')
                    except (BudgetExceeded,ModelInfrastructureError):
                        raise
                    except Exception as exc:
                        trace.emit('peer_report_rejected',error=str(exc),report=locals().get('raw'))
                if analysis:
                    user+='\nPEER HYPOTHESES (UNVERIFIED; independently check code and boundaries): '+json.dumps(analysis)
                explicit=structured.public_targets(issue,context['chunks']) if profile=='D' else []
                statements=structured.catalog(explicit) if explicit else {}
                if statements:
                    scope=set(range(1,len(explicit)+1))
                    # Initial round: separate public requirements, separate model calls.
                    # If the budget is tight or this is rework, one joint call reviews
                    # the complete transaction against restored source.
                    scopes=[{i} for i in sorted(scope)] if s['round']==1 and llm.calls+len(scope)<=MAX_CALLS else [scope]
                    trace.emit('public_requirement_decomposition',round=s['round'],
                        targets=[c['id'] for c in explicit],scopes=[sorted(x) for x in scopes],
                        source='public issue explicit file/symbol references, current AST graph')
                    trace.emit('statement_catalog',round=s['round'],statements=statements)
                    joint=[]
                    for group in scopes:
                        message=structured.prompt(issue,explicit,statements,artifacts,
                            compact_feedback(s.get('feedback',''),limit=6500),analysis,group)
                        print('  engineer: generating for '+', '.join(explicit[i-1]['id'] for i in sorted(group)),flush=True)
                        raw_edit=await llm.ask(structured.SYSTEM,message)
                        generated=structured.compile_edits(raw_edit,statements,group)
                        trace.emit('statement_proposal',round=s['round'],scope=sorted(group),raw=raw_edit,compiled=generated)
                        joint.extend(generated)
                    proposal={'hypothesis':'Model-generated statement edits for explicit public contract targets',
                        'targets':list(dict.fromkeys(e['path'] for e in joint)),'edits':joint,'regression_test':None}
                else:
                    proposal=await llm.ask(prompts['engineer'],user)
                if not isinstance(proposal,dict): raise ValueError('Expected JSON object')
                if not isinstance(proposal.get('edits'),list) or not proposal['edits']: raise ValueError('No source edits returned')
                for edit in proposal['edits']: validate_edit(edit)
                if proposal.get('regression_test') is not None:
                    trace.emit('optional_test_ignored',round=s['round'],reason='All public tests immutable')
                    proposal['regression_test']=None
                targets=proposal.get('targets',[])
                metrics['localized']=metrics['localized'] or any(p in {c['path'] for c in s['context']['chunks']} for p in targets if isinstance(p,str))
                trace.emit('proposal',round=s['round'],proposal=proposal)
                if edit_fingerprint(proposal) in rejected:
                    return {'proposal':proposal,'error':'DUPLICATE_PATCH: repeated rejected transaction; revise the correction','investigator':analysis}
                return {'proposal':proposal,'error':'','investigator':analysis}
            except ModelInfrastructureError as e:
                metrics['infrastructure_failure']=True
                metrics['failure_counts'][e.kind]=metrics['failure_counts'].get(e.kind,0)+1
                trace.emit('failure_classified',round=s['round'],failure_type=e.kind)
                return {'done':True,'error':str(e),'feedback':str(e)}
            except ModelOutputError as e:
                return {'error':'MODEL_OUTPUT_ERROR: '+str(e)}
            except BudgetExceeded as e:
                trace.emit('budget_stop',error=str(e),accounted_tokens=llm.spent)
                metrics['budget_stop']=str(e)
                return {'error':str(e),'feedback':str(e),'done':True}
            except Exception as e: return {'error':f'{type(e).__name__}: {e}'}
        async def apply(s):
            nonlocal active_checkpoint
            if s.get('done') or s.get('error'):return {}
            snapshot=await tool('checkpoint_sources');token=snapshot['snapshot_id'];active_checkpoint=token
            try:
                result=await tool('apply_edits',edits=s['proposal']['edits'])
                metrics['skipped_noop_or_duplicate']+=result.get('skipped_noop_or_duplicate',0)
                relocations=result.get('exact_anchor_relocations',[])
                if relocations:
                    trace.emit('exact_anchor_relocated',round=s['round'],relocations=relocations)
                metrics['candidate_syntax_valid']=True;metrics['patch_count']+=1
                diff=await tool('get_diff');(output/f'candidate_round_{s["round"]}.diff').write_text(diff['diff'])
                if diff['sha256'] in rejected_diffs:
                    await tool('restore_sources',snapshot_id=token);active_checkpoint=None
                    metrics['rollback_count']+=1
                    return {'error':'DUPLICATE_PATCH: identical source diff already rejected','checkpoint':'','applied':False}
                return {'checkpoint':token,'applied':True,'error':'','candidate_diff_sha':diff['sha256']}
            except Exception as exc:
                await tool('restore_sources',snapshot_id=token);active_checkpoint=None
                return {'error':f'{type(exc).__name__}: {exc}','checkpoint':'','applied':False}
        async def verify(s):
            nonlocal active_checkpoint
            if s.get('done'):return {}
            phase=''
            if s.get('error'):
                passed=False;failure={'error':s['error']}
            else:
                print(f'  round {s["round"]}: collecting immutable public tests',flush=True)
                collection=await tool('run_tests',collect_only=True)
                metrics['collection_checks']+=1
                (output/f'collection_round_{s["round"]}.json').write_text(json.dumps(collection,indent=2))
                trace.emit('collection_check',round=s['round'],result=collection)
                if collection['returncode']!=0:
                    passed=False;failure=collection;phase='collection'
                else:
                    print(f'  round {s["round"]}: running immutable public tests',flush=True)
                    result=await tool('run_tests');passed=result['returncode']==0;failure=result
                    (output/f'public_round_{s["round"]}.json').write_text(json.dumps(result,indent=2))
                    trace.emit('verification',round=s['round'],passed=passed,result=result)
            metrics['public_pass']=passed and s.get('applied',False)
            if metrics['public_pass']:
                await tool('discard_checkpoint',snapshot_id=s['checkpoint']);active_checkpoint=None
                return {'done':True,'feedback':compact_feedback(failure),'checkpoint':''}
            if s.get('proposal'):rejected.add(edit_fingerprint(s['proposal']))
            if s.get('candidate_diff_sha'):rejected_diffs.add(s['candidate_diff_sha'])
            rolled_back=False
            if s.get('checkpoint'):
                await tool('restore_sources',snapshot_id=s['checkpoint']);active_checkpoint=None;rolled_back=True
                metrics['rollback_count']+=1;trace.emit('candidate_rolled_back',round=s['round'])
            kind=classify(failure,phase)
            metrics['failure_counts'][kind]=metrics['failure_counts'].get(kind,0)+1
            trace.emit('failure_classified',round=s['round'],failure_type=kind)
            edits=s.get('proposal',{}).get('edits',[])
            info={'round':s['round'],'failure_type':kind,'candidate_rejected':True,
                  'source_restored':True,'hypothesis':s.get('proposal',{}).get('hypothesis',''),
                  'failed_edits':edits,'public_evidence':failure}
            rejection_history.append(info)
            (output/'rejection_history.json').write_text(json.dumps(rejection_history,ensure_ascii=False,indent=2))
            if cfg['targeted_rework']:
                feedback=targeted(rejection_history)
            else:
                feedback=json.dumps({'source_restored':True,'rejection_history':[
                    {**h,'failed_edits':[{k:str(e.get(k,''))[:800] for k in ('path','old','new')} for e in h['failed_edits'][:3]],
                     'public_evidence':compact_feedback(h['public_evidence'],limit=2500)}
                    for h in rejection_history]},ensure_ascii=False)
            if s.get('investigator'):trace.emit('peer_report_invalidated',round=s['round'],reason='Failed public verification')
            if kind=='TEST_INFRASTRUCTURE':
                metrics['infrastructure_failure']=True
                return {'done':True,'feedback':feedback,'investigator':{},'checkpoint':''}
            if s['round']>=rounds or llm.calls>=MAX_CALLS:
                return {'done':True,'feedback':feedback,'investigator':{},'checkpoint':''}
            metrics['rework_count']+=1;trace.emit('rework',round=s['round'],feedback=feedback)
            # Prioritize actual source targets from the failed proposal, not invented file names.
            focus=list(dict.fromkeys(e['path'] for e in edits if isinstance(e,dict) and
                isinstance(e.get('path'),str) and re.fullmatch(r'src/taskflow/[A-Za-z0-9_]+\.py',e['path'])))
            return {'round':s['round']+1,'feedback':feedback,'investigator':{},'checkpoint':'','done':False,
                    'failure_kind':kind,'focus_paths':focus}
        builder=StateGraph(State)
        for name,fn in [('locate',locate),('propose',propose),('apply',apply),('verify',verify)]: builder.add_node(name,fn)
        builder.add_edge(START,'locate'); builder.add_edge('locate','propose'); builder.add_edge('propose','apply'); builder.add_edge('apply','verify')
        builder.add_conditional_edges('verify',lambda s:'finish' if s.get('done') else 'again',{'finish':END,'again':'locate'})
        app=builder.compile()
        try:
            final=await app.ainvoke({'round':1,'feedback':compact_feedback(baseline),'done':False,'error':''},{'recursion_limit':rounds*5+5})
            metrics['status']='public_pass' if metrics['public_pass'] else 'infrastructure_error' if metrics.get('infrastructure_failure') else 'failed'; metrics['last_feedback']=final.get('feedback','')
        except Exception as e:
            if active_checkpoint:
                await tool('restore_sources',snapshot_id=active_checkpoint);active_checkpoint=None
            metrics['status']='error'; metrics['error']=f'{type(e).__name__}: {e}'; trace.emit('run_error',error=metrics['error'])
        diff=await tool('get_diff'); (output/'patch.diff').write_text(diff['diff'])
    # Agent cannot run git commands; harness exports reviewable artifacts outside its tools.
    generated=repo/'tests/agent_generated'
    if generated.exists(): shutil.copytree(generated,output/'regression_tests')
    metrics.update(tokens_accounted=llm.spent,llm_calls=llm.calls,transport_errors=getattr(llm,'transport_errors',0),transport_retries=getattr(llm,'transport_retries',0),seconds=round(time.monotonic()-started,3),diff_sha256=diff['sha256'])
    # Localization is a proposal-to-source proxy, not a manually graded function-level oracle.
    metrics['localization_measure']='declared source target present in retrieved public code'
    metrics['syntax_valid_patch']=bool(diff['diff']) and metrics['candidate_syntax_valid']
    (output/'metrics.json').write_text(json.dumps(metrics,indent=2)); trace.emit('run_end',metrics=metrics)
    (output/'PR.md').write_text('# Proposed repair\n\n'+str(metrics['status'])+'\n\n## Validation\n\n'+metrics.get('last_feedback','')+'\n\nSee patch.diff and events.jsonl. Hidden evaluation, if any, is external and never feeds back into the repair loop.\n')
    return metrics

def main():
    p=argparse.ArgumentParser(); p.add_argument('--repo',required=True); p.add_argument('--issue',required=True); p.add_argument('--output',required=True)
    p.add_argument('--base-url',default=os.environ.get('LLM_BASE_URL','http://127.0.0.1:11434/v1')); p.add_argument('--model',default=os.environ.get('LLM_MODEL','qwen3:8b'))
    p.add_argument('--profile',choices=['A','B','C','D'],default='D'); p.add_argument('--seed',type=int,default=11); p.add_argument('--no-graph',action='store_true'); p.add_argument('--team',action='store_true'); p.add_argument('--rounds',type=int,default=3); p.add_argument('--budget',type=int,default=40000); p.add_argument('--execution',choices=['cloud','docker'],default='docker')
    a=p.parse_args(); r=asyncio.run(repair(a.repo,Path(a.issue).read_text(),a.output,a.base_url,a.model,a.seed,not a.no_graph,a.rounds,a.team,a.execution,a.budget,a.profile)); print(json.dumps(r,indent=2))
if __name__=='__main__': main()
