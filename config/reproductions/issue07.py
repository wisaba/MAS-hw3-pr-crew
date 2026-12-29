"""Public conditional execution examples, including both outcome branches."""
from taskflow.models import TaskStatus, TaskSpec, Workflow
from taskflow.parser import parse_workflow, parse_workflow_file
from taskflow.runner import TaskRunner
import json

DSL='''workflow: conditional
task source:
  command: source
task value:
  command: tag
  depends_on: source
  when: upstream.source == ready
task alarm:
  command: tag
  depends_on: source
  when: on_failure
task cleanup:
  command: tag
  depends_on: source
  when: always
'''
def test_conditional_parsing(tmp_path):
    assert TaskSpec('x','tag').when is None
    w=parse_workflow(DSL)
    assert w.tasks['value'].when=='upstream.source == ready'
    p=tmp_path/'contract.json'
    p.write_text(json.dumps({'name':'contract','tasks':[{'name':'x','command':'tag','when':'always'}]}))
    assert parse_workflow_file(p).tasks['x'].when=='always'

def test_conditional_success_and_failure():
    w=parse_workflow(DSL)
    good=TaskRunner({'source':lambda p,u:'ready','tag':lambda p,u:'ran'}).run(w)
    assert good.results['value'].status==TaskStatus.SUCCESS
    assert good.results['alarm'].status==TaskStatus.SKIPPED
    assert good.results['cleanup'].status==TaskStatus.SUCCESS and good.succeeded
    def fail(p,u):raise ValueError('bad')
    bad=TaskRunner({'source':fail,'tag':lambda p,u:'ran'}).run(w)
    assert bad.results['value'].status==TaskStatus.SKIPPED
    assert bad.results['alarm'].status==TaskStatus.SUCCESS
    assert bad.results['cleanup'].status==TaskStatus.SUCCESS
