# Release 5.2.x deployment templates

The scripts that put v5.2.4 into Production and then check the render key, with every account value and release pin replaced by an `@@NAME@@` placeholder. They cannot run as they are: the `.template` ending is deliberate, and a filled copy must be made first.

| File | What it does |
|---|---|
| `worker_image.ps1.template` | Builds one worker image from a pinned build context, checks it without a network, pushes it to staging and imports it into Production by digest. Changes no app or job |
| `worker_image_smoke.py` | The offline check that runs inside that image. It holds no account values, so it is the original file |
| `jobs_image_rollout.ps1.template` | Moves the collector and settlement jobs to that image. Changes the image only |
| `key_reverify.ps1.template` | Records the two attestations for a Studio activation check on the new images. Needed before Resume. No render, no send |
| `values.example.json` | Every value the templates need, left empty |
| `render_template.py` | Fills a template. Offline; runs nothing |

## Use
1. Copy `values.example.json` to a private folder outside this repository and fill it in.
2. Fill the image template: `python render_template.py worker_image.ps1.template <private>/values.json <private>/worker_image.ps1`
3. Have the filled script reviewed, and approve it by its SHA-256. Run it from the private folder that holds the build context and smoke file.
4. Put the image receipt name, its SHA-256 and the new digest in the values file. Fill `jobs_image_rollout.ps1.template` the same way, review it, then run it with `-CheckOnly` first.
5. Put the rollout receipt and its SHA-256 in the values file and fill `key_reverify.ps1.template`. The live images changed, so an older key check stops.

The values file serves all three templates. `render_template.py` checks only the values that the chosen template uses, so step 2 works before step 4's values exist.

## Before reuse for another release
- **These are not general tools.** Each step label (`p15a`, `p15b`), file name and check belongs to v5.2.4. Read the whole script and change what differs.
- `worker_image_smoke.py` checks behaviour that v5.2.4 added. A new product change needs its own check there.
- The rollout covers two jobs. A new writer, API, Studio or lane image needs a different script (see `docs/release-5.2.x-scripts.csv`). A new lane image ends the current activation.
- The rollout compares the live system with private baseline files. Without them it stops, as intended.
- Never commit a filled script, a values file, a receipt, a log or a baseline.

## Proof that the templates are complete
Filled with the private v5.2.4 values, the templates give the reviewed scripts byte for byte:

| Script | SHA-256 |
|---|---|
| Worker image, rev 2 | `c3065d3d519f242a3f1018d02297559a8928f47ee0a9cfec864557cc0421c5d3` |
| Jobs rollout, rev 3 | `bfd81e8b266f8a4f91d0dcf99b26e01b43c38826077f36b36f9902de7b14e201` |
| Key check, rev 5 | `cf81c843798601fd3c05c2dd333dfcfc13d1c2159063cf22c8659b205bb29af3` |
| Smoke check | `2dd13ddebc7c0727ed6c9fd5196c42f3981d8a933edb1d6116b7ffdb65988f69` |

`render_template.py --expect-sha256 <hash>` repeats that check.
