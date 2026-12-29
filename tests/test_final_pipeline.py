"""Infrastructure-only fixtures; never counted as model repair results."""
import asyncio
import json
from types import SimpleNamespace
import pytest
from crew.model import Model
from crew.trace import Trace


def test_native_client_rejects_truncation_and_disables_thinking(tmp_path, monkeypatch):
    seen = []
    class Response:
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def __iter__(self):
            yield json.dumps({'message': {'content': '{"edits":[]}'}, 'done': True,
                              'done_reason': 'length', 'prompt_eval_count': 10,
                              'eval_count': 3}).encode()
    class Opener:
        def open(self, request, timeout):
            seen.append(json.loads(request.data))
            return Response()
    monkeypatch.setattr('urllib.request.build_opener', lambda *args: Opener())
    client = Model(Trace(tmp_path/'events.jsonl'), 'http://127.0.0.1:1/v1', 'FIXTURE_ONLY')
    with pytest.raises(ValueError, match='Truncated'):
        asyncio.run(client.ask('system', 'user'))
    assert seen[0]['think'] is False
    assert seen[0]['options']['num_predict'] == 4096
    assert client.spent == 13


def test_freeze_before_oracle_and_resume(tmp_path, monkeypatch):
    import crew.study as study
    package = tmp_path/'package'
    starter = package/'vendor/starter'
    (starter/'target_repo/src/taskflow').mkdir(parents=True)
    (starter/'target_repo/tests').mkdir()
    (starter/'issues').mkdir()
    (starter/'hidden_tests').mkdir()
    (package/'config/reproductions').mkdir(parents=True)
    (starter/'target_repo/src/taskflow/a.py').write_text('value=1\n')
    (starter/'target_repo/tests/test_a.py').write_text('def test_a():\n    assert True\n')
    for i in [1, 4]:
        (starter/f'issues/ISSUE-{i:02d}-fixture.md').write_text('Infrastructure fixture only')
        (starter/f'hidden_tests/test_issue_{i:02d}.py').write_text('def test_fixture(): pass\n')
    (package/'config/prompts.json').write_text('{}')
    (package/'model_provenance.json').write_text('{"model":"FIXTURE_ONLY","digest":"fixture"}')
    monkeypatch.setattr(study, 'PACKAGE', package)
    order = []
    async def fake_repair(repo, issue, output, *args):
        output.mkdir()
        (output/'events.jsonl').write_text('')
        order.append('repair')
        return {'localized': False, 'syntax_valid_patch': False, 'public_pass': False,
                'oracle_pass': None, 'tokens_accounted': 0, 'llm_calls': 0,
                'rework_count': 0, 'seconds': 0, 'status': 'fixture_failed'}
    def fake_oracle(repo, file, out, execution):
        assert len(order) == 4 and all(x == 'repair' for x in order)
        assert (tmp_path/'out/patches_frozen.json').exists()
        result = {'passed': False, 'returncode': 1, 'output': 'Infrastructure fixture only'}
        out.write_text(json.dumps(result))
        return result
    monkeypatch.setattr(study, 'repair', fake_repair)
    monkeypatch.setattr(study, 'evaluator', fake_oracle)
    a = SimpleNamespace(output=str(tmp_path/'out'), issues=[1, 4], seeds=[11],
                        coverage=False, model='FIXTURE_ONLY', rounds=3, budget=65000,
                        execution='cloud', base_url='http://127.0.0.1:1/v1')
    asyncio.run(study.experiment(a))
    rows = json.loads((tmp_path/'out/results.json').read_text())
    assert len(rows) == 4 and all(not x['oracle_pass'] for x in rows)
    assert all((tmp_path/'out/runs'/r['run']/'attempt.bundle').exists() for r in rows)
    asyncio.run(study.experiment(a))
    assert len(order) == 4
    summary = json.loads((tmp_path/'out/summary.json').read_text())
    assert summary['aggregate']['baseline']['pass_at_3'] is None
    import shutil
    repo=tmp_path/'out/workspaces'/rows[0]['run']
    shutil.rmtree(repo)
    asyncio.run(study.experiment(a))
    assert (repo/'src/taskflow/a.py').read_text()=='value=1\n'
    assert len(order)==4
    (repo/'src/taskflow/a.py').write_text('value=99\n')
    with pytest.raises(RuntimeError,match='Workspace not at clean'):
        asyncio.run(study.experiment(a))
    (repo/'src/taskflow/a.py').write_text('value=1\n')
    oracle=tmp_path/'out/runs'/rows[0]['run']/'external_oracle.json'
    oracle.write_text('{"passed":true,"returncode":0}')
    with pytest.raises(RuntimeError,match='Cached oracle evidence changed'):
        asyncio.run(study.experiment(a))
    assert len(order)==4


def test_authenticated_proxy_blocks_missing_key(monkeypatch):
    from fastapi.testclient import TestClient
    import optional_tunnel
    monkeypatch.setenv('PROXY_API_KEY', 'fixture-secret')
    with TestClient(optional_tunnel.app) as client:
        assert client.get('/v1/models').status_code == 401
        assert client.post('/v1/chat/completions', json={}).status_code == 401
        assert client.get('/health').json() == {'ready': True}


def test_model_call_cap_and_shared_token_budget(tmp_path):
    from crew.model import BudgetExceeded
    client = Model(Trace(tmp_path/'events.jsonl'), 'http://127.0.0.1:1/v1', 'FIXTURE_ONLY')
    client.calls = 4
    with pytest.raises(BudgetExceeded, match='Four model calls'):
        asyncio.run(client.ask('system', 'user', role='investigator'))
    client.calls = 0
    client.spent = client.limit - 1
    with pytest.raises(BudgetExceeded):
        asyncio.run(client.ask('system', 'user', role='engineer'))
    assert client.calls == 0


def test_localization_distinguishes_declared_metadata_from_actual_edit_path():
    from crew.study import localization
    events=[{'kind':'proposal','proposal':{'targets':['src/taskflow/file.py'],
              'edits':[{'path':'src/taskflow/runner.py','old':'a','new':'b'}]}}]
    result=localization(events,1)
    assert result['localized'] and result['edit_target_correct']
    assert not result['declared_target_correct']
    assert not localization(events,4)['localized']
