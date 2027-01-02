# The lasting Fal record (R246): switching it on, and going back

Nothing here runs by itself, and **none of these plans can be sealed yet** (`held_for`). Each needs WorkSpace's PASS for R246 and ADMIN's approval of its own SHA-256. For the engine, the sealing and the receipts see `../README.md`.

| File | What |
|---|---|
| `6-fal-record.json` | The record is kept beside the old list and **decides nothing yet** (writer `record`, reader `both`) |
| `7-fal-record-decides.json` | The record decides; then the old list of every ID is no longer read (writer `enforce`, reader `only`) |
| `9-late-bills.json` | ADMIN accepts that Fal cannot be asked about bills that come later than 89 days. His separate decision; see below |
| `../back/r246-record.json`, `../back/r246.json` | The two ways back; see "Which way back" |
| `../checks/coverage.py` | The check. It only reads |

## Order
0, 1, 2, 3, the Fal keys, **6, 7**. Plan 4 has its own conditions. Plan 8, the finished parts, needs plans 1 and 2; it stands in no fixed order to 6 and 7. Plan 5 belongs to release 5.9.

The keys come first, because no Fal key should be replaced while the whole history is read for the first time. Sealing proves the steps of plan 2; that the keys are done is for the person who seals the plan to look up. Between 6 and 7: at least one day of normal use and one finished video. Plan 7 has to be done before about March 20, 2027, when the baseline is 89 days old.

## While only plan 6 is in effect
The old rule decides, so **an open doubt in the record stops nothing by itself. ADMIN has to.** Before each Resume, run the check `coverage` once.
- It passes: go on.
- `problem` is `missing` or `not_read_again`: the history is not read twice yet. Wait. If plan 6 stopped for that reason, go on with `-Continue`.
- `open` is not 0, or `problem` is anything else, also after a few more minutes: **both Stops of the ledger stay set,** and the case goes to WorkSpace. Switching the recording off does not clear a known doubt (WorkSpace's rule of January 1, 2027).

## Which way back
Never automatic, always a decision and an approved plan of its own. No program goes back, and no row is deleted.

| State | File |
|---|---|
| Plan 6 stopped after its first step; the reader is unchanged | None is needed. Nothing is recorded yet. Go on with `-Continue` |
| Plan 6 stopped in its second step, or plan 6 is done | `r246-record.json` |
| Plan 7 stopped after `decides-writer` | `r246-record.json`. The reader still reads the old list, so the first step of the other file would change nothing |
| Plan 7 stopped in its second step, `decides-reader`, or plan 7 is done | `r246.json`. After a stop, try `-Continue` first |

Both first ask the check `coverage`, and every fact must be true. If one is not, nothing is changed: the ledger stays stopped and is repaired forward. There is no way back at all with more than 200 requests in the record, or once the baseline is older than Fal's 90 days (from about March 22, 2027).

## Late bills (plan 9)
Once the baseline is 89 days old, about March 20, 2027, the ledger says `residual_undecided` and stops new work until ADMIN has decided. Plan 9 is one step of the writer.
1. Run the check `coverage` with the word `deciding`. Its line holds `residual`: 64 characters that stand for exactly this account, this baseline, this limit, and each piece of history that Fal can no longer be asked about.
2. ADMIN decides. The value goes into `values.json` as `RESIDUAL`, never a word such as `accepted`.
3. Before the change the plan asks the ledger again and stops if the value is another one. After it, nothing may be waiting any more.

If the value changes later, the earlier decision does not cover the new one. Then plan 9 is needed once more, with a new name for its revision.

The word `deciding` asks less than the full check, because after plan 7 the old list is no longer compared. That both Stops are set and nothing is under way is proven by the check `ledger`, which the engine reads before every change.

## What the watches ask of the balance reader
- From plan 7 on, no watch may ask for the line `reconciliation`: the reader no longer writes it.
- No watch asks for as many requests as bills. Fal lists a failed request and never bills it. That both lists were read whole is said by `read_status`; that every bill belongs to one of our shots, by `unmatchedNano` in the check `ledger`; that every request does, by the ledger at each Resume.
