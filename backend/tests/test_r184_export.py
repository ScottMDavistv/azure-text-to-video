"""R184 owner download (P12a finding 12-26): with R184_LONG_VIDEO_MODE=1 the export route proves the
final from the capacity ledger's records, not from a 5.2.2 publication row. Real main.app route, real
stored quote, fake ledger client and in-memory Blob container. No Azure, no Fal."""
import json
from hashlib import sha256

import pytest

import long_video_routes as routes
from ledger_client import COMMITTED, REFUSED, UNAVAILABLE, Outcome
from test_long_video_hosted import OTHER_H, OWNER_H, PROJECT, world  # noqa: F401
from test_r522_ledger_split import split  # noqa: F401

DATA = b"\x00\x00\x00\x18ftypmp42" + bytes(range(256)) * 20000          # over two 2 MiB read chunks


class Ledger:
    def __init__(self, approval, archives):
        self.approval, self.archives, self.reads, self.down = approval, archives, [], False

    def read(self, kind, body=None):
        self.reads.append(kind)
        if self.down:
            return Outcome(UNAVAILABLE)
        if kind == "final":                       # 5.3: none for videos published before it (its own tests: test_r53_api)
            return Outcome(REFUSED, code="not_found")
        got = self.approval if kind == "approval" else self.archives.get(body["item_key"])
        return Outcome(COMMITTED, result=dict(got)) if got is not None else Outcome(REFUSED, code="not_found")

    def command(self, *a, **k):
        pytest.fail("the download must never write to the ledger")


@pytest.fixture
def r(split, monkeypatch):
    w = split
    body = {"shots": [{"prompt": "a red kite", "duration_s": 5}, {"prompt": "a blue kite", "duration_s": 5}]}
    got = w.client.post(f"/projects/{PROJECT}/long-video/quotes", json=body, headers=OWNER_H)
    assert got.status_code == 201, got.text
    q = got.json()
    qid, root = q["quote_id"], f"long-videos/{PROJECT}/{q['quote_id']}/"
    archives = {f"item:{qid}:{i:03d}": {"item": f"item:{qid}:{i:03d}", "bindId": str(i) * 64,
                                      "blobKey": f"{root}shots/{i + 1:03d}/{str(i) * 64}.mp4"} for i in range(2)}
    ledger = Ledger({"project": PROJECT, "quoteDigest": q["quote_digest"], "state": "complete"}, archives)
    monkeypatch.setenv("R184_LONG_VIDEO_MODE", "1")
    monkeypatch.setattr(routes, "_r184_deps", lambda: (ledger, None))
    w.container._put(root + "final.mp4", DATA, "video/mp4", {"sha256": sha256(DATA).hexdigest()})
    w.ledger184, w.final, w.qid = ledger, root + "final.mp4", qid
    w.receipt = {"projectId": PROJECT, "blobKey": w.final, "blobEtag": w.container.objects[w.final]["etag"],
                 "sizeBytes": len(DATA), "sha256": sha256(DATA).hexdigest()}
    w.pin = lambda **c: monkeypatch.setenv("R184_FINAL_RECEIPTS", json.dumps({qid: {**w.receipt, **c}}))
    w.pin()
    w.url = f"/projects/{PROJECT}/long-video/quotes/{qid}/export"
    return w


def test_owner_downloads_the_exact_bytes_without_a_publication_row(r):
    got = r.client.get(r.url, headers=OWNER_H)
    assert got.status_code == 200, got.text
    assert got.content == DATA and got.headers["content-type"] == "video/mp4"
    assert got.headers["cache-control"] == "private, no-store" and got.headers["content-length"] == str(len(DATA))
    assert r.ledger184.reads == ["final", "approval", "archive", "archive"]
    part = r.client.get(r.url, headers={**OWNER_H, "Range": "bytes=5-9"})
    assert part.status_code == 206 and part.content == DATA[5:10]


def test_signed_out_and_other_users_reach_neither_ledger_nor_blob(r):
    reads = len(r.container.reads)
    for headers, code in (({}, 401), (OTHER_H, 403)):
        assert r.client.get(r.url, headers=headers).status_code == code
    assert r.ledger184.reads == [] and len(r.container.reads) == reads


@pytest.mark.parametrize("change,code", [
    (lambda w: w.ledger184.approval.update(state="active"), 404),
    (lambda w: w.ledger184.approval.update(state="cancelled"), 404),
    (lambda w: setattr(w.ledger184, "approval", None), 404),
    (lambda w: w.ledger184.approval.update(quoteDigest="0" * 64), 409),
    (lambda w: w.ledger184.approval.update(project="other"), 409),
    (lambda w: w.ledger184.archives.popitem(), 404),
    (lambda w: next(iter(w.ledger184.archives.values())).update(blobKey="elsewhere.mp4"), 409),
    (lambda w: w.container.objects.pop(w.final), 404),
    (lambda w: w.container.objects[w.final]["path"].write_bytes(DATA[:-1] + b"!"), 409),
    (lambda w: w.container.objects[w.final]["metadata"].clear(), 409),
    (lambda w: w.pin(sha256="0" * 64), 409),
    (lambda w: w.pin(sizeBytes=len(DATA) - 1), 409),
    (lambda w: w.pin(blobEtag='"other"'), 409),
    (lambda w: w.pin(blobEtag="unquoted"), 503),
    (lambda w: w.pin(blobKey="long-videos/x/final.mp4"), 503),
    (lambda w: w.pin(projectId="other"), 503),
    (lambda w: w.pin(extra=1), 503),
    (lambda w: w.container.objects[w.final].update(content_type="text/html"), 409),
    (lambda w: setattr(w.container, "public_access", "blob"), 503),
    (lambda w: setattr(w.ledger184, "down", True), 503),
])
def test_anything_unproven_is_refused(r, change, code):
    change(r)
    got = r.client.get(r.url, headers=OWNER_H)
    assert got.status_code == code, got.text
    assert b"ftyp" not in got.content


def test_a_replaced_final_is_refused_even_when_its_own_metadata_agrees(r):
    """WorkSpace review High 1: new bytes, new size, matching metadata, a new ETag. Then the same with the
    old ETag, so that only the independent digest can refuse it."""
    other = DATA[:100] + b"another video" + DATA[113:]
    assert len(other) == len(DATA) and other != DATA
    r.container._put(r.final, other, "video/mp4", {"sha256": sha256(other).hexdigest()})
    assert r.client.get(r.url, headers=OWNER_H).status_code == 409
    r.container.objects[r.final]["etag"] = r.receipt["blobEtag"]
    got = r.client.get(r.url, headers=OWNER_H)
    assert got.status_code == 409 and b"another video" not in got.content


@pytest.mark.parametrize("raw,code", [(None, 404), ("{}", 404), ("[]", 503), ("not json", 503), ("DUP", 503)])
def test_no_usable_receipt_means_no_download_and_no_blob_read(r, monkeypatch, raw, code):
    reads = len(r.container.reads)
    if raw is None:
        monkeypatch.delenv("R184_FINAL_RECEIPTS")
    else:
        one = json.dumps(r.receipt)
        monkeypatch.setenv("R184_FINAL_RECEIPTS", raw if raw != "DUP" else f'{{"{r.qid}": {one}, "{r.qid}": {one}}}')
    assert r.client.get(r.url, headers=OWNER_H).status_code == code
    assert r.ledger184.reads == ["final"] and len(r.container.reads) == reads


def test_an_unreachable_writer_is_a_503(r, monkeypatch):
    from ledger_identity import LedgerConfigError

    def refuse():
        raise LedgerConfigError("the ledger writer is not the expected protocol and inventory")
    monkeypatch.setattr(routes, "_r184_deps", refuse)
    assert r.client.get(r.url, headers=OWNER_H).status_code == 503


def test_outside_r184_mode_the_publication_row_is_still_required(r, monkeypatch):
    monkeypatch.delenv("R184_LONG_VIDEO_MODE")
    assert r.client.get(r.url, headers=OWNER_H).status_code == 404 and r.ledger184.reads == []


def test_the_live_api_settings_plus_the_new_ones_enable_the_route():
    import long_video_hosted as hosted
    live = {"ENABLE_V50_LONG_VIDEO_QUOTES": "true", "ENABLE_V50_LONG_VIDEO_RESERVATIONS": "true",
            "AZURE_STORAGE_ACCOUNT": "stvrprod41fbffdc", "VIDEO_PROVIDER": "disabled"}
    assert hosted.export_settings(live) is None
    new = {"ENABLE_V50_LONG_VIDEO_EXPORT": "true", "V50_LONG_VIDEO_CONTAINER": "long-video-pilot",
           "V50_LONG_VIDEO_EXPORT_MAX_BYTES": "419430400"}
    assert hosted.export_settings({**live, **new}) == \
        ("https://stvrprod41fbffdc.blob.core.windows.net/long-video-pilot", 419430400)


def test_the_p12a_receipt_setting_is_the_adopters_own_report():
    """The exact line printed by job-r184-adopter-29971660 and the setting deployed from it."""
    import ledger_studio
    qid, project = "abe00d66-9f74-4402-a09f-736f07fd4e86", "2f5544c3-264e-42d4-8efc-89dd73a22f16"
    line = ('{"allArchived": true, "approval": "abe00d66-9f74-4402-a09f-736f07fd4e86", "approvalState": "active", "final": '
            '{"blobEtag": "\\"0x8DF636693F655DC\\"", "blobKey": "long-videos/2f5544c3-264e-42d4-8efc-89dd73a22f16/'
            'abe00d66-9f74-4402-a09f-736f07fd4e86/final.mp4", "sha256": '
            '"f33614ad7b11e1acce065f03ef98b915865eab18508bbfd1a5a2146386569ef2", "sizeBytes": 1330567}, "job": "adopter", '
            '"shots": [{"detail": "recorded", "position": 1, "state": "archived"}]}')
    report = json.loads(line)
    setting = P12A_SETTING
    got = ledger_studio.final_receipt({"R184_FINAL_RECEIPTS": setting}, project, qid)
    assert got == {**report["final"], "projectId": project} and report["approval"] == qid


@pytest.fixture
def two(r, monkeypatch):
    """P13j: the live list with the P12a video, plus this newly finished one, exactly as the script joins them."""
    r.joined = lambda **c: P12A_SETTING[:-1] + f',"{r.qid}":' + json.dumps({**r.receipt, **c}, separators=(",", ":")) + "}"
    monkeypatch.setenv("R184_FINAL_RECEIPTS", P12A_SETTING)
    return r


def test_a_new_final_is_not_served_until_its_receipt_is_added_and_the_old_one_stays(two, monkeypatch):
    import ledger_studio
    old = json.loads(P12A_SETTING)
    (old_qid, old_receipt), = old.items()
    reads = len(two.container.reads)
    assert two.client.get(two.url, headers=OWNER_H).status_code == 404            # today, for any new video
    assert two.ledger184.reads == ["final"] and len(two.container.reads) == reads
    monkeypatch.setenv("R184_FINAL_RECEIPTS", two.joined())
    got = two.client.get(two.url, headers=OWNER_H)
    assert got.status_code == 200 and got.content == DATA
    env = {"R184_FINAL_RECEIPTS": two.joined()}
    assert ledger_studio.final_receipt(env, old_receipt["projectId"], old_qid) == old_receipt
    for headers, code in (({}, 401), (OTHER_H, 403)):
        assert two.client.get(two.url, headers=headers).status_code == code


@pytest.mark.parametrize("change,code", [
    (lambda w: w.ledger184.approval.update(state="active"), 404),                 # unfinished
    (lambda w: w.ledger184.archives.popitem(), 404),                              # a shot is not saved
    (lambda w: w.ledger184.approval.update(quoteDigest="0" * 64), 409),
    (lambda w: w.ledger184.approval.update(project="other"), 409),
    (lambda w: w.container._put(w.final, DATA[:-1] + b"!", "video/mp4",
                                {"sha256": sha256(DATA[:-1] + b"!").hexdigest()}), 409),    # replaced
])
def test_the_joined_list_never_serves_an_unfinished_or_replaced_video(two, monkeypatch, change, code):
    monkeypatch.setenv("R184_FINAL_RECEIPTS", two.joined())
    change(two)
    got = two.client.get(two.url, headers=OWNER_H)
    assert got.status_code == code and b"ftyp" not in got.content


@pytest.mark.parametrize("bad", [{"sha256": "0" * 64}, {"sizeBytes": 5}, {"blobEtag": '"other"'}])
def test_a_wrong_receipt_in_the_joined_list_is_refused(two, monkeypatch, bad):
    monkeypatch.setenv("R184_FINAL_RECEIPTS", two.joined(**bad))
    assert two.client.get(two.url, headers=OWNER_H).status_code == 409


P12A_SETTING = ('{"abe00d66-9f74-4402-a09f-736f07fd4e86":{"projectId":"2f5544c3-264e-42d4-8efc-89dd73a22f16",'
                '"blobKey":"long-videos/2f5544c3-264e-42d4-8efc-89dd73a22f16/abe00d66-9f74-4402-a09f-736f07fd4e86/final.mp4",'
                '"blobEtag":"\\"0x8DF636693F655DC\\"","sizeBytes":1330567,'
                '"sha256":"f33614ad7b11e1acce065f03ef98b915865eab18508bbfd1a5a2146386569ef2"}}')
