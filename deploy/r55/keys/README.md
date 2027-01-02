# Release 5.5: the Fal keys in the rollout

Nothing here runs by itself. Every run needs ADMIN's approval of exactly the file and its SHA-256.

| File | What |
|---|---|
| `steps.json` | The keys' part of the rollout, in the form of the plans: `parts`, `probes`, `stages`. Changes only settings of programs that are installed already. Its plan is named `keys`. It can be sealed only with the receipts that show the named steps of plans 1 and 2 as done (`after`) |
| `check.py` | The check of these steps. It only reads and never sees a key |
| `old_entries.ps1` | R258: takes the four old entries out of use, in three steps. It needs PowerShell 7.5 or newer. A dry run unless `-Apply`. Not part of the rollout. It asks the ledger itself, with short runs of `check.py` in our jobs, before each change. It needs the keys' part switched on and set up |

## Before the first stage: new things, each with its own approval
1. `sign_in_claims.ps1`, and the live proof of the sign-in (`v5.5-R208-live-proof.md`), and ADMIN's decision about the second factor. **Without these, the whole part stays out.**
2. The key service's identity, its app registration with the role `Keys.Call` for the API's and the balance reader's identity, and the ledger role `Ledger.Keys` for the key service.
3. `studio-fal-vault-key-service.bicep` (two rights on four entries), `studio-fal-vault-key-service-app.bicep`, `studio-fal-vault-key-saved-alert.bicep`.
4. The programs of 5.5 are installed (plans 1 and 2).

## Values
| Name | What |
|---|---|
| `KEYS_APP_IS`, `KEYS_APP_URL`, `KEYS_APP_AUDIENCE` | Image with digest, `https://` and host only, `api://` and the app ID |
| `WRITER_ROLES` | The writer's present `LEDGER_ROLE_OIDS`, with `Ledger.Keys` added for the key service's identity. Nothing else in it may change |
| `THREE_JOBS` | One line of JSON with the full Azure names of the three approved jobs: `{"render": …, "reader": …, "clip": …}`, each `/subscriptions/…/resourceGroups/…/providers/Microsoft.App/jobs/<name>`. Only a run of these jobs gets a key, and only its work counts as evidence |
| `ADMIN_ACCOUNT` | ADMIN's object ID in Entra |
| `KEYS_START` | One line of JSON: for `render`, `billing`, `requests`, `clip` each `version` and `expiresAt` (Fal's date, with offset). No secret |
| `API_REVISION_IS` | The API's revision that is visited now |
| `CLIPS_ANSWER` | What the API answers a stranger on the saved clips: `404 segments_off` while they are off, `401 identity_required` after plan 3 |

## Between the two stages
ADMIN opens the Fal keys page once: "Show the keys in use", compares the four end dates with Fal, then "Sign in and confirm". Without that, the checks before the second stage's first change fail, and no job is changed.

## After the second stage: no key can be replaced yet
The ledger refuses every replacement (`keys_not_adopted`) until each of the four jobs has loaded its key and named it to the ledger, and Fal's own list has confirmed account, rights and end date of all four. The balance reader asks for that by itself, one key a run. The page shows "Written down. Not confirmed yet" until then. Nothing has to be pressed.

**Then one last step, by ADMIN:** the page shows "Last step of the set-up". He gives the SHA-256 of the receipt of this second stage, with the result PASS, and signs in again. That receipt shows that no older run of a job was left when it was changed; such runs never wrote themselves down in the ledger. Until then the ledger refuses every replacement (`keys_not_handed_over`). The receipt's number, the three jobs and what each had loaded are kept for good.

**A run that dies without a word keeps its key on.** Nothing ends it by its age. It matters only after a replacement: the old key is then not switched off, and the page names the run. ADMIN asks Azure about exactly that run with the line that the page shows, and pastes the answer.

The checks of the second stage want to see real use: each job itself loaded the recorded version, and the key service answers the balance reader. The balance reader must also have read everything once with both of its keys (`billingWorked`, `requestsWorked`). That holds with and without the lasting Fal record (R246), so its own line "reconciliation" is not asked for. What they cannot show without a paid video is that the render key and the clip key worked; the ledger shows that later (`key_worked`).

## Way back
First the jobs: take `LEDGER_KEY_VERSIONS` out, rendering job first. **If a key was replaced on the page,** the job's own version setting must first get the new version, because the old one is switched off. Then Studio, then the API. **Without the switch in the rendering job the writer refuses every send** (`key_job_unknown`), because such a send would name no key use. So rendering goes on only when the job has its switch back, or the writer's is off too. The writer's switch stays on: a key change that is not finished holds Resume, also when the switch is off, and only the writer with the switch can finish it.
