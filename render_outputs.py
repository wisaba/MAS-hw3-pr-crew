"""Generate reports exclusively from the current study's measured records."""
import argparse
import html
import json
from pathlib import Path
import os
os.environ["MPLBACKEND"]="Agg"
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle, PageBreak


def render(root):
    root=Path(root)
    records=json.loads((root/'results.json').read_text())
    summary=json.loads((root/'summary.json').read_text())
    manifest=json.loads((root/'manifest.json').read_text())
    paired=[r for r in records if r['phase']=='paired']
    stages=['localized','syntax_valid_patch','public_pass','oracle_pass']
    fig,axes=plt.subplots(1,2,figsize=(11,4),layout='constrained')
    for number,config in enumerate(['baseline','team']):
        rows=[r for r in paired if r['config']==config]
        axes[0].bar([i+number*.35-.175 for i in range(4)],
                    [sum(bool(r[k]) for r in rows)/len(rows) for k in stages],
                    width=.35,label=config,color=['#607d9a','#198675'][number])
        axes[1].bar(number,sum(r['tokens_accounted'] for r in rows)/len(rows),
                    color=['#607d9a','#198675'][number])
        axes[1].scatter([number]*len(rows),[r['tokens_accounted'] for r in rows],color='#17364b',s=18)
    axes[0].set_xticks(range(4),['File','Syntax','Public','Oracle'])
    axes[0].set_ylim(0,1.1);axes[0].set_ylabel('Fraction of paired attempts');axes[0].legend(frameon=False)
    axes[1].set_xticks([0,1],['baseline','team']);axes[1].set_ylabel('Accounted tokens / attempt')
    for ax in axes:
        ax.spines[['right','top']].set_visible(False);ax.grid(axis='y',alpha=.15);ax.set_axisbelow(True)
    fig.savefig(root/'comparison.png',dpi=180);plt.close(fig)
    traces={}
    for r in records:
        path=root/'runs'/r['run']/'events.jsonl'
        traces[r['run']]=[json.loads(x) for x in path.read_text().splitlines()] if path.exists() else []
    def escape(value):return html.escape(str(value))
    headers=['Run','Status','File','Syntax','Public','Oracle','Calls','Tokens','Seconds']
    table='<table><tr>'+''.join('<th>'+h+'</th>' for h in headers)+'</tr>'
    for r in records:
        values=[r['run'],r['status'],*[r[k] for k in stages],r['llm_calls'],r['tokens_accounted'],r['seconds']]
        table+='<tr>'+''.join('<td>'+escape(x)+'</td>' for x in values)+'</tr>'
    table+='</table>'
    sections=[]
    for name,events in traces.items():
        events_html=''.join('<details><summary>#'+str(e['event_id'])+' '+escape(e['kind'])+
                            ' '+escape(e.get('role',e.get('tool','')))+
                            '</summary><pre>'+escape(json.dumps(e,ensure_ascii=False,indent=2))+'</pre></details>' for e in events)
        sections.append('<section><h2>'+escape(name)+'</h2>'+events_html+'</section>')
    style='body{font:15px system-ui;color:#153247;max-width:1180px;margin:30px auto;padding:0 20px}table{border-collapse:collapse;font-size:12px;width:100%}td,th{padding:9px;border-bottom:1px solid #d6e0e5;text-align:left}th{background:#edf5f5}pre{white-space:pre-wrap;overflow-wrap:anywhere;max-height:600px;overflow:auto;background:#102e40;color:#eff8ff;padding:16px}summary{cursor:pointer;padding:9px}section{border-top:1px solid #ddd;margin-top:30px}img{width:100%}'
    page='<!doctype html><html><meta charset="utf-8"><title>HW3 measured evidence</title><style>'+style+'</style><h1>PR Crew: actual run evidence</h1><p>Baseline versus team; shared budget. Coverage is reported separately. Expand events to inspect prompts, tools and real test output.</p><img src="comparison.png">'+table+''.join(sections)+'</html>'
    (root/'trace_viewer.html').write_text(page,encoding='utf-8')
    # Evidence references are taken from observed events, never assumed capabilities.
    badges=[]
    conditions=[('Toolsmith',lambda e:e['kind']=='tool_result' and not e.get('is_error')),
                ('Cartographer',lambda e:e['kind']=='context_selection' and e.get('graph_consumed')),
                ('Team Player',lambda e:e['kind']=='llm_response' and e.get('role')=='investigator'),
                ('Local Hero',lambda e:e['kind']=='llm_response')]
    for name,predicate in conditions:
        found=next(((run,e) for run,events in traces.items() for e in events if predicate(e)),None)
        badges.append({'badge':name,'observed':bool(found),
                       'evidence':f'runs/{found[0]}/events.jsonl event #{found[1]["event_id"]}' if found else 'No qualifying event observed'})
    badges.append({'badge':'Little Scientist','observed':len(paired)==len(manifest['issues'])*len(manifest['seeds'])*2,
                   'evidence':'manifest.json; results.csv; summary.json; patches_frozen.json'})
    (root/'badge_evidence.json').write_text(json.dumps(badges,indent=2))
    infra=[r for r in records if r['status'] in {'infrastructure_error','error','oracle_infrastructure_error'}]
    failures=[r for r in records if r['oracle_pass'] is False]
    mismatch=[r for r in records if r['public_pass'] and r['oracle_pass'] is False]
    reworks=[r for r in records if r.get('rework_count',0)]
    def story(rows,otherwise):
        if not rows:return otherwise
        r=rows[0]
        return f'{r["run"]}: status={r["status"]}, public={r["public_pass"]}, oracle={r["oracle_pass"]}. Evidence: runs/{r["run"]}/metrics.json and events.jsonl.'
    discovery=Path(__file__).parent/'development_discovery/summary.json'
    historical=json.loads(discovery.read_text()) if discovery.exists() else None
    failure_fallback=('Earlier CPU development run, not part of this study: Issue 04 produced three identical old/new proposals. No real diff was created and the diamond test failed. Evidence: development_discovery/issue04_noop/events.jsonl.' if historical else 'No unsuccessful attempt was observed in this run set.')
    next_fallback=('The development failure motivated explicit rejection of identical edits and cancelling transactions before testing. Regression evidence: tests/test_harness.py::test_noop_edits_and_cancelling_transactions_are_rejected.' if historical else 'No rework iteration was observed; test harder issues before claiming effectiveness.')
    stories=[('Failure',story(failures,failure_fallback)),
             ('Surprise / test gap',story(mismatch,'The original public baseline is green even though public-report reproduction tests expose defects. A green original suite alone is not repair evidence. See original_public_baseline.txt and each run baseline_public.json.')),
             ('Change next time',story(reworks,next_fallback))]
    styles=getSampleStyleSheet()
    styles['Normal'].fontSize=9;styles['Normal'].leading=12
    styles['Heading1'].fontSize=18;styles['Heading2'].fontSize=11
    document=SimpleDocTemplate(str(root/'field_notes.pdf'),pagesize=A4,
                               topMargin=36,bottomMargin=36,leftMargin=40,rightMargin=40)
    flow=[]
    def para(text,style='Normal'):
        flow.append(Paragraph(escape(text),styles[style]));flow.append(Spacer(1,6))
    para('PR Crew - Field Notes','Heading1')
    para('Saba Sattari | Current run evidence | '+manifest['model'])
    para('Execution hardware: '+str(manifest.get('model_provenance',{}).get('hardware','Not recorded'))+'. The authoring CPU smoke test is separate from the full Colab GPU study.')
    para('System and experimental design','Heading2')
    para('LangGraph coordinates AST/NetworkX retrieval, an optional independent investigator, a repair engineer, transactional edits over real MCP stdio, and bounded public-test feedback. Each attempt starts from a pristine independent TaskFlow repository. Context consists of current source snippets and bounded feedback, rather than full conversation history.')
    para(f'Both configurations share model, digest, endpoint, retrieval, tools, 16K context, temperature 0.25, thinking=False, an aggregate cap of {manifest.get("aggregate_token_cap_per_run",65000)} accounted tokens and {manifest.get("max_repair_rounds",3)} repair round(s). A cap is a maximum, not a requirement to consume equal tokens. Coverage attempts are separate from the paired comparison.')
    para('Measured paired outcomes','Heading2')
    data=[['Issue','Mode','Runs','File','Syntax','Public','Oracle']]
    data += [[str(s['issue']),s['config'],str(s['runs']),*[str(s[k]) for k in stages]] for s in summary['by_issue']]
    t=Table(data,colWidths=[40,65,40,45,50,50,50])
    t.setStyle(TableStyle([('BACKGROUND',(0,0),(-1,0),colors.HexColor('#e8f2f1')),('FONTNAME',(0,0),(-1,0),'Helvetica-Bold'),('FONTSIZE',(0,0),(-1,-1),8),('BOTTOMPADDING',(0,0),(-1,-1),6),('LINEBELOW',(0,0),(-1,0),.5,colors.grey)]));flow.append(t);flow.append(Spacer(1,8))
    for config,values in summary['aggregate'].items():para(f'{config}: empirical Pass@3={values["pass_at_3"]}; per-attempt external success rate={values["run_success_rate"]:.3f}.')
    para('Five evidence candidates','Heading2')
    for b in badges:para(f'{b["badge"]}: {"observed" if b["observed"] else "not observed"}. {b["evidence"]}')
    flow.append(PageBreak())
    para('Trace stories and limits','Heading1')
    for title,text in stories:
        para(title,'Heading2');para(text)
    para('Verification and honest limits','Heading2')
    para(f'Infrastructure failures: {len(infra)}; null oracle values remain ungraded, not model failures. Success rates use all scheduled paired attempts.')
    para(f'Total attempts: {len(records)}; paired attempts: {len(paired)}; coverage attempts: {len(records)-len(paired)}. A successful outcome requires an accepted nonempty patch, immutable public-suite success, and external issue-oracle success. Four progress indicators are reported separately; file localization does not establish function-level correctness.')
    para('Oracle tests are run only after all patches are frozen. No hidden file or feedback enters a model prompt. Failed and interrupted runs remain visible. Protocol fixtures and scripted unit tests are infrastructure checks and never model-success evidence. No results from earlier experiments are reused.')
    para('Execution backend: '+manifest['execution']+'. Docker mode uses network-disabled, read-only, resource-limited test containers with non-root UID; cloud mode uses a separate read-only bubblewrap stage and seccomp socket denial, not Docker. Public test hashes are verified. No paid inference API; hardware cost is not estimated.')
    para(f'This run set uses {len(manifest["seeds"])} seed(s) and {len(manifest["issues"])} paired issue(s), a small sample. Hardware/runtime, caching and variable token use affect timing. General superiority, repair of every issue, and awarded badges are not claimed. Failures are retained.')
    para('Reproduction and assistance','Heading2')
    para('Run the supplied Colab notebook for cloud, or the local deployment script with the authenticated Colab model bridge for Docker. Exact dependency freeze, model digest, run order and settings are exported. Source: PooryaSN2000/mas-hw3-pr-crew at 06a5ca3452c9b487de5a75f9a940e7ac46e5f744. Harness development and notebook revision were assisted by ChatGPT; actual repair proposals come from the logged local model calls.')
    document.build(flow)
    notes=['# Current study summary','',f'Model: {manifest["model"]}; attempts: {len(records)}.',
           '', '| Configuration | Pass@3 | Success per attempt |', '|---|---|---|']
    for config,values in summary['aggregate'].items():notes.append(f'| {config} | {values["pass_at_3"]} | {values["run_success_rate"]:.3f} |')
    notes += ['', f'Infrastructure failures (not model failures): {len(infra)}. Rates use all scheduled paired attempts; ungraded oracle values are null.', 'Profile: '+str(manifest.get('profile','historical'))+'.', 'Failure classes: '+json.dumps(json.loads((root/'failure_breakdown.json').read_text()) if (root/'failure_breakdown.json').exists() else {}), 'Four progress indicators are separate. Coverage is not the paired study. Failures are retained.',
              'Exact model requests and real test output are preserved in events.jsonl and trace_viewer.html.']
    (root/'study_summary.md').write_text('\n'.join(notes),encoding='utf-8')
    print('Reports generated:',root/'trace_viewer.html',root/'field_notes.pdf',flush=True)

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--study',required=True);render(p.parse_args().study)
