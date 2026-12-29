"""Meaningful invariants: patch transactions, oracle isolation and bounded repair."""
import asyncio,importlib,json,os,subprocess,sys
from pathlib import Path
import pytest
from crew.graph import build,retrieve

@pytest.fixture
def server(tmp_path,monkeypatch):
    root=tmp_path/'repo';(root/'src/taskflow').mkdir(parents=True);(root/'tests').mkdir();(root/'workflows').mkdir()
    (root/'src/taskflow/a.py').write_text('def alpha():\n    return 1\n\ndef beta():\n    return alpha()\n')
    (root/'tests/test_a.py').write_text('def test_a():\n    assert True\n')
    (root/'.canary_secret.txt').write_text('test-only-sentinel')
    monkeypatch.setenv('CREW_REPO',str(root)); monkeypatch.setenv('CREW_CLOUD_ACK','1')
    import crew.mcp_server as m
    return importlib.reload(m),root

def test_protected_paths_symlinks_and_test_edit(server,tmp_path):
    m,root=server
    for p in ['../hidden_tests/x.py','.canary_secret.txt','.git/config','/etc/passwd']:
        with pytest.raises(ValueError):m.safe_path(p)
    outside=tmp_path/'outside';outside.write_text('private');(root/'src/taskflow/link.py').symlink_to(outside)
    with pytest.raises(ValueError):m.read_file('src/taskflow/link.py')
    with pytest.raises(ValueError):m.apply_edits([{'path':'tests/test_a.py','old':'True','new':'False'}])

def test_patch_transaction_rolls_back_all_files(server):
    m,root=server; p=root/'src/taskflow/a.py';original=p.read_text()
    with pytest.raises(ValueError):m.apply_edits([{'path':'src/taskflow/a.py','old':'return 1','new':'return 2'},{'path':'src/taskflow/a.py','old':'not present','new':'pass'}])
    assert p.read_text()==original
    with pytest.raises(SyntaxError):m.apply_edits([{'path':'src/taskflow/a.py','old':'return 1','new':'return ('}])
    assert p.read_text()==original

def test_real_ast_graph_neighbors_are_used(server):
    m,root=server;g,chunks=build(root)
    assert any(d['kind']=='calls' for _,_,d in g.edges(data=True))
    a=retrieve(root,'alpha',True);b=retrieve(root,'alpha',False)
    assert a['relations'] and a['graph'] is not None
    assert not b['relations'] and b['graph'] is None
    assert any('return alpha()' in c['code'] for c in a['chunks'])

def test_budget_prevents_network_call(tmp_path):
    from crew.model import Model,BudgetExceeded
    from crew.trace import Trace
    model=Model(Trace(tmp_path/'events.jsonl'),'http://127.0.0.1:1/v1','test',budget=1)
    with pytest.raises(BudgetExceeded):asyncio.run(model.ask('system','user'))
    assert model.calls==0

@pytest.mark.parametrize('fixed',[False,True])
@pytest.mark.cloud_sandbox
def test_mcp_protocol_and_rework_with_explicit_test_double(server,tmp_path,monkeypatch,fixed):
    """Protocol integration. A scripted responder tests control flow, not model success."""
    m,repo=server
    (repo/'src/taskflow/__init__.py').write_text('')
    if fixed:(repo/'tests/test_reported_behavior.py').write_text('def test_fixed_contract():\n    assert True\n')
    (repo/'tests/test_a.py').write_text('from taskflow.a import alpha\ndef test_a():\n    assert alpha()==3\n')
    for cmd in [['git','init','-b','main'],['git','config','user.name','Unit Test'],['git','config','user.email','test@example.invalid'],['git','add','.'],['git','commit','-m','test fixture']]:subprocess.run(cmd,cwd=repo,check=True,capture_output=True)
    import crew.runner as runner
    class ScriptedTestDouble:
        def __init__(self,*args,**kw):self.spent=0;self.calls=0
        async def ask(self,*args,**kw):
            self.calls+=1
            return {'hypothesis':'test double: bounded rework','targets':['src/taskflow/a.py'],'edits':[{'path':'src/taskflow/a.py','old':'return 1','new':f'return {self.calls+1}'}],'regression_test':{'name':'test_added.py','content':'def test_added():\n    assert 2+2==4\n'} if self.calls==1 else None}
    monkeypatch.setattr(runner,'Model',ScriptedTestDouble)
    result=asyncio.run(runner.repair(repo,'alpha should return 3',tmp_path/'run','http://127.0.0.1:1/v1','SCRIPTED_TEST_DOUBLE',graph=True,rounds=3,execution='cloud'))
    assert result['public_pass'] and result['rework_count']==1 and result['patch_count']==2
    assert not (repo/'tests/agent_generated/test_added.py').exists()
    rows=[json.loads(line) for line in (tmp_path/'run/events.jsonl').read_text().splitlines()]
    assert any(r['kind']=='mcp_initialize' and r['transport']=='stdio' for r in rows)
    assert any(r['kind']=='rework' for r in rows)
    assert any(r['kind']=='candidate_rolled_back' for r in rows)
    assert any(r['kind']=='context_selection' and r['graph_consumed'] for r in rows)

def test_local_oracle_requires_docker_and_mirrors_layout(tmp_path,monkeypatch):
    from types import SimpleNamespace
    from crew.experiment import evaluator
    repo=tmp_path/'candidate';(repo/'src').mkdir(parents=True);(repo/'src/probe.py').write_text('x=1')
    hidden=tmp_path/'hidden_tests';hidden.mkdir();(hidden/'test_contract.py').write_text('def test_ok():\n    assert True\n')
    calls=[]
    def capture(cmd,**kwargs):
        calls.append(cmd)
        if cmd[:3]==['docker','rm','-f']:
            return SimpleNamespace(returncode=0,stdout='',stderr='')
        assert cmd[:2]==['docker','run'] and '--rm' in cmd
        assert '--network=none' in cmd and '--read-only' in cmd
        mount=cmd[cmd.index('--mount')+1]
        stage=Path(mount.split('src=',1)[1].split(',dst=',1)[0])
        assert (stage/'target_repo/src/probe.py').exists()
        assert (stage/'hidden_tests/test_contract.py').exists()
        return SimpleNamespace(returncode=0,stdout='test fixture only',stderr='')
    monkeypatch.setattr(subprocess,'run',capture)
    result=evaluator(repo,hidden/'test_contract.py',tmp_path/'oracle.json')
    assert result['execution']=='docker' and len(calls)==2


def test_noop_edits_and_cancelling_transactions_are_rejected(server):
    m, root = server
    path = root/'src/taskflow/a.py'
    original = path.read_text()
    with pytest.raises(ValueError, match='No-op'):
        m.apply_edits([{'path':'src/taskflow/a.py','old':'return 1','new':'return 1'}])
    with pytest.raises(ValueError, match='ANCHOR_NOT_FOUND'):
        m.apply_edits([{'path':'src/taskflow/a.py','old':'return 1','new':'return 2'},
                       {'path':'src/taskflow/a.py','old':'return 2','new':'return 1'}])
    assert path.read_text() == original


def test_source_checkpoint_does_not_restore_tests(server):
    m,root=server
    original=(root/'src/taskflow/a.py').read_bytes()
    public=(root/'tests/test_a.py').read_bytes()
    snap=m.checkpoint_sources()
    m.apply_edits([{'path':'src/taskflow/a.py','old':'return 1','new':'return 9'}])
    m.restore_sources(snap['snapshot_id'])
    assert (root/'src/taskflow/a.py').read_bytes()==original
    assert (root/'tests/test_a.py').read_bytes()==public
    with pytest.raises(ValueError,match='Unknown'):m.restore_sources(snap['snapshot_id'])
