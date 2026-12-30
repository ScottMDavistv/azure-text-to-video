# Build Video demo (R91)

The whole Build Video path on one computer, with nothing real behind it: no Azure, no Fal, no sign-in, no spend.

```
python tools/demo/build_video_demo.py --check     # one 3-shot build, no browser; prints a summary
python tools/demo/build_video_demo.py             # Studio in your browser at the address it prints
```

It needs the backend's Python packages (`backend/requirements*.txt`), `/usr/bin/ffmpeg`, and for the browser `npm ci` in `frontend`.

**What is real:** the API, the ledger writer and client, the render, settlement and adopter jobs, the clip checks, the joining and the Studio page.
**What is synthetic:** Fal, the tables and Blob storage (all in memory or a temporary folder), the balance and price readings, the clips, and the sign-in. The production gateway does not run, but its real rules check every request and answer.

While a build is being made, time runs fast: one real second is about one minute. Otherwise it runs normally, so a quote lasts its usual ten minutes.

To try a used-up balance and a deposit, start it with `--balance 5`, build three shots, then send `POST /projects/demo-deposit` ($25 of synthetic money). It counts by itself after two readings. `frontend/e2e/r53-funding.browser.py` does exactly that.

When a video is ready, **Redo some shots** makes only the shots you choose again and reuses the rest.

Since 5.4 the demo also has voice-overs, captions, logos and descriptions, with stand-ins for Azure Speech, Translator and the language model: the voice is a tone, and a translation is the English text with the language in front. `frontend/e2e/r54-studio-pages.browser.py` goes through all of it.

**It cannot touch production.** It refuses to start when any Azure identity, storage, ledger or Fal setting is present. It blocks every connection that is not to this computer, and listens on this computer only. Its sign-in tokens use a new random key each time, which the real ledger does not trust. No deployed image contains this folder or `backend/tests`.

Everything is deleted when it stops.
