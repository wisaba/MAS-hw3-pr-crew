"""Public reproductions: diamond DAG and true cycle, based only on the report."""
import pytest
from taskflow.models import Workflow,TaskSpec,CycleDetectedError
from taskflow.graph import WorkflowGraph

def workflow(edges):
    return Workflow(name='diamond',tasks={n:TaskSpec(name=n,command='echo',depends_on=deps) for n,deps in edges.items()})

def test_diamond_is_acyclic():
    wf=workflow({'root':[],'left':['root'],'right':['root'],'merge':['left','right']})
    order=WorkflowGraph(wf).topological_sort()
    assert order.index('root')<order.index('left')<order.index('merge')
    assert order.index('right')<order.index('merge')

def test_real_cycle_still_rejected():
    with pytest.raises(CycleDetectedError):
        WorkflowGraph(workflow({'a':['b'],'b':['a']})).topological_sort()
