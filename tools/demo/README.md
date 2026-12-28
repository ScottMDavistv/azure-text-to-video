# Build Video demo (R91)

The whole Build Video path on one computer, with nothing real behind it: no Azure, no Fal, no sign-in, no spend.

```
python tools/demo/build_video_demo.py --check     # one 3-shot build, no browser; prints a summary
python tools/demo/build_video_demo.py             # Studio in your browser at the address it prints
```

It needs the backend's Python packages (`backend/requirements*.txt`), `/usr/bin/ffmpeg`, and for the browser `npm ci` in `frontend`.

**What is real:** the API, the ledger writer and client, the render, settlement and adopter jobs, the clip checks, the joining and the Studio page.
**What is synthetic:** Fal, the tables and Blob storage (all in memory or a temporary folder), the balance and price readings, the clips, and the sign-in. The production gateway does not run, but its real rules check every request and answer.

Time runs fast: one real second is about one minute.

**It cannot touch production.** It refuses to start when any Azure identity, storage, ledger or Fal setting is present. It blocks every connection that is not to this computer, and listens on this computer only. Its sign-in tokens use a new random key each time, which the real ledger does not trust. No deployed image contains this folder or `backend/tests`.

Everything is deleted when it stops.
