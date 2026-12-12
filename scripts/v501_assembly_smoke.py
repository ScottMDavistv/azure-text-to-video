"""Real assembly and publication preflight in the locked worker image; no storage or network."""
from datetime import datetime, timezone
from hashlib import sha256
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from uuid import UUID

assert importlib.util.find_spec("fastapi") is None
from long_video_assembly import StagedShot, assemble
from long_video_plan import QuoteLimits, make_quote
from long_video_providers import synthetic_media
from long_video_publication_proof import CompletedShot, bind_assembly
from long_video_worker import _guarded_blob_factory

q=make_quote({"shots":[{"prompt":"offline synthetic assembly fixture","duration_s":10} for _ in range(6)]},
    project_id=str(UUID(int=1)), owner_id=str(UUID(int=2)),
    limits=QuoteLimits(60,6,1,600), now=datetime.now(timezone.utc))
prefix=f"long-videos/{q.project_id}/{q.quote_id}"

# Exercise the real lazy dependency chain that stopped the shipped role.
with _guarded_blob_factory(None) as opener:
    with opener("https://fixturestorage.blob.core.windows.net/long-video-private",f"{prefix}/final.mp4") as blob:
        assert blob.blob_name==f"{prefix}/final.mp4"
assert "fastapi" not in sys.modules

with TemporaryDirectory(prefix="assembly-fix-fixture-") as d:
    staged=[]; proof=[]
    for i in range(1,7):
        media=synthetic_media(i,10,d)
        path=Path(d)/f"synthetic-{i:03d}.mp4"
        sd=sha256(media).hexdigest()
        attempt=str(UUID(int=100+i))
        staged.append(StagedShot(q.quote_id,q.quote_digest,i,path,len(media),sd))
        proof.append(CompletedShot(q.quote_id,q.quote_digest,q.project_id,q.owner_id,i,
            attempt,"completed",f"{prefix}/shots/{i:03d}/{attempt}.mp4",'"fixture-version"',len(media),sd))
    with assemble(q,tuple(staged),max_input_bytes=32*1024*1024,max_output_bytes=32*1024*1024,timeout_s=120) as assembled:
        witness=bind_assembly(q,tuple(p.attempt_id for p in proof),tuple(proof),assembled,
            max_input_bytes=32*1024*1024,max_output_bytes=32*1024*1024)
        ffprobe=json.loads(subprocess.check_output(["/usr/bin/ffprobe","-v","error","-show_streams","-show_format","-of","json",str(assembled.path)],timeout=25))
        v=next(s for s in ffprobe["streams"] if s["codec_type"]=="video")
        a=next(s for s in ffprobe["streams"] if s["codec_type"]=="audio")
        assert (v["codec_name"],v["width"],v["height"],v["nb_frames"],a["codec_name"])==("h264",1280,720,"1440","aac")
        assert assembled.duration_s==60 and abs(float(ffprobe["format"]["duration"])-60)<.05
        assert witness.blob_key==f"{prefix}/final.mp4"
        assert witness.sha256==assembled.sha256==sha256(assembled.path.read_bytes()).hexdigest()
        assert witness.size_bytes==assembled.size_bytes==assembled.path.stat().st_size
        print(json.dumps({"assembly": "pass","source_shots":6,"duration_seconds":60,
                          "width":1280,"height":720,"frames":1440,"audio":"aac","fastapi_loaded":False,
                          "bytes":assembled.size_bytes,"sha256":assembled.sha256}))
assert "fastapi" not in sys.modules
