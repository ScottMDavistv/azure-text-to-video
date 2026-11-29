"""Local worker smoke test: no credentials, sockets/DNS denied, Fal stubbed."""
import json, os, signal, subprocess, sys, tempfile, threading, time
APP = sys.argv[1]; PY = sys.argv[2]
# Helpers live outside the app directory, which is read-only for the image's non-root user.
HELPERS = tempfile.mkdtemp(prefix='worker-smoke-')
DENY = ("import socket,runpy,sys\n"
        "def deny(*a,**k): raise RuntimeError('SMOKE_SOCKET_DENIED')\n"
        "socket.create_connection=deny; socket.getaddrinfo=deny\n"
        "socket.socket.connect=deny; socket.socket.connect_ex=deny\n"
        "sys.argv=sys.argv[1:]; sys.path.insert(0,'.')\n"
        "runpy.run_path(sys.argv[0],run_name='__main__')\n")
ENV = {'PATH': '/usr/local/bin:/usr/bin:/bin', 'PYTHONDONTWRITEBYTECODE': '1', 'HOME': '/nonexistent',
       'TMPDIR': tempfile.gettempdir()}
results = []
def run(name, args, *, expect_rc, check=None, timeout=600):
    t = time.monotonic()
    p = subprocess.run([PY, '-I', '-c', DENY] + args, cwd=APP, env=ENV, capture_output=True, text=True, timeout=timeout)
    ok = p.returncode == expect_rc and (check is None or check(p))
    results.append({'scenario': name, 'rc': p.returncode, 'pass': ok, 'seconds': round(time.monotonic() - t, 2),
                    'stdout_tail': p.stdout.strip().splitlines()[-1][:160] if p.stdout.strip() else '',
                    'stderr_tail': p.stderr.strip().splitlines()[-1][:160] if p.stderr.strip() else ''})
def readiness_ok(p):
    d = json.loads(p.stdout)
    checks = d.get('checks', d)
    flat = json.dumps(d)
    return 'SMOKE_SOCKET_DENIED' not in p.stderr and all(v is not True for k, v in checks.items()
           if k in ('fal_credential_present', 'live_rendering_enabled', 'worker_consumption_enabled',
                    'durable_cost_enforcement')) and 'Key ' not in flat
run('check_entrypoint_no_credentials', ['worker_runtime.py', '--check'], expect_rc=0, check=readiness_ok)
run('run_blocked_fail_closed', ['worker_runtime.py', '--run', '--max-iterations', '1'], expect_rc=2,
    check=lambda p: 'Worker startup blocked' in p.stderr and 'SMOKE_SOCKET_DENIED' not in p.stderr)
open(os.path.join(HELPERS, '_smoke_media.py'), 'w').write('''
import hashlib, json, sys
from synthetic_scene_plan import build_scene_plan_from_job
from synthetic_job_renderer import render_scene_plan
from video_provider import validate_mp4, VideoProviderError
data = validate_mp4(render_scene_plan(build_scene_plan_from_job(
    {"RowKey": "11111111-1111-4111-8111-111111111111", "status": "queued", "prompt": "synthetic"})))
bad = 0
for junk in (b"", b"not an mp4 file", b"\\x00" * 64):
    try: validate_mp4(junk)
    except VideoProviderError: bad += 1
print(json.dumps({"bytes": len(data), "sha256": hashlib.sha256(data).hexdigest(), "rejected_invalid": bad}))
''')
run('media_render_and_validate', [os.path.join(HELPERS, '_smoke_media.py')], expect_rc=0,
    check=lambda p: json.loads(p.stdout.splitlines()[-1])['rejected_invalid'] == 3)
open(os.path.join(HELPERS, '_smoke_shutdown.py'), 'w').write('''
import json, os, signal, threading, time
import worker_runtime as wr
from video_provider import validate_mp4
class FakeFal:
    calls = 0
    def __call__(self, prompt):
        FakeFal.calls += 1
        return b"\\x00\\x00\\x00\\x18ftypmp42" + b"\\x00" * 16
def polling(renderer, *, poll_interval, max_iterations, stop_event):
    validate_mp4(renderer("synthetic"))
    threading.Timer(0.5, os.kill, (os.getpid(), signal.SIGTERM)).start()
    started = time.monotonic()
    while not stop_event.wait(0.05):
        if time.monotonic() - started > 10: return {"status": "no_signal"}
    return {"status": "stopped_cleanly", "renders": FakeFal.calls}
original = wr.run_worker
wr.require_worker_readiness = lambda: None   # smoke harness only: readiness is tested separately
wr.run_worker = lambda **kw: original(pipeline_factory=FakeFal, polling_function=polling, **kw)
before = signal.getsignal(signal.SIGTERM)
out = wr.run_with_signals(poll_interval=1, max_iterations=None)
print(json.dumps(dict(out, handler_restored=signal.getsignal(signal.SIGTERM) is before)))
''')
run('sigterm_clean_shutdown_fake_fal', [os.path.join(HELPERS, '_smoke_shutdown.py')], expect_rc=0,
    check=lambda p: json.loads(p.stdout.splitlines()[-1]) == {'status': 'stopped_cleanly', 'renders': 1, 'handler_restored': True})
for f in ('_smoke_media.py', '_smoke_shutdown.py'): os.remove(os.path.join(HELPERS, f))
os.rmdir(HELPERS)
print(json.dumps(results, indent=1))
sys.exit(0 if all(r['pass'] for r in results) else 1)
