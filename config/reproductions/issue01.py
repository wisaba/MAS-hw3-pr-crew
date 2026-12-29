"""Public reproduction derived only from ISSUE-01's stated contract."""
from taskflow.models import TaskSpec,TaskStatus
from taskflow.runner import TaskRunner
from taskflow.hooks import HookManager,HookEvent

def test_retry_contract_three_attempts():
    calls=[]
    def flaky(params,upstream):
        calls.append(1)
        if len(calls)<3: raise RuntimeError('transient')
        return 'ok'
    result=TaskRunner({'flaky':flaky})._execute_with_retries(TaskSpec(name='flaky',command='flaky',max_retries=2),{})
    assert result.status==TaskStatus.SUCCESS
    assert result.attempts==3
    assert len(calls)==3

def test_retry_zero_is_one_attempt():
    calls=[]
    def bad(params,upstream):calls.append(1);raise RuntimeError('failure')
    result=TaskRunner({'bad':bad})._execute_with_retries(TaskSpec(name='bad',command='bad',max_retries=0),{})
    assert len(calls)==1
    assert result.attempts==1


def test_retry_notifications_match_attempt_boundaries():
    for retries in (0, 1, 2):
        calls, events = [], []
        hooks = HookManager()
        hooks.subscribe(HookEvent.ON_RETRY,
                        lambda event, payload: events.append((payload['attempt'], len(calls))))
        def fail(params, upstream):
            calls.append(1)
            raise RuntimeError('transient')
        runner = TaskRunner({'fail': fail}, hooks=hooks)
        result = runner._execute_with_retries(
            TaskSpec(name='fail', command='fail', max_retries=retries), {})
        assert len(calls) == retries + 1
        assert result.attempts == retries + 1
        assert result.status == TaskStatus.FAILED
        assert events == [(i, i) for i in range(1, retries + 1)]
