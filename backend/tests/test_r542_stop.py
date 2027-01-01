"""Release 5.4.2: the owner's "Stop the services" and "Start the services", and the one project that may have versions.

WorkSpace's HIGHs on 543a0a7: no interleaving of Stop, Start and an approval loses approved work; a run looks before every
paid call; only the one project's owner; what 5.4.0 counted stays; and Stop works with broken settings."""
import json
from datetime import timedelta
from uuid import uuid4

import pytest
from azure.core.exceptions import ServiceRequestError

import azure_post
import film_version_routes as fvr
import film_versions as fv
import finishing_job_main as fj
import finishing_services as fs
from test_r54_part2 import ENV, OTHER_H, OWNER_H, P1, PROJECT, approved, begun, gave, make, reason, studio, vid, world      # noqa: F401  (fixtures)


# ------------------------------------------------------------------ the table's rules
def test_nothing_is_approved_or_run_after_a_stop_and_all_of_it_goes_on_after_start(world):      # noqa: F811
    store, limits, clock, _ = world
    approved(store, limits, 1)
    begun(store, limits, 2)
    store.stop(P1)
    at = store.state(P1)["stoppedAt"]
    clock.go(minutes=1)
    store.stop(P1)
    assert (store.state(P1)["stops"], store.state(P1)["stoppedAt"]) == (2, at)                      # every press counts; the first time is kept
    money = store.money(P1, limits)
    assert reason(store.approve, vid(2), limits) == "services_stopped" and store.get(vid(2))["state"] == "intent"
    assert reason(begun, store, limits, 3) == "services_stopped" and store.get(vid(3)) is None
    assert store.claim(vid(1), limits) == ("later", 300) and store.get(vid(1))["state"] == "approved" and store.money(P1, limits) == money
    store.start(P1)
    store.start(P1)
    assert store.approve(vid(2), limits)["state"] == "approved" and store.claim(vid(1), limits)[0] == "work"


def test_a_stop_between_the_read_and_the_write_wins(world):      # noqa: F811
    store, limits, _, table = world
    begun(store, limits, 1)
    table.during = lambda: fv.Store(table, clock=store.clock).stop(P1)
    assert reason(store.approve, vid(1), limits) == "services_stopped" and store.money(P1, limits)["reserved_micro"] == 0
    store.start(P1)
    store.approve(vid(1), limits)
    table.during = lambda: fv.Store(table, clock=store.clock).stop(P1)
    assert store.claim(vid(1), limits) == ("later", 300) and store.money(P1, limits)["spent_micro"] == 0 and store.get(vid(1))["runs"] == 0


def test_a_run_from_before_a_stop_is_not_revived_by_a_quick_start(world):      # noqa: F811
    store, limits, *_ = world
    approved(store, limits)
    _, mine = store.claim(vid(1), limits)
    assert not store.stopped_for(mine)
    store.stop(P1)
    store.start(P1)
    assert store.stopped_for(mine)
    store.give_back(mine, "services_stopped")
    _, new = store.claim(vid(1), limits)
    assert new["runs"] == 2 and not store.stopped_for(new)


def test_a_result_that_was_whole_before_the_stop_is_kept(world):      # noqa: F811
    store, limits, *_ = world
    approved(store, limits)
    _, mine = store.claim(vid(1), limits)
    store.stop(P1)
    assert store.finish(mine, "ready", receipt=gave(), used=1) and store.get(vid(1))["state"] == "ready"


def test_a_stop_survives_midnight_and_the_runs_of_a_day_do_not(world):      # noqa: F811
    store, limits, clock, _ = world
    approved(store, limits)
    _, mine = store.claim(vid(1), limits)
    store.finish(mine, "ready", receipt=gave(), used=1)
    store.stop(P1)
    assert store.state(P1)["runs"] == 1
    clock.go(days=2)
    b = store.state(P1)
    assert (b["runs"], b["stops"]) == (0, 1) and b["stoppedAt"]


def test_the_one_project_is_written_once_and_a_changed_setting_never_begins_a_second_budget(world):      # noqa: F811
    store, limits, _, table = world
    other = str(uuid4())
    approved(store, limits)
    begun(store, limits, 5)
    assert store.installed(P1) and not store.installed(other)
    before = {k: v["doc"] for k, v in table.rows.items()}
    limits.project = other                                                                          # the setting names another project
    assert reason(begun, store, limits, 2, project=other) == "versions_off"
    assert reason(store.approve, vid(5), limits) == "versions_off" and store.claim(vid(1), limits) == ("held", None)
    assert reason(store.stop, other) == "versions_off" and reason(store.start, other) == "versions_off"
    assert {k: v["doc"] for k, v in table.rows.items()} == before                                   # nothing was written, nothing starts at zero
    limits.project = None
    assert store.claim(vid(1), limits) == ("held", None) and reason(begun, store, limits, 2) == "versions_off"
    # another project's uploads, and a repeated request for an intent that is already there
    assert reason(store.count_upload, other, "x", 1, limits) == "versions_off" and reason(begun, store, limits, 5) == "versions_off"
    limits.project = other
    assert reason(begun, store, limits, 5) == "versions_off" and reason(store.count_upload, P1, "x", 1, limits) == "versions_off"
    assert {k: v["doc"] for k, v in table.rows.items()} == before
    limits.project = P1
    store.count_upload(P1, "x", 7, limits)
    assert store.money(P1, limits)["stored_bytes"] >= 7 and begun(store, limits, 5)["state"] == "intent"


@pytest.mark.parametrize("press", ["begin", "stop"])
def test_rows_of_another_project_keep_everything_off_until_a_person_moved_them(world, press):      # noqa: F811
    store, limits, _, table = world
    table.rows.clear()
    theirs = str(uuid4())                                                                           # as 5.4.0 counted a picture of another project
    store._commit(("budget:" + theirs, {"project": theirs, "day": store.clock().date().isoformat(), "spent": 0, "reserved": 0, "previewSpent": 0, "previewReserved": 0, "stored": 5}, None))
    assert reason(begun, store, limits, 1) == "versions_off" if press == "begin" else reason(store.stop, P1) == "versions_off"
    assert not [k for k in table.rows if k[1] == "installation"]


def test_two_first_requests_at_once_make_one_installation(world):      # noqa: F811
    store, limits, _, table = world
    table.rows.clear()
    table.during = lambda: fv.Store(table, clock=store.clock).stop(P1)
    store.stop(P1)
    assert store.state(P1)["stops"] == 2 and store.installed(P1)


@pytest.mark.parametrize("first", ["upload", "stop", "begin"])
@pytest.mark.parametrize("second", ["upload", "stop"])
def test_two_projects_at_the_very_first_moment_leave_one_installation_and_one_budget(world, first, second):      # noqa: F811
    """Whatever comes in between any two steps of the first request, only one project's money and bytes are ever counted."""
    store, limits, clock, table = world
    other, left = str(uuid4()), [0]

    def act(s, what, project):
        lim = fv.Limits(ENV | {"STUDIO_FINISHING_PROJECT": project if what == "begin" else "none"})
        return {"upload": lambda: s.count_upload(project, "a", 5, lim), "stop": lambda: s.stop(project), "begin": lambda: begun(s, lim, 1)}[what]()

    def tried(*a):
        try:
            act(*a)
        except fv.VersionRefused as no:
            assert str(no) == "versions_off"
    real = {n: getattr(table, n) for n in ("get_entity", "submit_transaction", "query_entities")}
    for step in range(30):                                                                          # the other request runs whole before table call number ``step``
        table.rows.clear()
        left[0], inside = step, []

        def between(name, inside=inside):
            def call(*a, **k):
                if not inside:
                    if left[0] == 0:
                        inside.append(1)
                        tried(fv.Store(table, clock=clock), second, other)
                        inside.clear()
                    left[0] -= 1
                return real[name](*a, **k)
            return call
        for n in real:
            setattr(table, n, between(n))
        tried(store, first, P1)
        for n in real:
            setattr(table, n, real[n])
        counted = {v["project"] for v in table.rows.values()}
        assert len(counted) == 1 and (fv.PARTITION, "installation") in table.rows, (step, counted)
        if left[0] >= 0:                                                                            # every gap of the first request was tried
            break
    assert step > 4


def test_what_the_release_before_counted_stays(world):      # noqa: F811
    store, limits, _, table = world
    old = {"project": P1, "day": store.clock().date().isoformat(), "spent": 5, "reserved": 0, "previewSpent": 0, "previewReserved": 0, "stored": 1234}
    table.rows.clear()
    store._commit(("budget:" + P1, old, None), (f"upload:{P1}:a", {"project": P1, "size": 1234, "at": store.clock().isoformat()}, None))
    store.count_upload(P1, "a", 1234, limits)                                                       # the same picture again
    store.count_upload(P1, "b", 6, limits)
    assert store.money(P1, limits)["stored_bytes"] == 1240 and store.money(P1, limits)["spent_micro"] == 5
    store.stop(P1)
    assert store.state(P1)["stored"] == 1240


# ------------------------------------------------------------------ through the API and the job
def press(st, what, headers=OWNER_H, project=None):
    url = st.url("film-services/" + what)
    return st.s.api.post(url.replace(PROJECT, project) if project else url, headers=headers)


def test_stop_and_start_leave_every_message_where_it_is(studio):      # noqa: F811
    st = studio
    st.made()
    got = press(st, "stop")
    st.checked("lv-services-stop", got, {})
    doc = got.json()
    assert got.status_code == 200 and [doc[k] for k in ("stopped", "running", "waiting", "failed")] == [True, 0, 1, []] and len(st.queue.rows) == 1
    assert st.run()[1]["state"] == "waiting" and len(st.queue.rows) == 1                            # a start that Azure still makes: nothing is done or lost
    st.checked("lv-services", st.get("film-services"))
    got = press(st, "start")
    st.checked("lv-services-start", got, {})
    assert got.json()["stopped"] is False and [r["content"] for r in st.queue.rows] == [vid(1)]     # no browser is needed after this
    st.s.clock.t += timedelta(minutes=6)
    assert st.run()[1]["state"] == "ready" and st.queue.rows == [] and st.get("film-services").json()["runs_today"] == 1


@pytest.mark.parametrize("order", [["stop"], ["stop", "start"], ["stop", "stop", "start"], ["stop", "start", "stop", "start"]])
def test_an_approval_between_its_message_and_its_write_keeps_its_message_in_every_order(studio, monkeypatch, order):      # noqa: F811
    st = studio
    doc = st.ask(st.upload().json()["image"])
    seen = st.preview(doc).json()
    real = fv.Store.approve

    def late(self, *a, **k):                                                                        # the message is sent; now the presses arrive
        for what in order:
            assert press(st, what).status_code == 200
        return real(self, *a, **k)
    monkeypatch.setattr(fv.Store, "approve", late)
    got = st.approve(doc, seen)
    monkeypatch.setattr(fv.Store, "approve", real)
    assert [r["content"] for r in st.queue.rows] == [vid(1)]
    if order[-1] == "stop":
        assert got.status_code == 409 and "services_stopped" in got.text
        press(st, "start")
        got = st.approve(doc, seen)                                                                 # the same request again
    assert got.json()["state"] == "approved" and st.run()[1]["state"] == "ready"


def test_a_run_that_was_working_at_the_stop_goes_on_after_start(studio, monkeypatch):      # noqa: F811
    st = studio
    st.made()
    real, before = fj.fm.make_film, len(st.outputs.objects)

    def slow(*a, **kw):                                                                             # Stop and Start both while it works
        made = real(*a, **kw)
        assert press(st, "stop").json()["running"] == 1 and press(st, "start").status_code == 200
        return made
    monkeypatch.setattr(fj.fm, "make_film", slow)
    got = st.run()[1]
    assert got["reason"] == "services_stopped" and len(st.outputs.objects) == before and len(st.queue.rows) == 1      # nothing was stored by the stopped run
    monkeypatch.setattr(fj.fm, "make_film", real)
    st.s.clock.t += timedelta(minutes=15)
    assert st.run()[1]["state"] == "ready"


def test_nothing_new_is_approved_while_stopped_and_the_same_request_works_after_start(studio):      # noqa: F811
    st = studio
    doc = st.ask(st.upload().json()["image"])
    seen = st.preview(doc).json()
    press(st, "stop")
    got = st.approve(doc, seen)
    assert got.status_code == 409 and "services_stopped" in got.text and st.queue.rows == []
    press(st, "start")
    assert st.approve(doc, seen).json()["state"] == "approved" and st.run()[1]["state"] == "ready"


class _Azure:
    """Counts what is really paid: every request that carries text."""

    def __init__(self, during=None):
        self.paid, self.during = 0, during or {}

    def __call__(self, url, *, headers, body, limit, before):
        before()
        self.paid += 1
        hook = self.during.pop(self.paid, None)
        if hook:
            hook()
        return 200, json.dumps([{"translations": [{"text": "x", "to": "fr"}]} for _ in json.loads(body)]).encode()


def test_the_stop_is_looked_at_before_every_request_not_only_every_method(monkeypatch):
    stopped = [False]

    def check():
        if stopped[0]:
            raise fj.TryAgain("services_stopped")
    azure = _Azure({1: lambda: stopped.__setitem__(0, True)})                                       # Stop while the first of several requests is on its way
    monkeypatch.setattr(fs, "settings", lambda env: env)
    monkeypatch.setattr(fs.Services, "_prove", lambda *a: None)
    env = {"STUDIO_TRANSLATOR_RESOURCE": "r", "STUDIO_TRANSLATOR_HOST": "https://x", "STUDIO_TRANSLATOR_SKU": "S1/eastus"}
    s = fs.Services(env, lambda scope: "t", fs.Meter(before=check, translate=10**6), post=azure)
    with pytest.raises(fj.TryAgain, match="services_stopped"):
        s.translate(["a" * 900] * (3 * fs.TEXTS_AT_ONCE), "en", "fr")
    assert azure.paid == 1
    # and after the slow steps before a request: the token and the proof of the account
    stopped[0] = False
    azure = _Azure()
    s = fs.Services(env, lambda scope: stopped.__setitem__(0, True) or "t", fs.Meter(before=check, translate=10**6), post=azure)
    with pytest.raises(fj.TryAgain):
        s.translate(["a"], "en", "fr")
    assert azure.paid == 0


def test_a_stop_during_the_connection_sends_nothing(monkeypatch):
    """Over a real socket: the service accepts the connection slowly; the Stop arrives before the request is written."""
    import socket
    import threading
    stopped, got = [False], []
    server = socket.create_server(("127.0.0.1", 0))

    def serve():
        for _ in range(2):
            conn, _a = server.accept()
            with conn:
                conn.settimeout(5)
                data = conn.recv(65536)
                got.append(data)
                if data:
                    conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 38\r\nConnection: close\r\n\r\n" + b'[{"translations": [{"text": "bonjour"}]}]'[:38])
    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    real = socket.create_connection

    def slow(address, **kw):
        out = real(address, **kw)
        stopped[0] = stopped[0] or bool(got)                                                        # the first request passes, the second one is stopped here
        return out
    monkeypatch.setattr(azure_post.socket, "create_connection", slow)

    def check():
        if stopped[0]:
            raise fj.TryAgain("services_stopped")
    monkeypatch.setattr(fs, "settings", lambda env: env)
    monkeypatch.setattr(fs.Services, "_prove", lambda *a: None)
    env = {"STUDIO_TRANSLATOR_RESOURCE": "r", "STUDIO_TRANSLATOR_HOST": "http://127.0.0.1:%d" % server.getsockname()[1], "STUDIO_TRANSLATOR_SKU": "S1/eastus"}
    s = fs.Services(env, lambda scope: "t", fs.Meter(before=check, translate=10**6))
    try:
        s.translate(["hello"], "en", "fr")
    except fs.MediaRefused:                                                                         # the short synthetic answer does not matter here
        pass
    with pytest.raises(fj.TryAgain, match="services_stopped"):
        s.translate(["hello"], "en", "fr")
    thread.join(10)
    server.close()
    assert len(got) == 2 and got[0].startswith(b"POST ") and got[1] == b""


def test_only_the_owner_of_the_one_project_may_press_or_read(studio, monkeypatch):      # noqa: F811
    st = studio
    st.made()
    assert {press(st, "stop", OTHER_H).status_code, press(st, "start", OTHER_H).status_code, st.get("film-services", headers=OTHER_H).status_code} == {403}
    assert press(st, "pause").status_code in (404, 405)
    monkeypatch.setenv("STUDIO_FINISHING_PROJECT", str(uuid4()))                                    # the owner of any other project
    assert press(st, "stop").status_code == st.get("film-services").status_code == 403
    assert press(st, "start").status_code == 404 and st.get("film-versions").status_code == 404
    assert fv.Store(st.table).state(PROJECT)["stops"] == 0


@pytest.mark.parametrize("name,value", [("STUDIO_FINISHING_DAILY_MICRO", "x"), ("STUDIO_FINISHING_PRICES_READ", ""), ("STUDIO_VERSIONS_CONTAINER", ""), ("STUDIO_FINISHING_QUEUE", "x"), ("R184_LONG_VIDEO_MODE", "0")])
def test_stop_works_with_a_broken_setting_while_a_job_is_active(studio, monkeypatch, name, value):      # noqa: F811
    st = studio
    st.made()
    _, mine = fv.Store(st.table).claim(vid(1), fv.Limits(st.env))
    monkeypatch.setenv(name, value)
    got = press(st, "stop")
    st.checked("lv-services-stop", got, {})
    assert [got.json()[k] for k in ("stopped", "running", "money")] == [True, 1, None] and fv.Store(st.table).stopped_for(mine)
    st.checked("lv-services", st.get("film-services"))
    assert press(st, "start").status_code == 404 and st.get("film-services").json()["stopped"] is True


def test_not_installed_is_only_what_the_deployment_itself_says(studio, monkeypatch):      # noqa: F811
    st = studio
    for value in (None, "", "broken"):                                                              # unknown, and nothing is marked anywhere
        monkeypatch.delenv("STUDIO_FINISHING_PROJECT") if value is None else monkeypatch.setenv("STUDIO_FINISHING_PROJECT", value)
        got = press(st, "stop")
        assert got.status_code == 503 and "services_unknown" in got.text and st.get("film-services").status_code == 503
    assert not [k for k in st.table.rows if k[1].startswith(("budget:", "installation"))]
    monkeypatch.setenv("STUDIO_FINISHING_PROJECT", "none")
    fv.Store(st.table).count_upload(PROJECT, "picture", 5, fv.Limits({**st.env, "STUDIO_FINISHING_PROJECT": "none"}))      # stage A's own rows are no installation
    got = press(st, "stop")
    st.checked("lv-services-stop", got, {})
    assert got.json() == {"installed": False} and press(st, "stop", OTHER_H).status_code == 403
    monkeypatch.setenv("STUDIO_FINISHING_PROJECT", PROJECT)
    st.made()
    for value in ("none", str(uuid4())):                                                            # the table knows better than a changed setting
        monkeypatch.setenv("STUDIO_FINISHING_PROJECT", value)
        assert press(st, "stop").status_code == st.get("film-services").status_code == (503 if value == "none" else 403)


def test_start_needs_the_scope_and_stop_does_not(studio, monkeypatch):      # noqa: F811
    st = studio
    monkeypatch.setenv("STUDIO_INTAKE_PAUSED", "all")
    assert press(st, "stop").status_code == 200 and press(st, "start").status_code == 503 and fv.Store(st.table).state(PROJECT)["stoppedAt"]


def test_an_unreadable_table_is_never_said_to_be_stopped(studio, monkeypatch):      # noqa: F811
    def down():
        raise ServiceRequestError("synthetic")
    monkeypatch.setattr(fvr, "_versions_table", down)
    assert press(studio, "stop").status_code == 503
