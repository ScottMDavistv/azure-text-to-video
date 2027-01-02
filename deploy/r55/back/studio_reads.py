"""Run inside the new image, without a network: does this Studio read the lists that the real 5.5 wrote, and ask for nothing new?"""
import json
import sys

sys.path.insert(0, "/app")
from studio_durable_gateway import versions  # noqa: E402

LATER = {"hd_voices", "one_file", "prices", "tones", "segments", "work", "amounts", "keys"}
read = 0
with open(sys.argv[1], encoding="utf-8") as f:
    answers = json.load(f)
for name, (kind, tail, answer) in answers.items():
    if kind == "lv-version-file":                                  # an address, not a list
        if not versions.FILE.pattern.fullmatch("/projects/00000000-0000-4000-8000-000000000001/" + tail):
            sys.exit(f"no way to {name}")
    elif kind != "lv-version-preview":
        if versions.read(kind, answer) != {k: v for k, v in answer.items() if k not in LATER}:
            sys.exit(f"{name} is read as something else")
        read += 1
plain = answers["asked, one file off"][1]
if not versions.payload_ok("lv-version-preview", plain):
    sys.exit("a plain voice-over is refused")
for more in ({"together": True}, {"tone": "calm"}, {"languages": [{"language": "en", "voice": "en-US-Ava:DragonHDLatestNeural"}]}):
    if versions.payload_ok("lv-version-preview", {**plain, "voice": {**plain["voice"], **more}}):
        sys.exit("it would ask for something new")
if read < 10:
    sys.exit("too few lists")
print(f"reads {read} lists of 5.5 and asks for nothing new")
