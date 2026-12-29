"""Public acceptance criteria: cache parameters, upstream values and stable keys."""
from taskflow.cache import ResultCache
from taskflow.models import TaskSpec, Workflow, TaskStatus
from taskflow.runner import TaskRunner

def test_cache_key_contract():
    c=ResultCache()
    a=TaskSpec('n','calc',params={'a':1,'b':2})
    b=TaskSpec('n','calc',params={'b':2,'a':1})
    d=TaskSpec('n','calc',params={'a':1,'b':7})
    assert c.compute_key(a)==c.compute_key(b)
    assert c.compute_key(a)!=c.compute_key(d)
    assert c.compute_key(a,{'p':1})!=c.compute_key(a,{'p':2})

def test_changed_upstream_invalidates_consumer():
    c=ResultCache()
    runner=TaskRunner({'produce':lambda p,u:p['value'],'consume':lambda p,u:u['source']+1},cache=c)
    def workflow(value):
        return Workflow('cache_contract',tasks={'source':TaskSpec('source','produce',params={'value':value}),
              'consumer':TaskSpec('consumer','consume',depends_on=['source'])})
    assert runner.run(workflow(17)).results['consumer'].output==18
    assert runner.run(workflow(17)).results['consumer'].status==TaskStatus.CACHED
    assert runner.run(workflow(29)).results['consumer'].output==30
