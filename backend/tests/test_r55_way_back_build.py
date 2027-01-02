"""Release 5.5 (R243, R256, R219, offline): the build of Studio's way back as a step of its own, and the sealing that asks for its receipt.
Docker and Azure are stand-ins; the script, the reviewed fingerprints and the check inside the image are the real ones."""
import io
import json
import os
import shutil
import signal
import subprocess
import sys
import tarfile
import time
from hashlib import sha256

import pytest

from test_r55_rollout_plans import ROOT, sp, values

BACK = ROOT / "deploy/r55/back"
MP4, GO = ROOT / "deploy/r55/plans/1-mp4.json", BACK / "studio.json"
BUILD = json.loads((BACK / "studio-build.json").read_text())
sha = lambda b: sha256(b).hexdigest()  # noqa: E731
pwsh = pytest.mark.skipif(not shutil.which("pwsh"), reason="needs PowerShell 7")
lines = pytest.mark.skipif(not hasattr(sp, "needs_way_back"), reason="the lines for seal_plan.py are not in yet (v5.5-lane-1.md, For Lane 3)")

FAKE = '''#!{python}
import json, os, sys, time, hashlib, pathlib
here = pathlib.Path(__file__).parent
w = json.loads((here / "world.json").read_text())
a, who = sys.argv[1:], pathlib.Path(sys.argv[0]).name
w["calls"].append([who, *a])
def end(out="", code=0):
    (here / "world.json").write_text(json.dumps(w)); print(out); sys.exit(code)
has = lambda *x: all(k in a for k in x)
fail = next((f for f in w["fail"] if f in " ".join([who, *a])), None)
if fail:
    end("", 1)
if w.get("hang") and w["hang"] in " ".join([who, *a]):                 # ADMIN has time to press Ctrl+C here
    (here / "world.json").write_text(json.dumps({{**w, "hang": ""}})); (here / "hangs").touch(); time.sleep(60)
if who == "az":
    if has("account", "show"): end(a[a.index("--subscription") + 1])
    if has("show-tags"): end(json.dumps(w["tags"]))
    if has("acr", "show"): end(json.dumps({{"public": "Disabled", "bypass": w["bypass"], "admin": False, "anonymous": False}}))
    if has("acr", "update"): w["bypass"] = "AzureServices" if a[a.index("--allow-trusted-services") + 1] == "true" else "None"
    end()
if has("version"): end("linux/amd64")
if has("build") and a[0] == "build": w["dir"] = a[-1]; end()
if a[:2] == ["image", "inspect"]: end(w["digest"] + " linux/amd64")
if "sha256sum" in a: end(hashlib.sha256((pathlib.Path(w["dir"]) / a[-1].removeprefix("/app/")).read_bytes()).hexdigest() + "  " + a[-1])
if "python" in a: end("reads 11 lists of 5.5 and asks for nothing new")
if "imagetools" in a: end("Name: x\\nMediaType: application/vnd.oci.image.manifest.v1+json\\nDigest:    " + w.get("staged", w["digest"]) + "\\n")
end()
'''


GO_ON = ("-Build", "-NobodyElse")


class Kit:
    def __init__(self, tmp):
        """The real script with small sources of our own, whose fingerprints stand in a copy of studio-build.json."""
        self.tmp, self.bin = tmp, tmp / "bin"
        for d in ("kit", "bin", "home", "run"):
            (tmp / d).mkdir()
        files = {"static/index.html": b"page", "studio_durable_gateway/app.py": b"app", "studio_durable_gateway/versions.py": b"versions", "Dockerfile": b"FROM x", **{f"wheels/{n}": b"w%d" % n for n in range(20)}}
        files["MANIFEST.sha256"] = "".join(f"{sha(v)}  ./{k}\n" for k, v in files.items()).encode()
        with tarfile.open(tmp / "kit/studio-back.tar", "w") as t:
            for k, v in files.items():
                i = tarfile.TarInfo("./" + k)
                i.size = len(v)
                t.addfile(i, io.BytesIO(v))
        (tmp / "kit/r55-versions.json").write_text("{}")
        for n in ("build_studio.ps1", "studio_reads.py"):
            shutil.copy(BACK / n, tmp / "kit" / n)
        self.build = {**BUILD, "context_sha256": sha((tmp / "kit/studio-back.tar").read_bytes()), "page_sha256": sha(b"page"), "gateway_sha256": sha(b"app"), "versions_sha256": sha(b"versions"), "lists_sha256": sha(b"{}")}
        (tmp / "kit/studio-build.json").write_text(json.dumps(self.build))
        for n in ("az", "docker"):
            (self.bin / n).write_text(FAKE.format(python=sys.executable))
            (self.bin / n).chmod(0o755)
        self.world(calls=[], fail=[], bypass="None", tags=["r184-f5a1888"], digest="sha256:" + "d" * 64)

    def world(self, **over):
        f = self.bin / "world.json"
        doc = {**(json.loads(f.read_text()) if f.exists() else {}), **over}
        f.write_text(json.dumps(doc))
        return doc

    def run(self, *args):
        env = {"PATH": f"{self.bin}:{os.environ['PATH']}", "HOME": str(self.tmp / "home"), "STUDIO_BACK_TEST": "1"}
        done = subprocess.run(["pwsh", "-NoProfile", "-File", str(self.tmp / "kit/build_studio.ps1"), *args], cwd=self.tmp / "run", env=env, capture_output=True, text=True, timeout=180)
        self.said = " ".join((done.stdout + done.stderr).split())
        self.receipt = json.loads(sorted((self.tmp / "run").glob("studio-back-receipt-*.json"))[-1].read_text())
        return done.returncode

    def did(self, *words):
        return [c for c in self.world()["calls"] if all(w in c for w in words)]


@pytest.fixture
def kit(tmp_path):
    return Kit(tmp_path)


@pwsh
def test_without_build_it_only_looks(kit):
    assert kit.run() == 0 and kit.receipt["result"] == "LOOKED", kit.said
    assert not kit.did("build") and not kit.did("push") and not kit.did("update") and not kit.did("import")


@pwsh
def test_it_builds_tries_pushes_copies_and_closes_the_registry(kit):
    assert kit.run(*GO_ON) == 0 and kit.receipt["result"] == "PASS", kit.said
    assert kit.receipt["image"] == f"{BUILD['registry']}/{BUILD['repository']}@sha256:{'d' * 64}" and kit.receipt["commit"] == BUILD["commit"]
    order = [next(k for k in ("build", "python", "push", "true", "import", "false") if k in c) for c in kit.world()["calls"] if {"build", "python", "push", "import", "--allow-trusted-services"} & set(c)]
    assert order == ["build", "python", "push", "true", "import", "false"] and kit.world()["bypass"] == "None"
    assert all("none" in c for c in kit.did("docker", "run"))                                       # every trial without a network
    assert not [c for c in kit.world()["calls"] if {"containerapp", "role", "keyvault"} & set(c)]


@pwsh
@pytest.mark.parametrize("name", ["studio-back.tar", "r55-versions.json", "studio_reads.py"])
def test_another_file_than_the_reviewed_one_stops_it(kit, name):
    with open(kit.tmp / "kit" / name, "ab") as f:
        f.write(b" ")
    assert kit.run(*GO_ON) == 2 and f"{name} is another file" in kit.said and not kit.did("build"), kit.said


@pwsh
@pytest.mark.parametrize("over,why,pushed", [
    ({"fail": ["/kit/studio_reads.py"]}, "does not read what 5.5 wrote", False), ({"tags": []}, "is not whole", False), ({"fail": ["show-tags"]}, "could not be read", False),
    ({"bypass": "AzureServices"}, "is not private", False), ({"staged": "sha256:" + "e" * 64}, "exactly the image that was tried", True), ({"fail": ["docker build"]}, "the build failed", False)])
def test_every_other_doubt_stops_it_before_production(kit, over, why, pushed):
    kit.world(**over)
    assert kit.run(*GO_ON) == 2 and why in kit.said and kit.receipt["image"] is None, kit.said
    assert bool(kit.did("push")) is pushed and not kit.did("import") and not kit.did("--allow-trusted-services")


@pwsh
def test_a_copy_that_fails_still_closes_the_registry(kit):
    kit.world(fail=["acr import"])
    assert kit.run(*GO_ON) == 2 and "did not take the image" in kit.said and kit.world()["bypass"] == "None" and kit.receipt["image"] is None and len(kit.did("import")) == 6, kit.said


@pwsh
def test_a_registry_that_stays_open_is_said_loudly_and_is_no_pass(kit):
    kit.world(fail=["--allow-trusted-services false"])
    assert kit.run(*GO_ON) == 1 and "NOT PROVEN PRIVATE" in kit.said and kit.receipt["result"] == "REGISTRY NOT PROVEN PRIVATE" and kit.receipt["image"] is None, kit.said


@pwsh
def test_without_admins_word_nothing_is_built(kit):
    assert kit.run("-Build") == 2 and "no rollout is unfinished" in kit.said and not kit.did("build") and not kit.did("push"), kit.said


@pwsh
@pytest.mark.parametrize("closes", [True, False])
def test_ctrl_c_during_the_copy_closes_the_registry_or_says_loudly_that_it_is_open(kit, closes):
    """Review of the way back, round 2, number 1."""
    kit.world(hang="acr import", fail=[] if closes else ["--allow-trusted-services false"])
    env = {"PATH": f"{kit.bin}:{os.environ['PATH']}", "HOME": str(kit.tmp / "home"), "STUDIO_BACK_TEST": "1"}
    with open(kit.tmp / "said.txt", "w") as out:
        p = subprocess.Popen(["pwsh", "-NoProfile", "-File", str(kit.tmp / "kit/build_studio.ps1"), *GO_ON], cwd=kit.tmp / "run", env=env, stdout=out, stderr=out, start_new_session=True)
        for _ in range(600):
            if (kit.bin / "hangs").exists():
                break
            time.sleep(0.1)
        os.killpg(p.pid, signal.SIGINT)                                                   # as the keyboard does: to everything in this window
        code = p.wait(60)
    said = " ".join((kit.tmp / "said.txt").read_text().split())
    receipt = json.loads(next((kit.tmp / "run").glob("studio-back-receipt-*.json")).read_text())
    assert receipt["image"] is None and receipt["result"] != "PASS" and kit.did("--allow-trusted-services", "false")
    if closes:
        assert code != 0 and kit.world()["bypass"] == "None" and "NOT PROVEN PRIVATE" not in said, said
    else:
        assert code == 1 and receipt["result"] == "REGISTRY NOT PROVEN PRIVATE" and "REGISTRY IS NOT PROVEN PRIVATE" in said and "What closes it" in said, said


def test_the_reviewed_fingerprints_are_those_of_the_branch():
    """Whenever the way back changes, studio-build.json has to follow."""
    def there(path):
        got = subprocess.run(["git", "show", f"{BUILD['commit']}:{path}"], cwd=ROOT, capture_output=True)
        if got.returncode:
            pytest.skip("this checkout does not have that commit")
        return sha(got.stdout)
    assert there("gateway/studio_durable_gateway/app.py") == BUILD["gateway_sha256"] and there("gateway/studio_durable_gateway/versions.py") == BUILD["versions_sha256"]
    assert there("gateway/tests/fixtures/r55-versions.json") == BUILD["lists_sha256"]
    assert sha((BACK / "studio_reads.py").read_bytes()) == BUILD["reads_sha256"]


# ------------------------------------------------------------------ the sealing
def test_plan_1_names_the_way_back_in_its_second_half():
    plan = json.loads(MP4.read_text())
    v = values(plan)
    for name in ("STUDIO_BACK_IMAGE", "STUDIO_BACK_PAGE"):
        with pytest.raises(sp.NotWhole, match=f"{name} has no value"):
            sp.seal(plan, {**v, name: ""}, root=ROOT / "deploy/r55")
    first, second = ([s["id"] for s in g["steps"]] for g in plan["stages"])
    assert set(plan["way_back"]["needed_by"]) == {s["id"] for s in plan["stages"][1]["steps"] if "STUDIO_FILM_ONE_FILE" in s.get("env", {})} and not set(first) & set(plan["way_back"]["needed_by"])


PASS = {"step": "studio-back-build", "result": "PASS", **{k: BUILD[k] for k in ("commit", "context_sha256", "page_sha256", "gateway_sha256", "versions_sha256", "lists_sha256")},
        "image": f"{BUILD['registry']}/{BUILD['repository']}@sha256:{'d' * 64}"}


def built_now(tmp, image=PASS["image"]):
    """``back/studio.json`` as it is once the real build has given its digest (back/README.md)."""
    plan = json.loads(GO.read_text())
    plan.pop("held_for", None)
    plan["forms"]["STUDIO_BACK_IMAGE"] = image.replace(".", "\\.")
    for d in ("plans", "back", "checks"):
        shutil.copytree(ROOT / "deploy/r55" / d, tmp / "r55" / d, dirs_exist_ok=True)
    (tmp / "r55/back/studio.json").write_text(json.dumps(plan))
    return tmp / "r55/back/studio.json"


def test_the_way_back_cannot_be_sealed_before_its_image_is_built(tmp_path, monkeypatch, capsys):
    plan = json.loads(GO.read_text())                                     # as it is until the build, also once the real digest stands there
    plan["held_for"] = plan.get("held_for") or "the real build of Studio's way back"
    plan["forms"]["STUDIO_BACK_IMAGE"] = plan["forms"]["STUDIO_BACK_IMAGE"].split("@")[0] + "@sha256:not-built-yet"
    (tmp_path / "studio.json").write_text(json.dumps(plan))
    v = {**values(plan), "STUDIO_BACK_IMAGE": PASS["image"], "PAGE_SHA256": BUILD["page_sha256"]}
    with pytest.raises(sp.NotWhole, match="STUDIO_BACK_IMAGE does not have its form"):       # also past the line that holds it
        sp.seal(plan, v, root=ROOT / "deploy/r55")
    for n in ("v", "s"):
        (tmp_path / f"{n}.json").write_text("{}")
    assert sp.main([str(tmp_path / "studio.json"), str(tmp_path / "v.json"), str(tmp_path / "o.json"), "--start", str(tmp_path / "s.json"), "--receipts", "x"]) == 2 and "the real build of Studio's way back" in capsys.readouterr().out


PLAIN = "acrv437adb5497afca.azurecr.io/v43/bc54864a6f2a/studio@sha256:" + "4" * 64                        # the live 5.4.4 is another digest in the same place


@pytest.mark.parametrize("over,ok", [({}, True), ({"STUDIO_BACK_IMAGE": PLAIN}, False), ({"STUDIO_BACK_IMAGE": PASS["image"] + "0"}, False), ({"STUDIO_BACK_IMAGE": "x" + PASS["image"]}, False),
                                     ({"PAGE_SHA256": "c085b9ce39186fb1912fd9f6b1724e38868dc3f4473dd0fe2a620e266af38ec0"}, False), ({"PAGE_SHA256": BUILD["page_sha256"][:-1]}, False), ({"PAGE_SHA256": BUILD["page_sha256"].upper()}, False)])
def test_once_it_is_built_only_the_reviewed_pair_is_sealed(over, ok, tmp_path):
    """Review of the way back, number 1: with the plain 5.4.4 everything passed, and then the list of versions was refused."""
    path = built_now(tmp_path)
    plan = json.loads(path.read_text())
    v = {**values(plan), "STUDIO_BACK_IMAGE": PASS["image"], "PAGE_SHA256": BUILD["page_sha256"], **over}
    if ok:
        assert PASS["image"] in sp.seal(plan, v, root=tmp_path / "r55")
    else:
        with pytest.raises(sp.NotWhole, match="does not have its form"):
            sp.seal(plan, v, root=tmp_path / "r55")


def test_the_plan_and_the_build_name_the_same_page():
    plan = json.loads(GO.read_text())
    assert plan["forms"]["PAGE_SHA256"] == BUILD["page_sha256"] and plan["forms"]["STUDIO_BACK_IMAGE"].replace("\\.", ".").startswith(f"{BUILD['registry']}/{BUILD['repository']}@sha256:")


def seal_it(tmp, monkeypatch, path, receipt=PASS, leave=(), **over):
    plan = json.loads(path.read_text())
    v = {**values(plan), "STUDIO_BACK_IMAGE": PASS["image"], plan["way_back"]["page"].strip("@"): BUILD["page_sha256"], **over}
    start, built = v.pop("START"), v.pop("BUILT_ON")
    monkeypatch.setattr(sp, "chain", lambda paths: built)
    for n, d in (("v", {k: x for k, x in v.items() if x is not None}), ("s", start), ("r", receipt)):
        (tmp / f"{n}.json").write_text(json.dumps(d))
    return sp.main([str(path), str(tmp / "v.json"), str(tmp / "out.json"), "--start", str(tmp / "s.json"), "--receipts", "x", *(["--way-back", str(tmp / "r.json")] if receipt else []), *(["--leave-out", *leave] if leave else [])])


@lines
@pytest.mark.parametrize("path", [MP4, GO], ids=lambda p: p.stem)
def test_with_the_receipt_it_is_sealed_and_the_hash_covers_the_way_back(path, tmp_path, monkeypatch, capsys):
    path = built_now(tmp_path) if path == GO else path
    assert seal_it(tmp_path, monkeypatch, path) == 0, capsys.readouterr().out
    got = json.loads((tmp_path / "out.json").read_text())["way_back"]
    assert got["image"] == PASS["image"] and got["page"] == BUILD["page_sha256"]


@lines
@pytest.mark.parametrize("receipt,over,why", [
    (None, {}, "prepared way back is missing"), ({**PASS, "result": "LOOKED"}, {}, "has no PASS"), ({**PASS, "result": "STOPPED", "image": None}, {}, "has no PASS"), ({**PASS, "commit": "0" * 40}, {}, "another program"),
    ({**PASS, "page_sha256": "0" * 64}, {}, "another program"), (PASS, {"STUDIO_BACK_IMAGE": PASS["image"].replace("d", "e")}, "not the one of its receipt"), (PASS, {"STUDIO_BACK_PAGE": "0" * 64}, "not the one of its receipt"),
    ({**PASS, "image": "other.example/x@sha256:" + "d" * 64}, {"STUDIO_BACK_IMAGE": "other.example/x@sha256:" + "d" * 64}, "not the one of its receipt"), (PASS, {"STUDIO_IMAGE": PASS["image"]}, "are the same")])
def test_without_exactly_that_receipt_the_second_half_is_not_sealed(receipt, over, why, tmp_path, monkeypatch, capsys):
    assert seal_it(tmp_path, monkeypatch, MP4, receipt, **over) == 2
    assert why in capsys.readouterr().out and not (tmp_path / "out.json").exists()


@lines
def test_the_first_half_alone_needs_none(tmp_path, monkeypatch, capsys):
    later = {k: None for k in ("STUDIO_BACK_IMAGE", "STUDIO_BACK_PAGE", "HD_SPEECH_MICRO", "VOICE_TONES", "PRICES_READ")}
    steps = [s["id"] for s in json.loads(MP4.read_text())["stages"][1]["steps"]]
    code, out = seal_it(tmp_path, monkeypatch, MP4, None, steps, **later), capsys.readouterr().out
    assert code == 0, out
    assert "way_back" not in json.loads((tmp_path / "out.json").read_text())
