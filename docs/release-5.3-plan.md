# Release 5.3: architecture review and plan

Base: `main` at `5825ab051a273717017bf4fb4893487a015ba331`. Local development and offline tests only.

**Goal:** the owner selects **Build Video** once. Everything after that runs without a browser, a script or a second approval, until the video can be played and its cost is final.

## 1. What already runs by itself in 5.2.4
| Step | Where |
|---|---|
| Plan checks and an immutable, digest-bound quote | `long_video_plan`, `long_video_reservations` |
| Hold, capacity, price freshness, one plan at a time | `fal_capacity_ledger.approve` |
| One shot at a time, never sent twice | `ledger_worker`, `ledger_worker_main` |
| Fetch, check and private archive of each clip | `ledger_adopter` |
| Billing evidence, settlement, plan closing | `ledger_evidence_source`, `ledger_settlement` |

The provider, money and identity rules in these files stay as they are.

## 2. What is still manual or can get stuck
| # | Gap | 5.3 change |
|---|---|---|
| G1 | A finished video needs a script and an API settings change before Studio can serve it | The adopter records the final receipt in the ledger (`record_final`, write-once). The API reads it there |
| G2 | The video is joined only while the plan holds the ledger's fence. If the plan closes first, it is never joined | The adopter also finds closed plans without a final receipt (`pending_finals`) |
| G3 | Joining stops at 400 MB of clips | The cap follows the number of shots, up to the existing per-clip limit |
| G4 | A failed shot, a price change or a passed time limit leaves the plan open and blocks the next build | Settlement closes such a plan to new sends (`close_stalled`) and says why |
| G5 | Money held for shots that were never sent is not released after a stop or failure | Settlement runs the existing `sweep` rule for each such shot |
| G6 | A lost provider reply that is later proven by the provider's records cannot continue | Settlement binds the one proven request (`adopt_proven_request`); the chain continues. Nothing is sent again |
| G7 | A ledger clash or a slow writer at start costs a whole five-minute cycle | Bounded retries inside the run, only after an answer that proves nothing was written |
| G8 | After closing the browser there is no list, no progress and no reason for waiting | `builds` and `build` reads, two owner-only API routes, and a status page |
| G9 | A lost Build answer cannot be resolved later | The ledger's own approval record decides. "Not approved" is said only once the ledger has recorded it for good |
| G10 | Two clicks and a hold review before approval | One **Build Video** action, bound to the same confirmation as today |
| G11 | A sleeping API shows errors | Reads are retried with a clear status. A Build is never retried by itself |
| G12 | Activation check IDs are copied by hand between Studio and a script | The lane and collector find an open check themselves and attest. Studio waits and shows the result |

## 3. Data flow
```
Browser        API                     Ledger writer            Jobs (own schedules)
Build  ----->  save shot requests ---> approve (one commit)
(may close)                            plan + holds + fence
                                          |<-- lane: one send per shot, only after the last is final
                                          |<-- adopter: fetch, check, archive, receipt
                                          |<-- collector: requests, bills, prices, balance
                                          |<-- settlement: final, close, release holds and fence
                                          |<-- adopter: join, verify, record_final
Reopen ----->  builds / build <-------- read-only status
Play   ----->  export: owner + plan + every archive record + final receipt + stored bytes
```

### Plan states shown to the owner
```
not_approved   the ledger has recorded, for good, that this quote was not approved
unconfirmed    no approval found yet, but it could still arrive
rendering  ->  finishing (joining and publishing)  ->  ready
     |-------> stopped | failed (with the reason)  ->  closed when its sends are drained and holds released
settling: true while bills or holds are still open, in any state
```

## 4. Requirements, code and tests
| Req | Change | Main tests |
|---|---|---|
| 2 Cold start | G11 | Studio: retry reads, never Build. Acceptance B |
| 7 Plan validation | Existing checks, plus one readiness answer before Build | `test_r53_build` |
| 8 Pricing | Ledger preview supplies the current maximum; it is bound to Build | price change, stale quote |
| 9 Funding, reserve, capacity | Readiness and approve | insufficient funds |
| 11 Ledger readiness | Readiness reasons; G12 | open check attested; Stop never cleared |
| 12, 16 Scheduling, progression | Existing chain; G7 | Acceptance A, D |
| 13 Submission verification | G6 | Acceptance E |
| 14 Contention | G7 | Acceptance D |
| 15 Monitoring | G8 | status through every stage |
| 17 Exceptions and reasons | G4, G8 | failed shot, cutoff, price change |
| 18 Safety stops | Existing latches; shown in status | Acceptance F |
| 19 Spend, hold, exposure | `build` read | totals equal the ledger |
| 20 Archive and integrity | Existing; retry on contention | Acceptance G |
| 21 Completion | Existing | Acceptance A |
| 22 Reconciliation and closing | G4, G5 | Acceptance H |
| 23 Assembly | G2, G3 | interrupted, repeated, corrupted |
| 24 Private publication | G1 | Acceptance A, G |
| R91 Demo | Local, synthetic, no cloud settings accepted | Acceptance I |

## 5. Rules kept
- One owner confirmation binds the project, quote digest, every shot, the cutoff and the maximum. No new approval path.
- A Stop is never cleared automatically. Resume stays an administrator action.
- Only an answer that proves "nothing was written" is retried. An unknown answer is resolved by reading.
- A shot is never sent twice. An unknown send keeps its full hold until it is proven.
- The final receipt is accepted only from the adopter's identity, only for a complete plan whose every shot is archived, only at the plan's own path, and only once.
- The old settings-based receipts keep working for videos made before 5.3.

## 6. Owner decision D1 (answered 2026-12-28: "Unblock after proof")
A send that was lost before it reached the provider leaves no provider record, so 5.2.4 holds the fence, and the next build, forever. 5.3 may settle it as **never received** (`settle_never_arrived`) when all of this is true:

- at least 24 hours have passed since the send;
- the latest collector run finished and read the whole request list and both billing feeds, from a baseline before the send to at least 24 hours after it;
- an earlier complete read by another run, at least one hour before, agrees, and both show every request and bill known by then;
- every request and bill in those reads belongs to another known shot, and the list does contain this plan's other requests;
- no tag link, unmatched money, conflict or billing anomaly is open.

The hold is then released, the plan closes with the reason, and the shot is never sent again. If a tagged request or bill appears later, the ledger posts the full maximum and sets both Stops. **This is the one change to a money-safety rule in 5.3, for close review.**

## 7. Deployment notes (not authorized here)
- Changed images: writer, API, Studio, and the worker used by the lane, collector, settlement and adopter. The writer goes first: every other change is additive to protocol 3.
- **A new lane image ends the current activation.** The rollout needs one new activation by the owner.
- The adopter needs no new storage permission. Its ledger role gains one command and one read.
