"""Release 5.4 part 2: the finishing job (design section 6). One start works through what waits in the queue, one
message after the other, as long as there is time for the next one (release 5.4.4). What someone waits for goes before
the descriptions that Studio asks for by itself. Every message is claimed, paid and ended on its own, as before.

It reads finished films and uploads, writes new files under ``film-versions/`` and nothing else. It has no Fal key
and no ledger access. A message holds only a version ID and is deleted only after a final state was read. Every
report names IDs, states and fixed reasons, never a setting, a text or an address.
"""
import json
import os
import shutil
import sys
import tempfile
import time
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
from urllib.parse import urlsplit
from uuid import UUID

import film_logo as fl
import film_versions as fv
import film_voice as voice
import film_words
import finishing_kept
import finishing_media as fm
import finishing_services as fs
import finishing_sound as sound
import finishing_together as one
import finishing_turn as turn
from content_safety import SafetyRefused

SETTINGS = ("AZURE_CLIENT_ID", "STUDIO_VERSIONS_TABLE_ACCOUNT", "STUDIO_VERSIONS_TABLE", "STUDIO_FILMS_CONTAINER", "STUDIO_REFERENCE_CONTAINER",
            "STUDIO_VERSIONS_CONTAINER", "STUDIO_FINISHING_QUEUE")
FORBIDDEN = ("FAL_KEY", "FAL_API_KEY", "LEDGER_WRITER_URL", "STUDIO_FAL_VAULT_NAME")
_CHUNK = 2 * 1024 * 1024
MAX_TEXT = 1024 * 1024
WORK_SECONDS = fv.RUN_SECONDS - 60                          # of one start; the deployment ends it at RUN_SECONDS
AT_ONCE = 32                                                # Azure's most for one look at the queue
LAST_SECONDS = 30                                           # past the working time, only for the last write of a result that is stored
# a message starts only with this much left of the start's one fixed end, the first one too; a kind that could not be read needs the most
TIME_FOR = {"words": 180, "stills": 300, "film": 600, "voice": 600, "one": 600, "check": 600, "unknown": 600, "invalid": 0}
HELD_FOR = 6 * 3600                                         # a person must look; the alert for old messages says so


class TryAgain(RuntimeError):
    """Storage was not reachable or changed under us: another delivery may work."""


class WriteUncertain(TryAgain):
    """A file was being stored and its fate is not known: its room stays counted for good."""


class LeaseLost(RuntimeError):
    """Another run may have the version now. This one stores and says nothing more."""


def _film(container, base, path):
    """The original film's exact bytes, or a fixed refusal."""
    from azure.core import MatchConditions
    from azure.core.exceptions import AzureError, ResourceModifiedError, ResourceNotFoundError
    size, digest, at = base["size_bytes"], sha256(), 0
    blob = container.get_blob_client(base["blob_key"])
    try:
        with path.open("xb") as out:
            while at < size:
                part = blob.download_blob(offset=at, length=min(_CHUNK, size - at), etag=base["blob_etag"],
                                          match_condition=MatchConditions.IfNotModified, max_concurrency=1).readall()
                if not part:
                    break
                digest.update(part)
                out.write(part)
                at += len(part)
    except (ResourceNotFoundError, ResourceModifiedError):
        raise fm.MediaRefused("film_changed") from None
    except AzureError:
        raise TryAgain("storage_unavailable") from None
    if at != size or digest.hexdigest() != base["sha256"]:
        raise fm.MediaRefused("film_changed")


def _read_back(blob, size, digest):
    """Hash every stored byte under the ETag read first; metadata and length alone prove nothing."""
    from azure.core import MatchConditions
    props = blob.get_blob_properties()
    seen, at = sha256(), 0
    while props["size"] == size and at < size:
        part = blob.download_blob(offset=at, length=min(_CHUNK, size - at), etag=props["etag"], match_condition=MatchConditions.IfNotModified,
                                  max_concurrency=1).readall()
        if not part:
            break
        seen.update(part)
        at += len(part)
    if at != size or seen.hexdigest() != digest:
        raise TryAgain("storage_unavailable")
    return props["etag"]


def _keep(container, key, path, kind, go=lambda: None):
    """``go``: raises when it is too late; asked when nothing slow stands before the write any more. Create-only, then every stored byte read back under one ETag. Returns the file's part of the receipt."""
    from azure.core.exceptions import AzureError
    from azure.storage.blob import ContentSettings
    data = path.read_bytes()
    digest = sha256(data).hexdigest()
    blob = container.get_blob_client(key)
    go()
    try:
        blob.upload_blob(data, overwrite=False, length=len(data), max_concurrency=1, content_settings=ContentSettings(content_type=kind),
                         metadata={"sha256": digest})
        etag = _read_back(blob, len(data), digest)
    except (AzureError, TryAgain):
        raise WriteUncertain("storage_unavailable") from None
    return {"name": path.name, "key": key, "etag": etag, "size_bytes": len(data), "sha256": digest, "type": kind}


def _script(uploads, project, name):
    """The approved text, checked against its own name."""
    from azure.core import MatchConditions
    from azure.core.exceptions import AzureError, ResourceNotFoundError
    blob = uploads.get_blob_client(voice.blob_key(project, name))
    try:
        props, got = blob.get_blob_properties(), b""
        if not 0 < props["size"] <= MAX_TEXT:
            raise voice.VoiceRefused("script_changed")
        while len(got) < props["size"]:
            part = blob.download_blob(offset=len(got), length=min(_CHUNK, props["size"] - len(got)), etag=props["etag"], match_condition=MatchConditions.IfNotModified,
                                      max_concurrency=1).readall()
            if not part:
                break
            got += part
    except ResourceNotFoundError:
        raise voice.VoiceRefused("script_missing") from None
    except AzureError:
        raise TryAgain("storage_unavailable") from None
    return film_words.unpack(got, name)


def _voices(version, film, script, *, root, services, deadline, room, keep):
    """One video, and captions if wanted, for every chosen language. A line that does not fit names itself; the other
    languages are still tried, so the owner sees every such line at once."""
    base, chosen = version["base"], version["settings"]["voice"]
    background, bad, made, whole_ones = sound.scene(film, base["seconds"], root=root, deadline=deadline), [], [], []
    alone = room // (len(chosen["languages"]) + bool(chosen.get("together")))          # the most for one language's file
    for row in chosen["languages"]:
        code = row["language"]
        parts = [[sound.trimmed(services.speak(s, code, row["voice"], *([chosen["tone"]] if "tone" in chosen else []))) for s in voice.sentences(x["text"][code])] for x in script["lines"]]

        def again(n, speed, parts=parts):
            sooner = [sound.faster(p, speed, root=root, deadline=deadline) for p in parts[n - 1]]
            if None in sooner:
                return None
            parts[n - 1] = sooner
            return [len(p) // 2 for p in sooner]
        placed, _, long = voice.lay(script, base["shots"], [[len(p) // 2 for p in line] for line in parts], again)
        if long:
            bad.append(voice.summary(code, long))
            continue
        spoken = []
        for line, at in zip(parts, placed, strict=True):
            begin, end = at[0][0], at[-1][0] + at[-1][1]
            whole = sound.array("h", bytes(2 * (end - begin)))
            for data, (start, size) in zip(line, at, strict=True):
                whole[start - begin:start - begin + size] = sound.samples(data)
            spoken.append((begin, whole))
        path = sound.join(film, sound.mix(background, spoken, chosen["scene_percent"]), base["seconds"], f"voice-{code}.mp4", root=root,
                          max_bytes=alone, deadline=deadline)
        made.append((path, "video/mp4"))
        whole_ones.append((code, path, root / f"captions-{code}.srt" if chosen["captions"] else None))
        if chosen["captions"]:
            rows = voice.cues(script, code, placed)
            for name, text, kind in ((f"captions-{code}.vtt", voice.vtt(rows), "text/vtt"), (f"captions-{code}.srt", voice.srt(rows), "application/x-subrip")):
                (root / name).write_text(text, encoding="utf-8", newline="\n")
                made.append((root / name, kind))
    if bad:
        raise voice.VoiceRefused("line_too_long", lines=bad)
    if chosen.get("together"):
        made.append((one.together(whole_ones, root=root, max_bytes=min(fv.one_file_room("voice", base, version["settings"]), fv.MAX_ONE), deadline=deadline), "video/mp4"))
    if sum(p.stat().st_size for p, _ in made) > room:
        raise fm.MediaRefused("version_unexpected", step="size")
    return [keep(p, kind) for p, kind in made]                       # nothing is stored before every language is whole


def _look(version, source, films, outputs, *, root, deadline, inspect, keep, go):
    """5.5 (R197, R198): finished files are read under their fingerprints, then their pictures and their sound are checked. The
    verdicts are kept by the check itself, for the exact bytes. Nothing is changed, spoken or rendered."""
    want, base = version["settings"]["check"], version["base"]
    said, scene, aside = None, None, f"film:{base['quote_id']}" if want["version"] is None else f"version:{want['version']}"
    if want["version"] is not None:
        try:
            made = source(want["version"])
            spoken = made["settings"].get("voice") or {}
            kept, said = {f["name"]: f for f in made["receipt"]["files"]}, spoken.get("script")
            under = spoken.get("scene_percent", 0) > 0
        except (fv.VersionRefused, KeyError, TypeError):
            raise fm.MediaRefused("film_changed") from None
    from content_safety import BY_TEXT
    if said is not None and under and {f["language"] for f in want["files"]} & BY_TEXT:
        go()                                                     # the original sound goes on under a voice that nobody can hear again
        _film(films, base, root / "scene.mp4")
        scene = fm.sound_of(root / "scene.mp4", root=root, deadline=deadline)
    for n, f in enumerate(want["files"]):
        go()
        path = root / f"look-{n}.mp4"
        if want["version"] is None:
            if f["sha256"] != base["sha256"]:
                raise fm.MediaRefused("film_changed")
            _film(films, base, path)
        else:
            have = kept.get(f["name"])
            if have is None or (have["sha256"], have["size_bytes"]) != (f["sha256"], f["size_bytes"]):
                raise fm.MediaRefused("film_changed")
            _film(outputs, {"size_bytes": f["size_bytes"], "sha256": f["sha256"], "blob_key": have["key"], "blob_etag": have["etag"]}, path)
        frames, heard = fm.samples_of(path, base["seconds"], base["shots"], root=root, deadline=deadline)
        inspect(version["project"], f["sha256"], frames, heard, base["seconds"], f["language"], said, scene, aside)
        path.unlink()
    done = root / "check.json"
    done.write_text(json.dumps({"files": len(want["files"])}), encoding="utf-8")
    return [keep(done, "application/json")]


def _also_in_english(spoken, script, services, check, more=lambda items: None):
    """5.5 (R194): before the first word is spoken. A finding ends the version; no answer ends only this run."""
    import content_safety as cs
    back = voice.back_to_english(spoken, script)
    items = [cs.Item("line", n, text, code) for code, lines in back.items() for n, text in enumerate(services.translate(lines, code, "en"), 1)]
    if not items:
        return
    # a language that cannot be heard again is trusted by its words, so all three checks must stand here, before it is spoken.
    # The script and the translation were checked before the approval: normally their decisions are only read again
    by_text = sorted({r["language"] for r in spoken["languages"]} & cs.BY_TEXT)
    items += cs.script_items(script, sorted({script["source"], *by_text})) if by_text else []
    try:
        check(items, [(spoken["script"], code, script["source"]) for code in by_text])
    except cs.SafetyRefused as refused:
        if str(refused) == "content_refused":
            raise voice.VoiceRefused("content_refused") from None
        raise TryAgain(str(refused)) from None
    more(items)


LOOK_LASTS = 20                                                     # seconds from the beginning of the last look to the request, as in the rendering job


def _admitted(version, still):
    """(what is asked before every paid call, what names more items). 5.5 (V10, round 7): exactly this version was admitted with
    everything that goes into it, and nothing stricter was found since. A finding ends the version; no clear answer ends this run."""
    import content_safety as cs
    work, about = f"version:{version['id']}", fv.settings_digest(version["kind"], version["base"], version["settings"])
    works = [work]

    def ask(what, *a, **k):
        try:
            what(*a, **k)
        except cs.SafetyRefused as refused:
            if str(refused) == "content_refused":
                raise voice.VoiceRefused("content_refused") from None
            raise TryAgain(str(refused)) from None

    def before():
        ask(still.still_admitted, *works, about=about)           # all of it together, against one state of the evidence

    def more(items):                                             # the translations back into English were checked after the approval
        ask(still.admit, version["project"], work + ":english", about, [cs.Known(i.kind, i.sha, i) for i in items])
        works.append(work + ":english")
    return before, more


def _one(version, source, outputs, *, root, deadline, room, keep):
    """5.5 (R243): a finished voice-over's own files in one file. They are read under the fingerprints that were approved and
    copied; a missing or changed one ends the work. Nothing here can speak, translate or ask Fal."""
    want = version["settings"]["one"]
    try:
        v = source(want["from"])
    except fv.VersionRefused:
        raise fm.MediaRefused("film_changed") from None
    if (v["state"], v["kind"], v["base"]) != (fv.READY, "voice", version["base"]):
        raise fm.MediaRefused("film_changed")
    kept = {f["name"]: f for f in v["receipt"]["files"]}
    for f in want["files"]:
        have = kept.get(f["name"])
        if have is None or any(have[k] != f[k] for k in f):
            raise fm.MediaRefused("film_changed")
        _film(outputs, {"size_bytes": f["size_bytes"], "sha256": f["sha256"], "blob_key": have["key"], "blob_etag": have["etag"]}, root / f["name"])
    parts = [(c, root / f"voice-{c}.mp4", root / f"captions-{c}.srt" if want["captions"] else None) for c in want["languages"]]
    if len({sound.picture(p, root=root, deadline=deadline) for _, p, _ in parts}) != 1:
        raise fm.MediaRefused("version_unexpected", step="picture")
    return [keep(one.together(parts, root=root, max_bytes=min(room, fv.MAX_ONE), deadline=deadline), "video/mp4")]


def make(version, *, films, uploads, outputs, deadline, source=None, safety=None, inspect=None, still=None, mine=lambda: True, services=None, check=lambda: None, go=lambda: None):
    """Everything for one version, from the original film. Returns (receipt, notes). ``mine``: this run still holds the
    version; asked right before every file is stored. ``check``: raises after a Stop or when it is too late; asked right
    before every paid call. ``go``: the same for the time alone, with nothing to read."""
    at = fv.prefix(version["project"], version["id"]) + f"{version['claim']:02d}/"              # each run its own place

    def keep(path, kind):
        if not mine():
            raise LeaseLost("lease_lost")
        return _keep(outputs, at + path.name, path, kind, go)

    def hold():
        if not mine():
            raise LeaseLost("lease_lost")
    base, wanted = version["base"], version["settings"]
    logo, spoken, words = wanted.get("logo"), wanted.get("voice"), wanted.get("words")
    name = (spoken or words or {}).get("script")
    script = _script(uploads, version["project"], name) if name else None
    if spoken and voice.checked({k: spoken[k] for k in spoken}
                                | {"languages": [{k: r[k] for k in ("language", "voice")} for r in spoken["languages"]]}, script, base["shots"]) != spoken:
        raise voice.VoiceRefused("script_changed")
    units = voice.all_units(spoken, script, safety=safety is not None) if spoken else film_words.units(film_words.checked(words, script), script) if words else {}
    if units != wanted.get("units", {}):
        raise voice.VoiceRefused("script_changed")
    if units and services is None:
        raise TryAgain("services_off")
    admitted, more = _admitted(version, still) if units and still is not None else (lambda: None, lambda items: None)

    def before():
        """The last thing before the words leave: what is on record, then Stop and time. ``LOOK_LASTS`` after its beginning it proves nothing."""
        looked = time.monotonic()
        admitted()
        check()
        if time.monotonic() - looked > LOOK_LASTS:
            raise TryAgain("content_unchecked")
    called = services(fs.Meter(ends=deadline, before=before, **units)) if units else None
    if called is not None and fv.keeps(version):                     # 5.5 (R242): a finished sentence or answer is never paid for again
        called = finishing_kept.Kept(called, outputs, version, hold=hold, again=TryAgain, uncertain=WriteUncertain)
    room = fv.output_room(version["kind"], base, wanted)
    with tempfile.TemporaryDirectory(prefix="film-version-") as work:
        root = Path(work)
        if shutil.disk_usage(work).free < fv.disk_needed(version["kind"], base, wanted):
            raise TryAgain("not_enough_disk")
        if version["kind"] == "check":
            if inspect is None:
                raise TryAgain("safety_unavailable")
            return {"files": _look(version, source, films, outputs, root=root, deadline=deadline, inspect=inspect, keep=keep, go=check)}, None
        if version["kind"] == "one":
            return {"files": _one(version, source, outputs, root=root, deadline=deadline, room=room, keep=keep)}, None
        if words:
            path = root / "words.json"
            path.write_text(json.dumps(film_words.do(words, script, base["seconds"], called), ensure_ascii=False), encoding="utf-8")
            if path.stat().st_size > room:
                raise fm.MediaRefused("version_unexpected", step="size")
            return {"files": [keep(path, "application/json")]}, None
        if logo:
            fl.checked(logo, base["seconds"])
        _film(films, base, root / "film.mp4")
        try:
            if logo:
                (root / "logo.png").write_bytes(fl.stored(uploads, version["project"], logo["image"]))
        except fl.LogoRefused as refused:
            if str(refused) == "unavailable":
                raise TryAgain("storage_unavailable") from None
            raise
        if spoken:
            film = root / "film.mp4"
            if logo:                                            # the picture is encoded once, whatever the number of languages
                film = fm.make_film(film, logo, base["seconds"], root=root, max_bytes=fv.MAX_OUTPUT["film"], deadline=deadline)[0]
            else:
                fm.film_facts(film, base["seconds"], root=root, deadline=deadline)
            if safety is not None:
                _also_in_english(spoken, script, called, lambda items, passed: safety(version["project"], items, passed), more)
            return {"files": _voices(version, film, script, root=root, services=called, deadline=deadline, room=room, keep=keep)}, None
        if version["kind"] == "film":
            path, _, _ = fm.make_film(root / "film.mp4", logo, base["seconds"], root=root, max_bytes=fv.MAX_OUTPUT["film"], deadline=deadline)
            return {"files": [keep(path, "video/mp4")]}, None
        paths, notes = fm.make_stills(root / "film.mp4", logo, base["seconds"], root=root, deadline=deadline)
        if sum(p.stat().st_size for p in paths) > fv.MAX_OUTPUT["stills"]:
            raise fm.MediaRefused("version_unexpected", step="size")
        if safety is not None:                                      # 5.5 (R199): a new picture needs a check of its own before anybody sees it
            import content_safety as cs
            safety(version["project"], [cs.Item("frame", n, p.read_bytes()) for n, p in enumerate(paths, 1)])
        return {"files": [keep(p, "image/jpeg") for p in paths]}, notes


def _stored_bytes(outputs, version):
    """What this version really keeps, earlier runs' files included."""
    from azure.core.exceptions import AzureError
    try:
        return sum(b["size"] for b in outputs.list_blobs(name_starts_with=fv.prefix(version["project"], version["id"])))
    except AzureError:
        raise TryAgain("storage_unavailable") from None


def handle(version_id, store, limits, *, films, uploads, outputs, services=None, safety=None, inspect=None, still=None, first=False, clock=time.monotonic, ends=None, need=0):
    """(what to do with the message: "delete" or seconds to wait, report). ``ends``: the start's one fixed end, for every
    message the same; None: a start that begins now. ``need``: the time that must be left when a run is counted."""
    began, step = clock(), {}                                      # before the claim: the lease can only end later than this says
    ends = began + WORK_SECONDS if ends is None else ends
    whole = ends - began >= WORK_SECONDS - 60                      # False: others used a part of this start before
    what, version = store.claim(version_id, limits, lambda: ends - clock() >= need)

    def last():                                                    # after it this start writes nothing at all
        return clock() < ends + LAST_SECONDS
    if what == "late":                                             # nothing was counted: another start has the time for it
        return 0, {"state": "waiting", "reason": "no_time_left"}
    if what == "drop":
        return "delete", {"state": "final"}
    if what == "later":                                            # the approval usually follows its message within a second
        return min(version, 20) if first else version, {"state": "waiting"}
    if what == "held":                                             # nothing here can say whose version or money it is
        return HELD_FOR, {"state": "held", "reason": "approval_not_proven"}
    if what == "close":
        version, why = version
        try:
            store.close(version, why, used=_stored_bytes(outputs, version), in_time=last)
        except TryAgain as again:
            return 300, {"state": "approved", "reason": str(again)}
    else:
        def go():
            if clock() >= ends:
                raise fm.MediaRefused("took_too_long")

        def check():                                               # the time is asked last: the reading before it may be slow
            if store.stopped_for(version):
                raise TryAgain("services_stopped")
            go()

        def mine():
            check()
            return store.still_mine(version)
        try:
            try:
                check()
                receipt, notes = make(version, films=films, uploads=uploads, outputs=outputs, deadline=ends,
                                      source=lambda vid: store.owned(version["project"], version["owner"], vid), mine=mine, services=services, safety=safety, inspect=inspect, still=still, check=check, go=go)
                store.finish(version, fv.READY, receipt=receipt, notes=notes, used=_stored_bytes(outputs, version), in_time=last)
            except (fm.MediaRefused, fl.LogoRefused, voice.VoiceRefused) as refused:
                if str(refused) == "took_too_long" and not whole:
                    raise TryAgain("took_too_long") from None      # it had only what others left of this start
                step = {"step": refused.step} if getattr(refused, "step", None) else {}
                lines = getattr(refused, "where", {}).get("lines")
                store.finish(version, fv.FAILED, reason=str(refused), notes={"lines": lines} if lines else None, used=_stored_bytes(outputs, version), in_time=last)
            except SafetyRefused as no:                             # the day's limit, an old price, no table: another run may work
                raise TryAgain(str(no)) from None
            except fs.ServiceDown:
                raise TryAgain("service_unavailable") from None
        except LeaseLost:
            return 60, {"state": "waiting", "reason": "lease_lost"}
        except TryAgain as again:
            store.give_back(version, str(again), uncertain=isinstance(again, WriteUncertain), in_time=last)
            return min(60 * 2 ** version["runs"], 900), {"state": "approved", "run": version["runs"], "reason": str(again)}
    now = store.get(version_id)                                    # a message goes only after a final state was read
    if now is not None and now["state"] in fv.FINAL:
        return "delete", {"state": now["state"], "run": version["runs"], **({"reason": now["reason"]} if now["reason"] else {}), **step}
    return 60, {"state": "waiting"}


def _known(content):
    try:
        return type(content) is str and str(UUID(content)) == content
    except ValueError:
        return False


def one_message(queue, store, limits, message, *, ends=None, need=0, clock=time.monotonic, **containers):
    """One received message. Returns the exit code and a report without private content."""
    if not _known(message.content):
        queue.delete_message(message)
        return 2, {"refused": "message_invalid"}
    act, report = handle(message.content, store, limits, first=message.dequeue_count == 1, ends=ends, need=need, clock=clock, **containers)
    if act == "delete":
        queue.delete_message(message)
    else:
        queue.update_message(message, visibility_timeout=act)
    return 2 if report["state"] == "held" else 0, {"version": message.content, **report}


def _put_back(queue, message):
    from azure.core.exceptions import AzureError
    try:
        queue.update_message(message, visibility_timeout=0)
    except AzureError:
        pass                                                        # it comes back by itself when its hidden time is over


def every_message(queue, store, limits, say, *, clock=time.monotonic, ends=None, **containers):
    """What waits, one after the other, until nothing is left or there is too little time for the next one. The queue is
    looked at again before each, so what arrives meanwhile takes its place too. A message that this start does not get
    to goes back at once; if the start dies, all of its messages come back by themselves. ``ends``: this start's one fixed
    end. Looking at the queue uses it up too, and no message gets a new one. Returns the exit code."""
    ends, held, tried, worst = clock() + WORK_SECONDS if ends is None else ends, [], {}, 0
    try:
        while True:
            if len(held) < AT_ONCE:
                n = AT_ONCE - len(held)
                for m in queue.receive_messages(messages_per_page=n, max_messages=n, visibility_timeout=int(fv.LEASE.total_seconds())):
                    held.append((m, ("unknown", False)))            # held first: whatever happens now, it goes back
                    if not _known(m.content):
                        held[-1] = (m, ("invalid", False))
                    elif ends - clock() >= TIME_FOR["words"]:       # no reading that nobody has time to use
                        held[-1] = (m, store.about(m.content))
            left = ends - clock()
            ready = [x for x in held if left >= TIME_FOR[x[1][0]]]
            if not ready:
                break
            message, (kind, _) = chosen = min(ready, key=lambda x: x[1][1])        # the first that someone waits for, else the first
            held.remove(chosen)
            began, tried[message.content] = clock(), tried.get(message.content, 0) + 1
            if tried[message.content] > 3:                          # it keeps coming back: another start looks at it
                queue.update_message(message, visibility_timeout=300)
                continue
            code, report = one_message(queue, store, limits, message, ends=ends, need=TIME_FOR[kind], clock=clock, **containers)
            worst = max(worst, code)
            say({"kind": kind, "seconds": round(clock() - began), **report})
    finally:
        for message, _ in held:
            _put_back(queue, message)
    if held:
        say({"left": len(held)})
    elif not tried:
        say({"idle": True})
    return worst


def validate_settings(env):
    for name in FORBIDDEN:
        if env.get(name):
            raise ValueError("setting not allowed here: " + name)
    for name in SETTINGS:
        if not env.get(name):
            raise ValueError("missing setting " + name)
    if not all(fv.CONTAINER.fullmatch(env[n]) for n in ("STUDIO_FILMS_CONTAINER", "STUDIO_REFERENCE_CONTAINER", "STUDIO_VERSIONS_CONTAINER")) \
            or not fv.QUEUE.fullmatch(env["STUDIO_FINISHING_QUEUE"]):
        raise ValueError("a storage address is not valid")
    if len({env[n] for n in ("STUDIO_FILMS_CONTAINER", "STUDIO_REFERENCE_CONTAINER", "STUDIO_VERSIONS_CONTAINER")}) != 3:
        raise ValueError("films, uploads and versions need their own containers")
    if any(env.get(n) for n in ("STUDIO_SPEECH_URL", "STUDIO_SPEECH_RESOURCE", "STUDIO_TRANSLATOR_HOST", "STUDIO_MODEL_HOST", "STUDIO_MODEL_NAME")):
        fs.settings(env)                                            # all of them, or none
    from content_safety import settings as safety
    try:
        safety(env)                                                 # off, or whole
    except SafetyRefused:
        raise ValueError("the content check's settings are not whole") from None
    turn.on(env)                                                    # 5.5 (R221): on, off, or a refusal to start
    limits = fv.Limits(env)
    if limits.project is None:
        raise ValueError("missing setting STUDIO_FINISHING_PROJECT")
    return limits


def _safety(env, cred):
    """The content check with this job's own identity, or None while it is off."""
    import content_safety as cs
    conf = cs.settings(env)
    if conf is None:
        return None
    client = cs.Client(conf, lambda: cred.get_token(fs.SCOPE).token, fs.post_once)
    return lambda project, items, passed=(): cs.check(items, project=project, store=cs.Store(fv.open_table(env, cred)), client=client, conf=conf, passed=passed, most=2 * cs.MAX_ITEMS)      # what passed before the approval, and as much again in English


def _still(env, cred):
    """Where the admissions are, or None while the check is off."""
    import content_safety as cs
    return None if cs.settings(env) is None else cs.Store(fv.open_table(env, cred))


def _inspect(env, cred):
    """The check of finished files, or None while it is off or there is no Speech account to hear with."""
    import content_safety as cs
    conf = cs.settings(env)
    if conf is None or not env.get("STUDIO_SPEECH_URL"):
        return None
    token, host = (lambda: cred.get_token(fs.SCOPE).token), "https://" + urlsplit(env["STUDIO_SPEECH_URL"]).hostname
    client = cs.Client(conf, token, fs.post_once)
    return lambda project, sha, frames, heard, seconds, language, said, scene, aside: cs.look_at(
        sha, frames, heard, seconds, language, script=said, scene=scene, aside=aside, project=project, store=cs.Store(fv.open_table(env, cred)), client=client, conf=conf,
        listen=lambda data, code: cs.transcribe(fs.post_once, token, host, data, code, seconds))


def _production(env):
    from azure.storage.blob import ContainerClient
    from azure.storage.queue import QueueClient
    from ledger_identity import managed_identity_credential
    cred = managed_identity_credential(env["AZURE_CLIENT_ID"], env)

    def container(name):
        return ContainerClient.from_container_url(env[name], credential=cred, connection_timeout=5, read_timeout=60, retry_total=1)
    return (QueueClient.from_queue_url(env["STUDIO_FINISHING_QUEUE"], credential=cred, retry_total=1), fv.Store(fv.open_table(env, cred)),
            {"films": container("STUDIO_FILMS_CONTAINER"), "uploads": container("STUDIO_REFERENCE_CONTAINER"), "outputs": container("STUDIO_VERSIONS_CONTAINER"),
             "safety": _safety(env, cred), "inspect": _inspect(env, cred), "still": _still(env, cred),
             "services": (lambda meter: fs.Services(env, lambda scope: cred.get_token(scope).token, meter)) if env.get("STUDIO_SPEECH_URL") else None})


def main(*, env=None, deps=None, out=sys.stdout):
    ends = time.monotonic() + WORK_SECONDS                          # before anything else: signing in and reading count too
    env = os.environ if env is None else env
    say = lambda doc: out.write(json.dumps({"job": "finishing", "at": datetime.now(timezone.utc).isoformat(), **doc}, sort_keys=True) + "\n")  # noqa: E731
    try:
        limits = validate_settings(env)
    except (ValueError, fv.VersionRefused) as exc:
        say({"refused": str(exc)})
        return 3
    try:
        queue, store, containers = deps if deps is not None else _production(env)
        return turn.one_at_a_time(env, store.t, say, lambda: every_message(queue, store, limits, say, ends=ends, **containers))
    except Exception as exc:                                        # its type only: the message stays and comes back
        say({"held": type(exc).__name__})
        return 5


if __name__ == "__main__":
    sys.exit(main())
