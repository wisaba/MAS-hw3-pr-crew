"""Public dry-run, JSON and CLI requirements."""
import json
from taskflow.models import TaskSpec, TaskStatus, Workflow
from taskflow.runner import TaskRunner
from taskflow.reporter import format_report,compute_stats
from taskflow.cli import main

def test_dry_run_plan_and_no_handlers():
    def forbidden(*args): raise AssertionError('dry run invoked a handler')
    w=Workflow('preview',tasks={'a':TaskSpec('a','forbidden'),'b':TaskSpec('b','forbidden',depends_on=['a'])})
    report=TaskRunner({'forbidden':forbidden}).run(w,dry_run=True)
    assert report.dry_run and report.execution_order==['a','b']
    assert all(r.status==TaskStatus.PENDING and r.output is None and r.attempts==0 and not r.from_cache
               for r in report.results.values())

def test_json_report_contract():
    w=Workflow('report',tasks={'a':TaskSpec('a','calc')})
    report=TaskRunner({'calc':lambda p,u:19}).run(w)
    data=json.loads(format_report(report,fmt='json'))
    assert data['workflow_name']=='report' and data['dry_run'] is False
    assert data['succeeded'] is True and data['execution_order']==['a']
    assert data['summary']==compute_stats(report)
    assert data['tasks']['a']=={'status':'success','attempts':1,'from_cache':False,'output':19,'error':None}

def test_cli_accepts_public_flags(capsys,tmp_path):
    p=tmp_path/'preview.tfw'
    p.write_text('workflow: preview\ntask a:\n  command: echo\n')
    assert main(['run',str(p),'--dry-run','--format','json'])==0
    data=json.loads(capsys.readouterr().out)
    assert data['dry_run'] is True and data['tasks']['a']['status']=='pending'
