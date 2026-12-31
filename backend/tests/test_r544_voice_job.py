"""Release 5.4.4: the first real voice-over (Dec 31, 2026) and what it showed.

- Ready-made voices put silence around every sentence. The speed-up's own check then refused about two of three
  sentences, and with them the whole voice-over.
- One start handled one message, so a translation stood five minutes behind each description before it.
"""
import math
import random
import time
from array import array
from datetime import timedelta
from types import SimpleNamespace

import pytest

import film_logo as fl
import film_versions as fv
import film_voice as voice
import finishing_job_main as job
import finishing_media as fm
import finishing_sound as sound
from test_r54_part2 import logo_file, show, vid
from test_r54_part3 import TEXT, ask, keep, make, refused, run, script, studio, tone, voiced  # noqa: F401

RATE = voice.RATE


def spoken(seconds, *, before=0.1, after=0.75, seed=1):
    """Something like speech: a voice whose loudness comes and goes, with the silence of a ready-made voice around it."""
    rnd = random.Random(seed)
    hz, beat = rnd.uniform(110, 240), rnd.uniform(2.5, 4.5)
    body = array("h", [int(9000 * max(0.0, math.sin(2 * math.pi * beat * i / RATE + 0.4)) * math.sin(2 * math.pi * hz * i / RATE)) for i in range(int(seconds * RATE))])
    return sound.raw(array("h", bytes(2 * int(before * RATE))) + body + array("h", bytes(2 * int(after * RATE))))


def heard(data):
    first, end = sound._heard(sound.samples(data))
    return end - first


# ------------------------------------------------------------------ 10: silence and speed
@pytest.mark.parametrize("before,after", [(0, 0), (0.05, 0.1), (0.1, 0.3), (0.1, 0.9)])
def test_a_sentence_with_silence_around_it_can_be_spoken_faster(before, after, tmp_path):
    for seed, speed in enumerate([1.005, 1.02, 1.035, 1.05, 1.065, 1.08] * 3):
        data = sound.trimmed(spoken(0.6 + seed % 5, before=before, after=after, seed=seed))
        out = sound.faster(data, speed, root=tmp_path, deadline=time.monotonic() + 60)
        assert out is not None and abs(heard(out) - heard(data) / speed) <= RATE // 20
        assert abs(len(out) / 2 - len(data) / 2 / speed) <= (1 if before else RATE // 20)               # so the shot's time is what was planned


def test_trimming_takes_silence_only():
    data = sound.samples(spoken(1.5))
    out = sound.samples(sound.trimmed(sound.raw(data)))
    first, end = sound._heard(data)
    assert out == data[first - sound.HEAD:end + sound.TAIL] and heard(sound.raw(out)) == end - first
    short = sound.samples(tone(0.5))
    assert heard(sound.trimmed(sound.raw(short))) == heard(sound.raw(short))
    assert refused(sound.trimmed, sound.raw(array("h", [4, -4] * RATE)))[0] == "speech_refused"


def quiet(seconds, loud=40):
    return array("h", [int(loud * math.sin(2 * math.pi * 900 * i / RATE)) for i in range(int(seconds * RATE))])


@pytest.mark.parametrize("room", [0, 15])
@pytest.mark.parametrize("speed", [1.0, 1.005, 1.02, 1.04, 1.06, 1.08])
def test_a_quiet_last_sound_after_a_pause_is_still_there(speed, room, tmp_path):
    """A last consonant is easily 45 dB quieter than the vowel before it, and a studio has a tone of its own."""
    for seed in range(4):
        rnd = random.Random(seed)
        words = sound.samples(spoken(1.5 + seed, before=0.1, after=0.06 + seed / 20, seed=seed)) + quiet(0.05)
        whole = array("h", [v + rnd.randint(-room, room) for v in words + array("h", bytes(2 * int(0.3 * RATE)))])
        data = sound.trimmed(sound.raw(whole))
        kept, lead = sound.samples(data), 0 if room else int(0.1 * RATE) - sound.HEAD                  # with a room's tone nothing is taken away
        near = lambda values, at: max(map(abs, values[max(0, int(at) - RATE // 20):int(at) + RATE // 10]))     # noqa: E731
        at = len(words) - RATE // 20 - lead - 30 * (not room)
        assert near(kept, at) >= 39 - room
        out = sound.faster(data, speed, root=tmp_path, deadline=time.monotonic() + 60)
        assert out is not None and near(sound.samples(out), at / speed) >= 30


def _vowel(ms):
    return array("h", [int(6000 * math.sin(2 * math.pi * 180 * i / RATE)) for i in range(RATE * ms // 1000)])


@pytest.mark.parametrize("room", [0, 15])
@pytest.mark.parametrize("hz,loud", [(900, 40), (3000, 40), (2000, 120), (6000, 600)])
def test_a_20_ms_consonant_beside_a_loud_vowel_is_copied_sample_by_sample(room, hz, loud, tmp_path, monkeypatch):
    """The review's case, at both ends. The tool here even swallows 20 ms at each edge of what it gets: it never gets these."""
    rnd = random.Random(7)
    sharp = array("h", [int(loud * math.cos(2 * math.pi * hz * i / RATE)) for i in range(RATE // 50)])
    rest = array("h", bytes(2 * (RATE // 3 if room else 0)))
    whole = sharp + _vowel(90) + sound.samples(spoken(1.3, before=0, after=0, seed=3)) + _vowel(90) + sharp + rest
    if room:
        whole = array("h", [v + rnd.randint(-room, room) for v in whole])
    real, eats = fm._run, []

    def tool(args, *, root, deadline):
        real(args, root=root, deadline=deadline)
        if eats:
            out = sound.samples((root / "fast.raw").read_bytes())
            first, end = sound._heard(out)
            (root / "fast.raw").write_bytes(sound.raw(array("h", bytes(2 * RATE // 10)) + out[first + RATE // 50:end - RATE // 50] + array("h", bytes(2 * RATE // 10))))
    monkeypatch.setattr(fm, "_run", tool)
    edge = RATE // 50 + RATE // 50
    for speed in (1.005, 1.04, 1.08):
        for eaten in (False, True):
            eats[:] = [1] * eaten
            out = sound.faster(sound.raw(whole), speed, root=tmp_path, deadline=time.monotonic() + 60)
            assert out is not None or eaten
            if out is not None:
                a, b = sound._heard(sound.samples(out))
                x, y = sound._heard(whole)
                fast = sound.samples(out)[a:b]
                assert fast[:edge] == whole[x:x + edge] and fast[-(edge + len(rest) - (len(whole) - y)):] == whole[y - edge - len(rest) + (len(whole) - y):y]


def test_a_sound_that_the_tool_loses_inside_a_sentence_is_noticed(tmp_path, monkeypatch):
    """60 ms of nothing where a vowel was, everything else right: another try, and another, then the line is named."""
    data, real, runs = sound.trimmed(spoken(2.5, seed=5)), fm._run, []

    def tool(args, *, root, deadline):
        real(args, root=root, deadline=deadline)
        out = sound.samples((root / "fast.raw").read_bytes())
        at = max(range(len(out) // 3, 2 * len(out) // 3), key=lambda i: abs(out[i]))
        out[at:at + RATE * 3 // 50] = array("h", bytes(2 * (RATE * 3 // 50)))
        (root / "fast.raw").write_bytes(sound.raw(out))
        runs.append(1)
    assert sound.faster(data, 1.05, root=tmp_path, deadline=time.monotonic() + 60) is not None
    monkeypatch.setattr(fm, "_run", tool)
    assert sound.faster(data, 1.05, root=tmp_path, deadline=time.monotonic() + 60) is None and len(runs) == 3


def test_a_line_that_cannot_be_spoken_faster_is_named_and_not_a_failure_of_the_job():
    room = 4 * RATE - voice.LEAD
    placed, speeds, bad = voice.lay(script((1, "a"), (2, "b")), [4, 5], [[int(room * 1.05)], [RATE]], lambda n, speed: None)
    assert [x["line"] for x in bad] == [1] and bad[0]["over_ms"] > 0 and speeds == [1.0, 1.0] and placed[1][0] == (4 * RATE + voice.GAP, RATE)


def test_pauses_are_longer_only_where_the_shot_has_room_for_them():
    lay = lambda *lines, shots, lengths: voice.lay(script(*lines), shots, lengths)            # noqa: E731
    gap = lambda row: row[1][0] - row[0][0] - row[0][1]                                      # noqa: E731
    wide, tight = lay((1, "a"), (2, "b"), shots=[5, 5], lengths=[[RATE, RATE], [int(2.3 * RATE), int(2.3 * RATE)]])[0]
    assert gap(wide) == voice.BREATH and gap(tight) == voice.PAUSE + (int(4.8 * RATE) - 2 * int(2.3 * RATE) - voice.PAUSE) and tight[1][0] + tight[1][1] <= 10 * RATE
    assert gap(lay((1, "a"), (None, "b"), shots=[5, 5], lengths=[[RATE, RATE], [RATE]])[0][0]) == voice.PAUSE      # the next line may need that time


FIVE = ("en", "fr", "de", "es", "ar")
LONG = script(*((n, {c: f"{c} line {n}." for c in FIVE}) for n in (1, 2)))


def _speaks(st, seconds):
    """Every sentence takes ``seconds`` times its shot, with the silence of real voices. Returns the calls."""
    real, calls, shots = st.azure.services, [], _shots(st)

    class Real:
        def __init__(self, inner):
            self.inner = inner

        def speak(self, words, language, name):
            self.inner.speak(words, language, name)
            calls.append((language, words))
            return spoken((shots[0] - 0.2 - 0.17) * seconds(language), seed=len(calls))
    st.azure.services = lambda meter: Real(real(meter))
    return calls


def _five(st):
    doc = ask(st, "voice", voice=voiced(keep(st, LONG).json()["script"], *FIVE))
    assert st.approve(doc, st.preview(doc).json()).status_code == 202
    return run(st)[1]


@pytest.fixture
def rich(monkeypatch, studio):  # noqa: F811
    for k in ("STUDIO_FINISHING_PREVIEW_MICRO", "STUDIO_FINISHING_DAILY_MICRO"):
        studio.env[k] = "50000000"
        monkeypatch.setenv(k, "50000000")
    return studio


def test_a_whole_voice_over_in_five_languages_with_the_silence_of_real_voices_is_made(rich):
    """As on Dec 31: every line about 4% too long for its shot, in every language."""
    st = rich
    calls = _speaks(st, lambda language: 1.05)
    report = _five(st)
    assert (report["state"], report["kind"]) == ("ready", "voice"), report
    assert {f["name"] for f in st.get(f"film-versions/{vid(1)}").json()["files"] if f["name"].endswith("mp4")} == {f"voice-{c}.mp4" for c in FIVE} and len(calls) == len(set(calls)) == 10


def test_a_line_that_is_really_too_long_stores_nothing_and_asks_no_voice_again(rich):
    st = rich
    films = {k: (v["etag"], v["path"].read_bytes()) for k, v in st.s.container.objects.items()}
    calls = _speaks(st, lambda language: 1.2 if language == "de" else 1.05)
    report = _five(st)
    assert (report["state"], report["reason"]) == ("failed", "line_too_long"), report
    v = st.get(f"film-versions/{vid(1)}").json()
    assert not v["files"] and not [k for k in st.outputs.objects if vid(1) in k] and "de" in str(v) and st.queue.rows == []
    assert len(calls) == len(set(calls)) == 10 and {k: (v["etag"], v["path"].read_bytes()) for k, v in st.s.container.objects.items()} == films


def _shots(st):
    doc = ask(st, "voice", voice=voiced(keep(st, TEXT).json()["script"], "en"))
    st.approve(doc, st.preview(doc).json(), 9)
    shots = fv.Store(st.table).get(vid(9))["base"]["shots"]
    assert run(st)[1]["state"] == "ready" and len(set(shots)) == 1
    return shots


# ------------------------------------------------------------------ 9: what the log says
def test_a_refusal_names_its_step_in_the_log_and_the_reason_stays_a_fixed_word(studio, monkeypatch, capfd):  # noqa: F811
    st = studio
    monkeypatch.setattr(sound, "picture", lambda path, **_: path.name)
    name = keep(st, TEXT).json()["script"]
    doc = ask(st, "voice", voice=voiced(name, "en"))
    st.approve(doc, st.preview(doc).json())
    report = run(st)[1]
    assert (report["state"], report["reason"], report["step"], report["kind"]) == ("failed", "version_unexpected", "picture", "voice")
    st.checked("lv-version-read", st.get(f"film-versions/{vid(1)}"))


# ------------------------------------------------------------------ 4: one start works through the line
def words(st, n, task="translate"):
    """A translation, or a stand-in for a description: only its settings tell the job that nobody waits for it."""
    name = keep(st, TEXT).json()["script"]
    doc = ask(st, "words", words={"task": "translate", "script": name, "to": ["it"]})
    assert st.approve(doc, st.preview(doc).json(), n).status_code == 202


@pytest.fixture
def waits(monkeypatch, studio):  # noqa: F811
    for k in ("STUDIO_FINISHING_PREVIEW_MICRO", "STUDIO_FINISHING_DAILY_MICRO"):
        studio.env[k] = "50000000"
        monkeypatch.setenv(k, "50000000")
    background, real = set(), fv.Store.about
    monkeypatch.setattr(fv.Store, "about", lambda self, v: (real(self, v)[0], v in background))
    return background


def test_what_someone_waits_for_goes_first_and_one_start_does_everything(studio, waits):  # noqa: F811
    st = studio
    for n in range(1, 6):
        words(st, n)
        waits.add(vid(n))
    words(st, 6)
    st.s.clock.t += timedelta(seconds=1)
    assert run(st)[0] == 0 and st.queue.rows == []
    assert [(r["version"], r["state"]) for r in st.lines] == [(vid(n), "ready") for n in (6, 1, 2, 3, 4, 5)]
    assert run(st)[1]["idle"]


def test_a_description_is_known_by_its_task_alone(studio, monkeypatch):  # noqa: F811
    st = studio
    words(st, 1)
    store = fv.Store(st.table)
    assert store.about(vid(1)) == ("words", False) and store.about(vid(2)) == ("unknown", False)
    monkeypatch.setattr(store, "_read", lambda key: ({"kind": "words", "settings": {"words": {"task": "describe"}}}, "e"))
    assert store.about(vid(1)) == ("words", True)

    def down(key):
        raise fv.VersionUncertain("versions_unavailable")
    monkeypatch.setattr(store, "_read", down)
    assert store.about(vid(1)) == ("unknown", False)


def test_what_arrives_during_a_run_takes_its_place_and_what_is_left_goes_back_at_once(studio, waits, monkeypatch):  # noqa: F811
    st, now = studio, {"t": 0.0}
    for n in (1, 2, 3):
        words(st, n)
        waits.add(vid(n))
    st.s.clock.t += timedelta(seconds=1)
    real, order = job.one_message, []

    def slow(queue, store, limits, message, **kw):
        order.append((message.content, kw["ends"]))
        now["t"] += 350
        if len(order) == 1:
            words(st, 4)
            st.s.clock.t += timedelta(seconds=1)
        kw["ends"], kw["clock"] = None, time.monotonic                                         # the times in it are real, this test's clock is not
        return real(queue, store, limits, message, **kw)
    monkeypatch.setattr(job, "one_message", slow)
    lines = []
    env = {**st.env, "STUDIO_REFERENCE_CONTAINER": "https://synthetic.blob.core.windows.net/references"}
    code = job.every_message(st.queue, fv.Store(st.table), fv.Limits(env), lines.append, clock=lambda: now["t"],
                             films=st.s.container, uploads=st.s.images, outputs=st.outputs, services=st.azure.services)
    assert code == 0 and order == [(vid(1), job.WORK_SECONDS), (vid(4), job.WORK_SECONDS)] and lines[-1] == {"left": 2}                 # 140 seconds are too few for another
    assert sorted(r["content"] for r in st.queue.rows) == [vid(2), vid(3)] and all(r["at"] <= st.s.clock() for r in st.queue.rows)


def test_a_later_message_that_ran_out_of_the_starts_time_is_tried_again_with_all_of_it(studio, monkeypatch):  # noqa: F811
    st = studio
    st.made(1)

    def late(*a, **k):
        raise fm.MediaRefused("took_too_long")
    monkeypatch.setattr(job, "_film", late)
    store, limits = fv.Store(st.table), fv.Limits(st.env)
    parts = {"films": st.s.container, "uploads": st.s.images, "outputs": st.outputs}
    act, report = job.handle(vid(1), store, limits, ends=time.monotonic() + 500, **parts)
    assert (report["state"], report["reason"]) == ("approved", "took_too_long") and act > 0
    assert job.handle(vid(1), store, limits, **parts)[1]["state"] == "failed"                                    # with a whole start's time it is final


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


def _start(st, clock, **more):
    lines = []
    env = {**st.env, "STUDIO_REFERENCE_CONTAINER": "https://synthetic.blob.core.windows.net/references"}
    job.every_message(st.queue, fv.Store(st.table), fv.Limits(env), lines.append, clock=clock,
                      **{"films": st.s.container, "uploads": st.s.images, "outputs": st.outputs, "services": st.azure.services, **more})
    return lines


@pytest.mark.parametrize("slow", ["queue", "table"])
def test_a_slow_look_at_the_queue_uses_the_same_time_and_costs_no_run(studio, monkeypatch, slow):  # noqa: F811
    """No message, not even the first, starts with less time than its work may take, or gets a new end."""
    st, clock = studio, Clock()
    st.made(1)                                                       # a film: 600 of the 840 seconds must be left
    before = {k: dict(v) for k, v in st.table.rows.items()}

    def late(real):
        def wrapped(*a, **k):
            clock.t += 300
            return real(*a, **k)
        return wrapped
    if slow == "queue":
        monkeypatch.setattr(st.queue, "receive_messages", late(st.queue.receive_messages))
    else:
        monkeypatch.setattr(fv.Store, "about", late(fv.Store.about))
    monkeypatch.setattr(job, "make", lambda *a, **k: pytest.fail("started too late"))
    assert _start(st, clock) == [{"left": 1}]
    assert {k: dict(v) for k, v in st.table.rows.items()} == before and [r["at"] <= st.s.clock() for r in st.queue.rows] == [True]


def test_time_lost_inside_the_claim_is_seen_before_the_run_is_counted(studio, monkeypatch):  # noqa: F811
    st, clock, real = studio, Clock(), fv.Store._budget
    st.made(1)
    before = {k: dict(v) for k, v in st.table.rows.items()}

    def slow(self, project):
        clock.t += 300
        return real(self, project)
    monkeypatch.setattr(fv.Store, "_budget", slow)
    monkeypatch.setattr(job, "make", lambda *a, **k: pytest.fail("started too late"))
    lines = _start(st, clock)
    assert (lines[0]["state"], lines[0]["reason"], lines[1]) == ("waiting", "no_time_left", {"left": 1})
    assert {k: dict(v) for k, v in st.table.rows.items()} == before


def test_every_message_has_the_starts_one_end_and_nothing_is_paid_or_stored_after_it(studio, waits, monkeypatch):  # noqa: F811
    st, clock, ends = studio, Clock(), []
    words(st, 1)
    words(st, 2)
    st.s.clock.t += timedelta(seconds=1)

    def make(version, *, deadline, mine, check, **_):  # noqa: F811
        ends.append(deadline)
        check()
        clock.t += 400 if len(ends) == 1 else 450                   # the second one works past the end
        mine()
        return {"files": []}, None
    monkeypatch.setattr(job, "make", make)
    monkeypatch.setattr(fv.Store, "finish", lambda self, mine, state, **r: pytest.fail(state) if clock.t > job.WORK_SECONDS + job.LAST_SECONDS else True)
    lines = _start(st, clock)
    assert ends == [job.WORK_SECONDS] * 2 and lines[1]["reason"] == "took_too_long" and lines[1]["state"] == "approved"


@pytest.mark.parametrize("slow", ["still_mine", "finish", "_stored_bytes"])
def test_time_lost_in_the_last_readings_is_seen_before_the_write(studio, waits, monkeypatch, slow):  # noqa: F811
    """The clock moves inside the reading, after every earlier look at it: still no file, and no final word."""
    st, lost = studio, {"t": 0.0, "on": slow == "still_mine"}
    words(st, 1)
    uploads, commits = [], []

    def after(owner, name, **k):
        real = getattr(owner, name)

        def wrapped(*a, **kw):
            out = real(*a, **kw)
            lost["t"] += 900 * lost["on"]
            return out
        monkeypatch.setattr(owner, name, wrapped)
    if slow == "still_mine":
        after(fv.Store, "still_mine")
    if slow == "finish":
        after(fv.Store, "_budget")                                   # the last thing that is read before the final write
    if slow == "_stored_bytes":
        after(job, "_stored_bytes")
    kept, end = job._keep, fv.Store._commit
    monkeypatch.setattr(job, "_keep", lambda *a: (lambda r: uploads.append(1) or lost.update(on=True) or r)(kept(*a)))
    monkeypatch.setattr(fv.Store, "_commit", lambda self, *ops: commits.append(ops) or end(self, *ops))
    env = {**st.env, "STUDIO_REFERENCE_CONTAINER": "https://synthetic.blob.core.windows.net/references"}
    t0 = time.monotonic()
    act, report = job.handle(vid(1), fv.Store(st.table), fv.Limits(env), films=st.s.container, uploads=st.s.images, outputs=st.outputs, services=st.azure.services,
                             clock=lambda: time.monotonic() + lost["t"], ends=t0 + job.WORK_SECONDS)
    assert len(uploads) == (0 if slow == "still_mine" else 1)
    assert len(commits) == 1 and act == 60 and report["state"] == "waiting"                          # the run's own count and nothing after it
    row = fv.Store(st.table).get(vid(1))
    assert row["state"] == "approved" and row["leaseEndsAt"] and not [k for k in st.outputs.objects if slow == "still_mine"]
    monkeypatch.setattr(fv.Store, "_commit", end)
    st.s.clock.t += fv.LEASE + timedelta(seconds=1)                                                  # and it is settled like a run that died
    lost.update(t=0.0, on=False)
    assert run(st)[1]["state"] == "ready"


def test_one_broken_message_does_not_keep_the_others(studio, waits, monkeypatch):  # noqa: F811
    st = studio
    for n in (1, 2, 3):
        words(st, n)
    st.s.clock.t += timedelta(seconds=1)
    real = job.one_message

    def broken(queue, store, limits, message, **kw):
        if message.content == vid(1):
            raise fv.VersionUncertain("versions_unavailable")
        return real(queue, store, limits, message, **kw)
    monkeypatch.setattr(job, "one_message", broken)
    assert run(st)[0] == 5
    back = {r["content"]: r["at"] <= st.s.clock() for r in st.queue.rows}
    assert back == {vid(1): False, vid(2): True, vid(3): True}                                                   # the broken one waits out its hidden time


def test_a_message_that_keeps_coming_back_ends_the_start():
    class Again:
        def __init__(self):
            self.put, self.m = [], SimpleNamespace(content=vid(1), dequeue_count=1)

        def receive_messages(self, **_):
            return [self.m] if len(self.put) < 4 else []

        def update_message(self, m, *, visibility_timeout):
            self.put.append(visibility_timeout)
    q = Again()
    store = SimpleNamespace(about=lambda v: ("words", False), claim=lambda v, limits, in_time: ("later", 1))
    lines = []
    assert job.every_message(q, store, None, lines.append, films=None, uploads=None, outputs=None) == 0
    assert q.put == [1, 1, 1, 300] and [x["state"] for x in lines] == ["waiting"] * 3


# ------------------------------------------------------------------ 8: more than three appearances
def test_a_logo_on_twelve_shots_is_one_pass_and_its_test_pictures_fit_one_answer(studio):  # noqa: F811
    from studio_durable_gateway import versions as gwv
    st = studio
    image = st.upload(logo_file(ink="white")).json()["image"]
    seconds = st.preview(st.ask(image)).json()["seconds"]
    step = seconds * 1000 // 12
    many = [show(start_ms=i * step, end_ms=i * step + max(500, step // 2), fade_in_ms=0, fade_out_ms=0, position=fl.POSITIONS[i % 5]) for i in range(12)]
    for n, kind in ((1, "stills"), (2, "film")):
        doc = {**st.ask(image, kind), "logo": {"image": image, "appearances": many}}
        seen = st.preview(doc)
        st.checked("lv-version-preview", seen, doc)
        assert st.approve(doc, seen.json(), n).status_code == 202
        assert st.run()[1]["state"] == "ready"
        st.checked("lv-version-read", st.get(f"film-versions/{vid(n)}"))
    stills = st.get(f"film-versions/{vid(1)}/stills")
    st.checked("lv-version-stills", stills)
    assert len(stills.json()["stills"]) == 12
    assert not gwv.payload_ok("lv-version-preview", {**doc, "logo": {"image": image, "appearances": many + many[:1]}})
    assert fl.MAX_APPEARANCES == gwv.MAX_APPEARANCES == 12
