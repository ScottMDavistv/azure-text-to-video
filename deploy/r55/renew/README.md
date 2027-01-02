# New price cards (R248)

A price card is ADMIN's own reading of Fal's published price for one kind of shot. Once plan 8 has switched the cards on, **no new video can be approved without a valid card.** A card is good for at most 30 days, counted from the moment when the price was read, not from the install.

**Renew before the day on which the card ends.** That day is the field `ends` in the check's line, in the receipt of plan 8 and of each renewal, in UTC. Nothing reminds ADMIN by itself: **after plan 8 and after each renewal, put a reminder into the calendar for one week before that day.** A good rhythm is every three weeks. If the day is missed, nothing wrong is paid: new videos are refused until the next renewal. A video that is being made at that time is not finished; what it held is freed after the limit of six hours.

## Steps
1. ADMIN opens Fal's page of each model and reads the price for the resolution that the tool uses. No key and no paid call is needed.
2. The two values go into `values.json`, beside the others that the plan names:

   | Name | Form | Example |
   |---|---|---|
   | `PRICE_CARDS` | One text: a list of cards as JSON, with quotation marks escaped. Each card has exactly the eight fields below | see below |
   | `CARDS_DAY` | Year, month, day and a counter from 1 to 9 for that day. It names the plan and the writer's new revision, so it must never be used twice | `20270125-1` |

3. ADMIN presses both Stops and waits until no video is being made. Read the start, seal `price-cards.json` and run it, as every plan (`../README.md`). It is one step of the ledger's writer.
4. **`-Settle` before Resume** (`../README.md`, "Before the next plan is sealed"). It changes nothing and can take 20 minutes or more.
5. ADMIN's own Resume.

## One card
```json
{"endpoint": "alibaba/happy-wan/text-to-video", "resolution": "720p", "aspectRatio": "16:9", "unit": "second", "usdPerUnit": "0.10",
 "source": "fal.ai, page of the model, read by ADMIN", "checkedAt": "2027-01-25T17:00:00+00:00", "expiresAt": "2027-02-24T17:00:00+00:00"}
```
- Every kind of HappyWan shot that the ledger knows needs a card: each model, resolution and aspect ratio. Models without one can no longer be approved; the check names them under `without`.
- `usdPerUnit` is the **published price without any discount.** With a launch offer of half the price the card still says the full one.
- `expiresAt` is at most 30 days after `checkedAt`. Both are in UTC and say so with `+00:00`; another time zone is refused.
- All texts are at most 200 characters in one line, without line breaks or unusual spaces. Text copied from a web page may contain a space that looks normal and is not; type it again if the check refuses it.

## What the check asks before anything is changed (`../checks/prices.py`)
| In its line | A no means |
|---|---|
| `readable` | The ledger's writer would not start with these cards |
| `current` | A price was read in the future, or a card ends in less than 25 days |
| `happywan` | A kind of HappyWan shot has no card |
| `prices` | A price is not the published one that the programs know. **If Fal has really changed its price, a card alone is not enough:** the price in the programs changes first, in a reviewed release |
| `exact` | The balance reader's `LEDGER_PRICE_EXACT` is missing, so no card would price anything. Find out first why; a renewal does not repair it |
| `day` | `CARDS_DAY` does not have its form |

A kind of shot that the ledger stopped after a bill above its maximum is not started again by a renewal at the same price.
