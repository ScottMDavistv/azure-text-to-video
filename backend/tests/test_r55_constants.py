"""Release 5.5 (R254): values that stand in Python, the gateway and the browser are the same everywhere. It only compares."""
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "gateway"))

import content_safety as cs
import film_logo as fl
import film_version_routes as routes
import film_versions as fv
import film_voice as voice
import finishing_sound as sound
import finishing_together as one
from studio_durable_gateway import app as gw
from studio_durable_gateway import versions as gwv


@pytest.fixture(scope="module")
def browser():
    if shutil.which("node") is None:
        pytest.skip("needs Node")
    code = """
import * as f from './src/filmVersions.mjs'; import * as w from './src/filmWork.mjs'; import * as s from './src/contentSafety.mjs'; import { STAGE } from './src/logoLook.mjs'
const text = (await import('node:fs')).readFileSync('./src/filmVersions.mjs', 'utf8')
const voices = Object.fromEntries(Object.keys(f.LANGUAGES).map(c => [c, [f.voiceOf(c, 'female'), f.voiceOf(c, 'male')]]))
console.log(JSON.stringify({ languages: f.LANGUAGES, voices, pace: JSON.parse(/const PACE = (\\{[^}]+\\})/.exec(text)[1].replace(/(\\w+):/g, '"$1":')), positions: Object.keys(f.POSITIONS), tones: Object.keys(f.TONES),
  appearances: w.MAX_APPEARANCES, logo: f.MAX_LOGO_BYTES, script: f.MAX_SCRIPT_CHARS, safety: s.SAFETY_CODES, stage: STAGE, words: Object.keys(f.LANGUAGES).length,
  reasons: process.argv.slice(1).filter(c => f.reasonText(c) === f.reasonText('no-such-code')) }))
"""
    done = subprocess.run(["node", "--input-type=module", "-e", code, *sorted(gwv._ENDED)], cwd=ROOT / "frontend", capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr[-500:]
    return json.loads(done.stdout)


def test_languages_voices_and_pace(browser):
    assert set(browser["languages"]) == set(voice.LANGUAGES) == set(gwv.LANGUAGES) == set(one.SHOWN)
    assert {c: tuple(v) for c, v in browser["voices"].items()} == {c: names for c, (_, names) in voice.LANGUAGES.items()}
    assert browser["pace"] == voice.PACE
    assert all(gwv._VOICE.fullmatch(n) for names in [*(v[1] for v in voice.LANGUAGES.values()), *voice.HD.values()] for n in names)


def test_logo_limits(browser):
    assert set(browser["positions"]) == set(fl.POSITIONS) == set(gwv._POSITIONS)
    assert browser["appearances"] == fl.MAX_APPEARANCES == gwv.MAX_APPEARANCES
    assert browser["logo"] == fl.MAX_UPLOAD == gwv.BODY_LIMITS[gwv.LOGO]
    assert browser["stage"] == {"width": fl.WIDTH, "height": fl.HEIGHT}


def test_kinds_tones_texts_and_sizes(browser):
    assert set(gwv.KINDS) | {"check"} == fv.KINDS == set(routes._PARTS) | {"one", "check"}                # a check never leaves the server
    assert set(browser["tones"]) == set(voice.TONES) == set(gwv.TONES)
    assert browser["script"] == voice.MAX_SCRIPT and (sound.HEAD, sound.TAIL) == (voice.HEAD, voice.TAIL)


def test_the_content_checks_words(browser):
    assert set(browser["safety"]) <= gw.LV_REASON_CODES and set(browser["safety"]) - {"picture_too_large_to_check"} <= gwv._ENDED          # a picture never ends a version
    for category, name in cs.SHOWN.items():
        row = {"field": "shot", "number": 1, "language": None, "category": name, "level": cs.REFUSED_FROM[category]}
        assert gw._where([row])
    assert cs.LESS_SURE <= set(voice.LANGUAGES) and set(cs.HEARD) <= set(voice.LANGUAGES)


def test_every_reason_that_can_end_a_version_has_its_own_words(browser):
    assert browser["reasons"] == []


def test_the_release_is_named_once():
    assert re.fullmatch(r"export const RELEASE = '\d+\.\d+\.\d+'\n", (ROOT / "frontend/src/release.ts").read_text().splitlines(keepends=True)[-1])
