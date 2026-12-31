"""Helper for test_container_packaging: one finishing job over in-memory storage, using only what it is given."""
import subprocess
import uuid
from datetime import datetime, timezone
from hashlib import sha256
from types import SimpleNamespace


def box(job, fv, root):
    from hosted_lv_fakes import MemContainer, MemTable
    run = subprocess.run(["/usr/bin/ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=c=gray:s=1280x720:r=24:d=2", "-f", "lavfi", "-i", "sine=duration=2:sample_rate=48000",
                          "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-ac", "1", f"{root}/f.mp4"], check=True)
    assert run.returncode == 0
    subprocess.run(["/usr/bin/ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=c=white:s=40x20,format=rgba", "-frames:v", "1", f"{root}/l.png"], check=True)
    film, logo = open(f"{root}/f.mp4", "rb").read(), open(f"{root}/l.png", "rb").read()
    project, version = str(uuid.UUID(int=5)), str(uuid.UUID(int=6))
    films, uploads, outputs = (MemContainer(f"https://synthetic.blob.core.windows.net/{n}", f"{root}/{n}") for n in ("films", "uploads", "outputs"))
    outputs.list_blobs = lambda name_starts_with: [{"name": k, "size": v["path"].stat().st_size} for k, v in outputs.objects.items()]
    films._put(f"long-videos/{project}/{version}/final.mp4", film, "video/mp4", {})
    name = sha256(logo).hexdigest()
    uploads._put(f"logos/{project}/{name}.png", logo, "image/png", {})
    limits = fv.Limits({"STUDIO_FINISHING_PROJECT": project, "STUDIO_FINISHING_DAILY_MICRO": "3000000", "STUDIO_FINISHING_VERSION_MICRO": "1000000", "STUDIO_FINISHING_HELD_BACK_MICRO": "0",
                        "STUDIO_FINISHING_RUN_MICRO": "1000", "STUDIO_FINISHING_PREVIEW_MICRO": "250000", "STUDIO_FINISHING_STORAGE_BYTES": "9000000000", "STUDIO_FINISHING_PRICES_READ": datetime.now(timezone.utc).date().isoformat()})
    table = MemTable()
    get, now = table.get_entity, datetime.now(timezone.utc)

    def stamped(**kw):
        row = get(**kw)
        row.metadata = {**row.metadata, "timestamp": now}
        return row
    table.get_entity = stamped
    store = fv.Store(table)
    show = {"start_ms": 0, "end_ms": 1000, "position": "center", "width_percent": 20, "fade_in_ms": 0, "fade_out_ms": 0, "black_from_ms": None, "black_to_ms": None}
    base = {"quote_id": version, "blob_key": f"long-videos/{project}/{version}/final.mp4", "blob_etag": next(iter(films.objects.values()))["etag"], "size_bytes": len(film), "sha256": sha256(film).hexdigest(), "seconds": 2}
    store.begin(version, project=project, owner=project, kind="film", base=base, limits=limits,
                settings={"logo": {"image": name, "width": 40, "height": 20, "light": 255, "appearances": [show]}})
    store.approve(version, limits)
    rows = [SimpleNamespace(content=version, dequeue_count=1)]
    queue = SimpleNamespace(receive_messages=lambda **_: rows[:1], delete_message=rows.remove, update_message=lambda *a, **k: None)
    code, report = job.one_message(queue, store, limits, rows[0], films=films, uploads=uploads, outputs=outputs)
    assert code == 0 and not rows, report
    return {"state": report["state"], "files": [f["name"] for f in store.get(version)["receipt"]["files"]]}
