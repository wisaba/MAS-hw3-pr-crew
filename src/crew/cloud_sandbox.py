"""Fail-closed Linux test sandbox. No host home, credentials, writable source or sockets."""
import ctypes, ctypes.util, errno, os, shutil, subprocess, sys, tempfile, time
from pathlib import Path

PUBLIC=('src','tests','workflows','docs','pyproject.toml','README.md')

def stage_public(repo, dest):
    dest.mkdir()
    for name in PUBLIC:
        src=Path(repo)/name
        if src.is_symlink(): raise ValueError('Symlink in public inputs')
        if src.is_dir():
            if any(p.is_symlink() for p in src.rglob('*')): raise ValueError('Symlink in public inputs')
            shutil.copytree(src,dest/name,ignore=shutil.ignore_patterns('__pycache__','.pytest_cache','.git'))
        elif src.is_file(): shutil.copyfile(src,dest/name)

def filter_fd(f):
    lib=ctypes.CDLL(ctypes.util.find_library('seccomp') or 'libseccomp.so.2',use_errno=True)
    lib.seccomp_init.argtypes=[ctypes.c_uint32];lib.seccomp_init.restype=ctypes.c_void_p
    lib.seccomp_syscall_resolve_name.argtypes=[ctypes.c_char_p];lib.seccomp_syscall_resolve_name.restype=ctypes.c_int
    lib.seccomp_rule_add.argtypes=[ctypes.c_void_p,ctypes.c_uint32,ctypes.c_int,ctypes.c_uint];lib.seccomp_rule_add.restype=ctypes.c_int
    lib.seccomp_export_bpf.argtypes=[ctypes.c_void_p,ctypes.c_int];lib.seccomp_export_bpf.restype=ctypes.c_int
    lib.seccomp_release.argtypes=[ctypes.c_void_p]
    ctx=lib.seccomp_init(0x7fff0000)
    if not ctx: raise RuntimeError('seccomp initialization failed')
    try:
        for name in ('socket','socketpair','mount','umount2','pivot_root','unshare','setns','ptrace','bpf','io_uring_setup','io_uring_enter','io_uring_register','open_by_handle_at','userfaultfd','process_vm_readv','process_vm_writev','mknod','mknodat','fsopen','fsconfig','fsmount','move_mount','open_tree','mount_setattr'):
            nr=lib.seccomp_syscall_resolve_name(name.encode())
            if nr<0:
                if name in ('socket','socketpair'): raise RuntimeError('Missing mandatory syscall filter')
                continue
            if lib.seccomp_rule_add(ctx,0x50000|errno.EPERM,nr,0)!=0: raise RuntimeError('seccomp rule failed: '+name)
        if lib.seccomp_export_bpf(ctx,f.fileno())!=0: raise RuntimeError('seccomp export failed')
        f.seek(0)
    finally: lib.seccomp_release(ctx)

def execute(stage,workdir,pythonpath,args,timeout):
    start=time.monotonic()
    try:
        if not shutil.which('bwrap'): raise RuntimeError('bubblewrap unavailable')
        prefix=Path(sys.base_prefix).resolve()
        cmd=['bwrap','--unshare-user','--disable-userns','--unshare-pid','--unshare-ipc',
             '--die-with-parent','--new-session','--cap-drop','ALL']
        for p in ('/usr','/lib','/lib64','/bin','/sbin'):
            if Path(p).exists(): cmd+=['--ro-bind',p,p]
        if not prefix.is_relative_to('/usr') and not prefix.is_relative_to('/lib'):
            cmd+=['--ro-bind',str(prefix),str(prefix)]
        # Bind only the dedicated environment, not the project or home.
        executable=sys.executable
        if sys.prefix!=sys.base_prefix:
            cmd+=['--ro-bind',str(Path(sys.prefix).resolve()),'/venv']
            executable='/venv/bin/python'
        cmd+=['--proc','/proc','--dev','/dev','--tmpfs','/tmp','--ro-bind',str(Path(stage).resolve()),'/evaluation',
              '--chdir',workdir,'--clearenv','--setenv','PATH','/venv/bin:/usr/bin:/bin',
              '--setenv','HOME','/tmp','--setenv','TMPDIR','/tmp','--setenv','PYTHONPATH',pythonpath,
              '--setenv','PYTHONNOUSERSITE','1','--setenv','PYTHONUNBUFFERED','1',
              '--setenv','PYTHONDONTWRITEBYTECODE','1','--setenv','PYTEST_DISABLE_PLUGIN_AUTOLOAD','1']
        with tempfile.TemporaryFile() as f:
            filter_fd(f)
            p=subprocess.run(cmd+['--seccomp',str(f.fileno()),'--',executable,*args],
                             pass_fds=(f.fileno(),),capture_output=True,text=True,timeout=timeout)
        rc=125 if p.returncode!=0 and 'bwrap:' in p.stderr else p.returncode
        return {'returncode':rc,'output':p.stdout+p.stderr,'timeout':False,
                'seconds':round(time.monotonic()-start,3),'filesystem_isolation':'bubblewrap+seccomp'}
    except subprocess.TimeoutExpired as e:
        return {'returncode':124,'output':str(e.stdout or '')+'\nSandbox timed out','timeout':True,'seconds':timeout}
    except (OSError,RuntimeError) as e:
        return {'returncode':125,'output':'Cloud sandbox unavailable: '+str(e),'timeout':False,'seconds':round(time.monotonic()-start,3)}

def run_cloud(stage,workdir,pythonpath,args,timeout):
    return execute(stage,workdir,pythonpath,['-m','pytest',*args],timeout)

def preflight():
    if os.environ.get('CREW_CLOUD_ACK')!='1': raise RuntimeError('Cloud isolation requires CREW_CLOUD_ACK=1')
    with tempfile.TemporaryDirectory() as d:
        parent=Path(d);stage=parent/'stage';stage.mkdir()
        (stage/'inside').write_text('inside')
        outside=parent/'outside';outside.write_text('synthetic sentinel')
        probe="""import pathlib,socket,pytest
assert pathlib.Path('/evaluation/inside').read_text()=='inside'
assert not pathlib.Path(%r).exists()
try:
    pathlib.Path('/evaluation/inside').write_text('modified')
except OSError: pass
else: raise AssertionError('read-only mount failed')
for create in (socket.socket,socket.socketpair):
    try: create()
    except PermissionError: pass
    else: raise AssertionError('socket creation permitted')
print('SANDBOX_OK',pytest.__version__)
""" % str(outside)
        r=execute(stage,'/evaluation','/evaluation',['-c',probe],20)
        if r['returncode'] or 'SANDBOX_OK' not in r['output']:
            raise RuntimeError('Cloud sandbox preflight failed; use Docker instead. '+r['output'][-2000:])
        return {'execution':'cloud','isolation':'bubblewrap+seccomp','probe':r['output'].strip(),'python':sys.version.split()[0]}
