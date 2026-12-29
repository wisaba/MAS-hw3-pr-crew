import os,pytest

def pytest_configure(config):
    config.addinivalue_line('markers','cloud_sandbox: needs actual bubblewrap and seccomp')

def pytest_collection_modifyitems(config,items):
    targets=[item for item in items if item.get_closest_marker('cloud_sandbox')]
    if not targets:return
    from crew.cloud_sandbox import preflight
    prior=os.environ.get('CREW_CLOUD_ACK')
    try:
        os.environ['CREW_CLOUD_ACK']='1';preflight()
    except Exception as exc:
        for item in targets:item.add_marker(pytest.mark.skip(reason=str(exc)))
    finally:
        if prior is None:os.environ.pop('CREW_CLOUD_ACK',None)
        else:os.environ['CREW_CLOUD_ACK']=prior
