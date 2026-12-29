"""Public parallel-state, deterministic-order and fail-fast requirements."""
import time
from taskflow.cache import ResultCache
from taskflow.models import TaskSpec, TaskStatus, Workflow, WorkflowConfig
from taskflow.runner import TaskRunner

def test_nested_objects_are_isolated():
    cache=ResultCache()
    obj={'values':[1]}
    cache.set('demo',obj)
    obj['values'].append(2)
    retrieved=cache.get('demo')
    retrieved['values'].append(3)
    assert cache.get('demo')=={'values':[1]}

def test_handler_mutation_does_not_change_spec_or_upstream():
    def mutate(p,u):
        p['values'].append(5)
        u['source']['values'].append(6)
    w=Workflow('isolation',tasks={'source':TaskSpec('source','produce'),
       'sink':TaskSpec('sink','mutate',depends_on=['source'],params={'values':[3]})})
    report=TaskRunner({'produce':lambda p,u:{'values':[2]},'mutate':mutate}).run(w)
    assert w.tasks['sink'].params=={'values':[3]}
    assert report.results['source'].output=={'values':[2]}

def test_parallel_fail_fast_and_order():
    def fail(p,u):
        time.sleep(0.06)
        raise ValueError('failure')
    def ok(p,u):return 1
    w=Workflow('parallel',tasks={'a':TaskSpec('a','fail'),'b':TaskSpec('b','ok'),
        'c':TaskSpec('c','ok',depends_on=['b'])})
    r=TaskRunner({'fail':fail,'ok':ok},config=WorkflowConfig(max_workers=2,fail_fast=True)).run(w)
    assert r.execution_order==['a','b','c']
    assert r.results['c'].status==TaskStatus.SKIPPED
