"""Public reproductions for both parser requirements, independent of oracle tests."""
import pytest
from taskflow.parser import parse_workflow
from taskflow.models import WorkflowParseError

def test_inline_comments_in_all_directives():
    wf=parse_workflow('''workflow: sync # workflow comment

task fetch: # header comment
  command: echo # command comment
  param message=sync_payload # parameter comment

task finish:
  command: echo
  depends_on: fetch # dependency comment
''')
    assert wf.name=='sync'
    assert wf.tasks['fetch'].command=='echo'
    assert wf.tasks['fetch'].params['message']=='sync_payload'
    assert wf.tasks['finish'].depends_on==['fetch']

def test_duplicate_names_raise():
    with pytest.raises(WorkflowParseError):
        parse_workflow('''workflow: dup
task same:
  command: echo
task same:
  command: echo
''')
