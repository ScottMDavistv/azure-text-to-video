# Deterministic B7 runtime bundle: backend/ at <commit> (tests excluded) + requirements-b7.lock.
import io, subprocess, sys, tarfile, gzip
repo, commit, lock, out = sys.argv[1:5]
raw = subprocess.run(['git', '-C', repo, 'archive', '--format=tar', commit, 'backend'], check=True, capture_output=True).stdout
src = tarfile.open(fileobj=io.BytesIO(raw))
members = [m for m in src.getmembers() if not (m.name == 'backend/tests' or m.name.startswith('backend/tests/'))]
buf = io.BytesIO()
with tarfile.open(fileobj=buf, mode='w', format=tarfile.GNU_FORMAT) as dst:
    for m in sorted(members, key=lambda m: m.name):
        data = src.extractfile(m).read() if m.isfile() else None
        m.mtime = 0; m.uid = m.gid = 0; m.uname = m.gname = ''
        m.mode = 0o775 if m.isdir() else 0o664
        dst.addfile(m, io.BytesIO(data) if data is not None else None)
    ti = tarfile.TarInfo('requirements-b7.lock'); d = open(lock, 'rb').read(); ti.size = len(d); ti.mode = 0o644
    dst.addfile(ti, io.BytesIO(d))
subprocess.run(['gzip', '-n', '-9', '-c'], input=buf.getvalue(), stdout=open(out, 'wb'), check=True)
