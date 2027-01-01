"""5.5 (R242, 5.5-V9 HIGH 1, 5.5-V16 HIGH 1): what a service spoke, translated or wrote is paid for once, also when its run is
started again. For a voice-over and for every language task: a translation, a shorter line, a name and sentence, a logo's wishes.

ADMIN, Dec 31, 2026: "Keep finished sentences". Each finished sentence is saved privately under its version, before the next one
is asked for; a later run of the same version takes it from there. Only the one sentence whose answer was lost may be asked for
once more, inside the approved maximum, and the run's meter counts it.

Two private files for each paid call, both create-only, below ``film-versions/<project>/<version>/spoken/``:
    <name>.asked-1, -2   written right BEFORE the call. Without its confirmed write nothing is asked for and nothing is paid
    <name>.pcm | .json   the answer, written right after it
The name is a digest of the version and of exactly what was asked for: language, voice, tone and words, or the texts and both
languages, or the model's whole task, and, where a script says the same twice, of which time it is. Another word, voice or tone is another name.

What a run finds:
    an answer               it is used; nothing is paid
    nothing                 asked-1, then the call
    asked-1, no answer      the answer was lost: asked-2, then the call, for one call of the run and no more
    asked-2, no answer      nobody asks a third time: the version ends

Used only when the version's approval holds the room for it (``film_versions.keeps``), so what was approved before stays as it
was. Nothing here is deleted, logged or shown."""
import json
from hashlib import sha256

import film_versions as fv
import finishing_media as fm
import finishing_services as fs

MAX_ASKED = 2
PART = 2 * 1024 * 1024                                         # read at once


class Kept:
    """The run's services with a memory. ``hold`` raises when this run may not go on (Stop, time, another run has the version).
    ``again``, ``uncertain``: the job's own errors that end a run without a conclusion."""

    def __init__(self, services, outputs, version, *, hold, again, uncertain):
        self.services, self.outputs, self.version = services, outputs, version
        self.hold, self.again, self.uncertain = hold, again, uncertain
        self.at = fv.prefix(version["project"], version["id"]) + "spoken/"
        self.times, self.repeated, self.left = {}, 0, fv.sentence_room(version["base"], version["settings"])

    # ------------------------------------------------------------------ private files
    def _read(self, key):
        """The saved bytes, whole and proven by their own digest, or None."""
        from azure.core.exceptions import AzureError, ResourceNotFoundError
        blob = self.outputs.get_blob_client(key)
        try:
            props = blob.get_blob_properties()
            data = b"".join(blob.download_blob(offset=at, length=min(PART, props["size"] - at), etag=props["etag"], match_condition=_unchanged(), max_concurrency=1).readall()
                            for at in range(0, props["size"], PART))
        except ResourceNotFoundError:
            return None
        except AzureError:                                  # not known: nothing may be paid because of it
            raise self.again("storage_unavailable") from None
        if sha256(data).hexdigest() != (props["metadata"] or {}).get("sha256"):
            raise fm.MediaRefused("version_unexpected", step="kept")
        return data

    def _write(self, key, data, kind):
        """True: written now. False: it is there already. Anything else ends this run, and nothing is concluded."""
        from azure.core.exceptions import AzureError, ResourceExistsError
        from azure.storage.blob import ContentSettings
        try:
            self.outputs.get_blob_client(key).upload_blob(data, overwrite=False, length=len(data), max_concurrency=1, content_settings=ContentSettings(content_type=kind),
                                                          metadata={"sha256": sha256(data).hexdigest()})
            return True
        except ResourceExistsError:
            return False
        except AzureError:
            raise self.uncertain("storage_unavailable") from None

    # ------------------------------------------------------------------ one paid call
    def _once(self, what, kind, end, call):
        said = fv.canonical([self.version["id"], *what])
        self.times[said] = n = self.times.get(said, 0) + 1          # the same sentence twice in one script is two sentences
        name = self.at + sha256(f"{said}|{n}".encode()).hexdigest()
        if (data := self._read(name + end)) is not None:
            self.left -= len(data)
            return data
        self.hold()
        for turn in range(1, MAX_ASKED + 1):
            if self._write(f"{name}.asked-{turn}", b"", "text/plain"):
                break
        else:
            raise fm.MediaRefused("stopped_too_often")
        if turn > 1:
            self.repeated += 1
            if self.repeated > 1:                                   # calls follow one another, so only one answer can be lost
                raise fm.MediaRefused("stopped_too_often")
        data = call()
        self.left -= len(data)
        if self.left < 0:                                           # twice as long as the film: it can never fit
            raise fm.MediaRefused("version_unexpected", step="size")
        if not self._write(name + end, data, kind):                 # the lost one arrived after all: what is stored counts
            return self._read(name + end)
        return data

    def speak(self, words, language, name, tone=None):
        more = () if tone is None else (tone,)
        return self._once(["speak", language, name, tone, words], "application/octet-stream", ".pcm", lambda: self.services.speak(words, language, name, *more))

    def translate(self, texts, source, target):
        """In the same parts as the service is asked: each part is one paid call, and is kept by itself."""
        out = []
        for part in _parts(list(texts)):
            data = self._once(["translate", source, target, part], "application/json", ".json",
                              lambda part=part: json.dumps(self.services.translate(part, source, target), ensure_ascii=False).encode())
            got = json.loads(data)
            if type(got) is not list or len(got) != len(part) or not all(type(t) is str and t for t in got):
                raise fm.MediaRefused("version_unexpected", step="kept")
            out += got
        return out

    def ask(self, rules, given, schema, *, most):
        """One answer of the language model, kept as it was read from the service."""
        data = self._once(["ask", rules, given, schema, most], "application/json", ".json",
                          lambda: json.dumps(self.services.ask(rules, given, schema, most=most), ensure_ascii=False).encode())
        return json.loads(data)


def _unchanged():
    from azure.core import MatchConditions
    return MatchConditions.IfNotModified


def _parts(texts):
    out, size = [[]], 0
    for text in texts:
        more = fs.voice.units16(text)
        if out[-1] and (len(out[-1]) == fs.TEXTS_AT_ONCE or size + more > fs.CHARS_AT_ONCE):
            out.append([])
            size = 0
        out[-1].append(text)
        size += more
    return out if out[-1] else []
