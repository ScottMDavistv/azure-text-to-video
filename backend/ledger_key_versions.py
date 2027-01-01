"""R206, R209, R210, R211, R244: which version of each Fal key is in use, and how a new one takes its place.

The ledger writer is the only place that decides this. ``KeyVersions(ledger)`` adds commands and reads to it and changes
none of the existing ones. It holds no key: only the SHA-256 of a key's ID, the vault's version ID, and what Fal says
about the key. Nothing here is reachable until the writer's own switch (``LEDGER_KEY_VERSIONS=1``) connects it.

The four keys, by purpose, and the only vault entries that exist for this page:
    render, billing, requests, clip

One replacement:
    open_check      Studio sends the fingerprint of a pasted key's ID                       (API)
    record_check    the balance reader says what Fal's key list shows; the LEDGER judges it (balance reader)
    issue_permit    ADMIN, after a new sign-in: one save of exactly this key                (API + ADMIN's token)
    use_permit      the key service, right before it writes; the permit works once          (key service)
    record_saved    the vault's own answer: the new version is the CANDIDATE                (key service)
    begin_use       a job has loaded a version and says which key it really is; for a new one this opens ONE proof run
                                                                                            (the job of that key)
    record_proof    that one run worked, and the ledger's own rows show it: it becomes ACTIVE (the same job)
    record_switched the old version was switched off in the vault                           (key service)

Rows, all in the ledger's one partition, so that every step is one conditional write with the account row:
    keyslot:<purpose>   active, candidate, retiring: {version, keyIdFp, expiresAt, at}, a counter, what was last seen at work
    keyruns:<purpose>   the runs that have loaded a key and have not said that they are over
    keycheck:<id>, keypermit:<id>, keyuse:<id>, keyhist:<purpose>:<n>, keynotice:<id>, signin:<sign-in id>
    account.keyFence    "" | "write" | "retire" | "proof" | "activate:<version>:<fingerprint>": while it stands, nobody can press Resume

Safe by construction:
- a version is never guessed: a missing slot or version is a refusal, and the job then does nothing;
- an unclear write is settled only by finding the permit's mark in the vault. Not finding it proves nothing: it stays
  unclear, and nothing else can be saved, until ADMIN has looked in Azure and ends it with a new sign-in;
- a proof names one run of one version, is judged by the ledger's own rows, and counts once;
- every run is written down before it uses a key, and says when it is over. The old version is switched off only after the
  proof, only while nothing is built, only when no run that loaded it is left, and only the version that the proven one
  replaced. Once it is replaced no further run can be written down with it. A proven key is never taken back.
"""
from datetime import datetime, timedelta, timezone
import json
import re
import secrets
from hashlib import sha256
import hmac

from fal_capacity_ledger import (FINAL, SUBMITTED, ROLE_ADOPT_LONG, ROLE_API, ROLE_COLLECT, ROLE_DISPATCH, SHA256_RE,
                                 LedgerRefused, _canon_json, _iso, _utc, confirm_hash)
from sign_in_claims import NotFresh, check_fresh_sign_in
from ledger_key_names import ENTRIES, PERMIT_RE, PURPOSES, ROLE_KEYS, VERSION_RE

_SCOPE_ROLE = {"billing": "billing", "requests": "requests", "clip": "adopter"}
_USER = {"render": ROLE_DISPATCH["long-video"], "billing": ROLE_COLLECT, "requests": ROLE_COLLECT, "clip": ROLE_ADOPT_LONG}
_ONE_RUN = ("billing", "requests")                # both are used by one run, so only one of them may be new at a time
_LOOK_BACK = 10          # so many runs back: with the lasting record (R246) some runs read history instead of the whole list

CHECK_LIFE = timedelta(minutes=10)                # from Fal's answer to the permit
CHECK_WAIT = timedelta(minutes=30)                # how long an unanswered check stays open
REFUSED_LIFE = timedelta(hours=1)                 # how long Fal's own no to the billing key in use counts
PERMIT_LIFE = timedelta(minutes=5)
SETTLE_AFTER = timedelta(minutes=10)              # an unclear write can still arrive for a while
CLOSE_AFTER, CLOSE_LOOKS = timedelta(hours=1), 3  # before ADMIN may end an unclear write, and how often it was looked for
SEEN_LIFE = timedelta(hours=24)                   # how long "seen at work" is said without a new look
RUN_LIMIT = timedelta(hours=24)                   # a run that never said it is over. Azure itself ends each of these jobs within an hour
MAX_RUNS = 50
RENDER_LIFE = timedelta(days=30)
MIN_LEFT = {"render": timedelta(days=1), "billing": timedelta(days=7), "requests": timedelta(days=7), "clip": timedelta(days=7)}
WARN = timedelta(days=14)
MAX_FAILED = 2
ID_RE = re.compile(r"[0-9a-f]{32}")
NOTICE_RE = re.compile(r"(?:render|billing|requests|clip)-[0-9]{6}|unclear-[0-9a-f]{32}")


def _refuse(code):
    raise LedgerRefused(code)


def _need(ok, code="invalid_request"):
    if not ok:
        raise LedgerRefused(code)


def _purpose(p):
    _need(type(p) is str and p in PURPOSES)
    return p


def _fp(v):
    _need(type(v) is str and SHA256_RE.fullmatch(v) is not None)
    return v


def _match(pattern, v):
    _need(type(v) is str and pattern.fullmatch(v) is not None)
    return v


class KeyVersions:
    def __init__(self, ledger):
        self.l = ledger

    # ------------------------------------------------------------------ small helpers
    def _slot(self, purpose):
        return self.l._get("keyslot:" + purpose)

    @staticmethod
    def _part(slot, name):
        return json.loads((slot or {}).get(name) or "null")

    def _in_use(self, purpose, slot, act):
        """A new render key is in use from its activation on, before its first paid shot has proven it."""
        active, cand = self._part(slot, "active"), self._part(slot, "candidate")
        return cand if (purpose == "render" and cand and act and act.get("state") == "active"
                        and act["vaultVersion"] == cand["version"]) else active

    def _now(self):
        return self.l.clock()

    def _put(self, row, **changes):
        return self.l._upd(row, **{k: (_canon_json(v) if isinstance(v, dict) else ("" if v is None else v))
                                   for k, v in changes.items()})

    def _owner_once(self, caller, token, command, objects, values):
        """As ``Ledger._owner``, for the confirmations of this file: ADMIN's own, unused token for exactly these values."""
        self.l._role(caller, ROLE_API)
        _need(token is not None and token.oid in self.l.owner_oids, "owner_required")
        age = self._now() - token.issued_at
        _need(-timedelta(seconds=60) <= age <= timedelta(minutes=10), "owner_token_stale")
        _need(hmac.compare_digest(token.confirm, confirm_hash(command, self.l.account, self.l.env, objects, values)),
              "confirm_mismatch")
        _need(self.l._get("uti:" + token.uti) is None, "owner_token_used")
        return [self.l._new("uti:" + token.uti, oid=token.oid, command=command, at=_iso(self._now()))]

    def _fresh_once(self, token, sign_in, *, started_at, used):
        """ADMIN's new sign-in with a second factor, good for one thing only."""
        try:
            fresh = check_fresh_sign_in(sign_in, owner_object_id=token.oid, started_at=started_at, now=self._now())
        except NotFresh as exc:
            _refuse(exc.code)
        _need(self.l._get("signin:" + fresh.sign_in_id) is None, "sign_in_used")
        return [self.l._new("signin:" + fresh.sign_in_id, used=used, at=_iso(self._now()))]

    @staticmethod
    def _usable_until(part):
        """The earlier of Fal's end and the vault's own: a job can use the key no longer than that."""
        ends = [part["expiresAt"], *([part["vaultEnd"]] if part.get("vaultEnd") else [])]
        return min(ends, key=_utc)

    def _fence_after(self, acct, purpose, candidate=None, *, write_over=False, off_over=False):
        """What holds Resume after this commit, worked out from every key change that is open, never from this one alone: a write
        nobody knows the end of, then an old version that is just being switched off, then a read key without its proof, then a saved render key that is not the activated one.
        ``candidate``: what ``purpose`` has after this commit. ``write_over``, ``off_over``: this commit ends that step."""
        if not write_over and self._open_write(acct) is not None:
            return "write"
        if any((self._slot(p) or {}).get("switchingOff") for p in PURPOSES if not (off_over and p == purpose)):
            return "retire"
        left = {p: candidate if p == purpose else self._part(self._slot(p), "candidate") for p in PURPOSES}
        if any(left[p] for p in _ONE_RUN):
            return "proof"
        return f"activate:{left['render']['version']}:{left['render']['keyIdFp']}" if left["render"] else ""

    def _notice(self, name, event, purpose):
        return self.l._new("keynotice:" + name, event=event, purpose=purpose, state="due", at=_iso(self._now()))

    # ------------------------------------------------------------------ the start: what is in use today
    def start_values(self, versions):
        """What ADMIN confirms when the four present versions are written down for the first time."""
        _need(type(versions) is dict and set(versions) == set(PURPOSES))
        for v in versions.values():
            _need(type(v) is dict and set(v) == {"version", "keyIdFp", "expiresAt"})
            _match(VERSION_RE, v["version"]), _fp(v["keyIdFp"])
            try:
                _utc(v["expiresAt"])
            except (TypeError, ValueError):
                _refuse("invalid_request")
        _need(len({v["keyIdFp"] for v in versions.values()}) == 4 and len({v["version"] for v in versions.values()}) == 4)
        return {"versions": versions}

    def read_start_preview(self, caller, *, versions):
        """For Studio: the install names version and end date of each key; which key each one is comes from the ledger's own
        rows (the activation, the approved scope). The command checks all of it again."""
        self.l._role(caller, ROLE_API)
        _need(type(versions) is dict and set(versions) == set(PURPOSES)
              and all(type(v) is dict and set(v) == {"version", "expiresAt"} for v in versions.values()))
        _need(all(self._slot(p) is None for p in PURPOSES), "keys_started")
        act, scope = self.l._activation(self.l._begin()), self.l._scope()
        _need(act is not None and act.get("state") == "active" and scope is not None, "activation_missing")
        pinned = {k["role"]: k["keyIdFp"] for k in scope["readKeys"]}
        _need(set(_SCOPE_ROLE.values()) <= set(pinned), "keys_mismatch")
        _need(versions["render"]["version"] == act["vaultVersion"], "activation_mismatch")
        values = self.start_values({p: {**versions[p], "keyIdFp": act["keyIdFp"] if p == "render" else pinned[_SCOPE_ROLE[p]]}
                                    for p in PURPOSES})
        return {"values": values, "confirm": confirm_hash("keyStart", self.l.account, self.l.env, ["keyslots"], values)}

    def start(self, caller, token, *, operation_id, versions):
        """Once, at the install. The render key must be the one of the present activation, the read keys the ones of the
        approved scope: this writes down what is so, and can switch nothing."""
        acct = self.l._begin()
        args = dict(versions=versions)
        if (r := self.l._op_replay(operation_id, "key_start", args)) is not None:
            return r["result"]
        uti = self._owner_once(caller, token, "keyStart", ["keyslots"], self.start_values(versions))
        _need(all(self._slot(p) is None for p in PURPOSES), "keys_started")
        act, scope = self.l._activation(acct), self.l._scope()
        _need(act is not None and act.get("state") == "active" and scope is not None, "activation_missing")
        _need((act["vaultVersion"], act["keyIdFp"]) == (versions["render"]["version"], versions["render"]["keyIdFp"]),
              "activation_mismatch")
        pinned = {k["role"]: k["keyIdFp"] for k in scope["readKeys"]}
        _need(all(pinned.get(_SCOPE_ROLE[p]) == versions[p]["keyIdFp"] for p in _SCOPE_ROLE), "keys_mismatch")
        now, result = _iso(self._now()), {"started": True}
        self.l._finish(acct, uti + [
            self.l._new("keyslot:" + p, active=_canon_json({**versions[p], "at": now, "first": True}), candidate="", retiring="", failed=0, count=0)
            for p in PURPOSES] + [self.l._audit("keyStart", caller, uti=token.uti)]
            + self.l._op_new(operation_id, "key_start", args, result))
        return result

    def check_first(self, caller):
        """What the install wrote down is not believed: the balance reader opens a check of the next key from the first set-up, and
        Fal's own list has to confirm its account, rights and end date. None left, or ADMIN's own check is open: nothing."""
        self.l._role(caller, ROLE_COLLECT)
        acct = self.l._begin()
        for p in PURPOSES:
            active = self._part(self._slot(p), "active")
            if active and active.get("first") is True and not active.get("no") and self.read_open_check(caller) is None:
                cid = secrets.token_hex(16)
                self.l._finish(acct, [self.l._new("keycheck:" + cid, purpose=p, keyIdFp=active["keyIdFp"], state="open", reason="", at=_iso(self._now()), recheck=True),
                                      self.l._audit("keyCheckFirst", caller, purpose=p, check=cid)], keyCheckId=cid)
                return {"checkId": cid}
        return {"checkId": None}

    def _first_checked(self, row, reason, effective):
        """Fal's word about a key from the first set-up. Its date replaces the one that was written down."""
        slot = self._slot(row["purpose"])
        active = self._part(slot, "active")
        if row["recheck"] is not True or not active or active.get("first") is not True or active["keyIdFp"] != row["keyIdFp"]:
            return []
        if reason:
            return [self._put(slot, active={**active, "no": reason})]
        return [self._put(slot, active={k: v for k, v in active.items() if k not in ("first", "no")} | {"expiresAt": effective["expiresAt"]})]

    def _all_adopted(self, purpose):
        """No key is replaced before every job has taken over its version from the ledger, and Fal has confirmed every key that the
        install wrote down. Only a billing key that has ended may go first, because without it Fal confirms nothing."""
        for p in PURPOSES:
            slot = self._slot(p)
            _need(slot is not None and slot.get("adopted") is True and self._part(slot, "active").get("vaultRead") is True, "keys_not_adopted")
            _need(self._part(slot, "active").get("first") is not True or (purpose == "billing" and self._billing_gone()), "keys_not_adopted")

    # ------------------------------------------------------------------ the billing key has ended: nothing can look a key up
    def record_refused(self, caller, *, version):
        """The balance reader: Fal itself refused the billing key in use (401 or 403). A slow or broken Fal is not told here."""
        self.l._role(caller, ROLE_COLLECT)
        acct, slot = self.l._begin(), self._slot("billing")
        _need(slot is not None and self._part(slot, "active")["version"] == _match(VERSION_RE, version), "key_version_changed")
        self.l._finish(acct, [self._put(slot, refusedVersion=version, refusedAt=_iso(self._now())), self.l._audit("keyRefusedByFal", caller, purpose="billing", version=version)])
        return {"noted": True}

    def _billing_gone(self):
        """ADMIN, Jan 1, 2027: only then may a new billing key check itself. Its date is over, in Fal or in our vault, or Fal has
        refused exactly this version within the last hour."""
        slot, now = self._slot("billing"), self._now()
        active = self._part(slot, "active")
        return (now >= _utc(active.get("vaultEnd") or _iso(_utc(active["expiresAt"]) - timedelta(days=1)))
                or (slot.get("refusedVersion") == active["version"] and now - _utc(slot["refusedAt"]) <= REFUSED_LIFE))

    def _check_itself(self, acct, fp, ends_on):
        """No key is left that could ask Fal about this one. ADMIN names the end date that Fal shows; it is taken a day early,
        because his day and Fal's may differ. Nothing is believed: the key is only saved, and its first run has to show with
        Fal's own list whose it is, what it may do and when it ends (``record_self``), before the ledger takes anything from it."""
        try:
            end = datetime.strptime(ends_on, "%Y-%m-%d").replace(tzinfo=timezone.utc) - timedelta(days=1)
        except ValueError:
            _refuse("invalid_request")
        taken = any((self._part(self._slot(p), part) or {}).get("keyIdFp") == fp for p in PURPOSES for part in ("active", "candidate", "retiring"))
        reason = "key_already_in_use" if taken else "key_ends_too_soon" if end - self._now() <= MIN_LEFT["billing"] else ""
        cid, now = secrets.token_hex(16), _iso(self._now())
        prior = self.l._get("keycheck:" + acct["keyCheckId"]) if acct.get("keyCheckId") else None
        ops = [self.l._new("keycheck:" + cid, purpose="billing", keyIdFp=fp, state="refused" if reason else "passed", reason=reason, at=now, checkedAt=now,
                           recheck=False, itself=True, endsOn=ends_on, effective=_canon_json({"mode": "", "permissions": [], "expiresAt": _iso(end)}))]
        if prior is not None and prior["state"] == "open":
            ops.append(self.l._upd(prior, state="superseded"))
        return cid, ops

    def record_self(self, caller, *, use_id, found, key_list_digest, team_fp=None, key_id_fp=None, effective=None):
        """What Fal's list says about the billing key that read it, in its own proof run and before anything else is read. Any
        doubt discards the key. Only after a yes can the run prove it, and its end date is now Fal's."""
        self.l._role(caller, ROLE_COLLECT)
        _fp(key_list_digest), _need(type(found) is bool)
        acct, slot = self.l._begin(), self._slot("billing")
        use = self.l._get("keyuse:" + _match(ID_RE, use_id))
        cand = self._part(slot, "candidate")
        _need(use is not None and use["state"] == "open" and use["byOid"] == caller.oid and cand is not None and cand.get("itself") is True
              and slot.get("proofId") == use_id and use["version"] == cand["version"], "key_version_changed")
        _need(not found or key_id_fp == cand["keyIdFp"])
        reason = self._judge("billing", cand["keyIdFp"], found, team_fp, effective, True)
        if not reason and not timedelta(0) <= _utc(effective["expiresAt"]) - _utc(cand["expiresAt"]) <= timedelta(days=3):
            reason = "key_other_end_date"                # not the key whose date ADMIN read in Fal
        audit = self.l._audit("keySelfCheck", caller, version=cand["version"], use=use_id, reason=reason, keyListDigest=key_list_digest)
        if reason:
            self.l._finish(acct, [self._put(slot, candidate=None, retiring=cand, failed=0, proofId="", refusedWhy=reason),
                                  self.l._upd(use, state="discarded", endedAt=_iso(self._now())), audit], keyFence=self._fence_after(acct, "billing"))
            return {"state": "refused"}
        good = {k: v for k, v in cand.items() if k != "itself"} | {"expiresAt": effective["expiresAt"], **({} if cand.get("vaultRead") is True else {"vaultEnd": _iso(_utc(cand["expiresAt"]) - timedelta(days=1))})}
        self.l._finish(acct, [self._put(slot, candidate=good), audit])
        return {"state": "passed"}

    # ------------------------------------------------------------------ the old render key may come back
    def may_return(self, acct, act):
        """ADMIN, Jan 1, 2027: a key change alone ended this activation, every write is over, no new render key is left, and the
        ledger still names this very version and key. ADMIN then activates it with the usual attested check; nothing resumes."""
        by = self.l._get("keypermit:" + act["endedBy"]) if act is not None and act.get("state") == "revoked" and act.get("endedBy") else None
        slot = self._slot("render")
        if by is None or slot is None or self._open_write(acct) is not None or slot.get("candidate"):
            return False
        active = self._part(slot, "active")
        return (active["version"], active["keyIdFp"]) == (act["vaultVersion"], act["keyIdFp"]) and self._now() < _utc(active["expiresAt"])

    # ------------------------------------------------------------------ R209: the check, before anything is saved
    def open_check(self, caller, *, purpose, key_id_fp=None, ends_on=None):
        """Only the fingerprint of the key's ID. Without one: the key that is in use now (R244). It changes no key, so it
        needs no new sign-in. One is open at a time. ``ends_on``: only for a new billing key while the one in use is over."""
        self.l._role(caller, ROLE_API)
        _purpose(purpose)
        acct = self.l._begin()
        slot = self._slot(purpose)
        _need(slot is not None, "keys_not_started")
        key_id_fp = self._in_use(purpose, slot, self.l._activation(acct))["keyIdFp"] if key_id_fp is None else _fp(key_id_fp)
        if purpose == "billing" and key_id_fp != self._part(slot, "active")["keyIdFp"] and self._billing_gone():
            _need(ends_on is not None, "key_checks_itself")
            cid, ops = self._check_itself(acct, key_id_fp, ends_on)
            self.l._finish(acct, ops + [self.l._audit("keyCheckItself", caller, purpose=purpose, check=cid)], keyCheckId=cid)
            return {"checkId": cid}
        _need(ends_on is None, "key_check_stale")         # the billing key in use works again: it does the looking up
        cid = secrets.token_hex(16)
        prior = self.l._get("keycheck:" + acct["keyCheckId"]) if acct.get("keyCheckId") else None
        ops = [self.l._new("keycheck:" + cid, purpose=purpose, keyIdFp=key_id_fp, state="open", reason="", at=_iso(self._now()),
                           recheck=key_id_fp == self._in_use(purpose, slot, self.l._activation(acct))["keyIdFp"])]
        if prior is not None and prior["state"] == "open":
            ops.append(self.l._upd(prior, state="superseded"))
        self.l._finish(acct, ops + [self.l._audit("keyCheckOpen", caller, purpose=purpose, check=cid)], keyCheckId=cid)
        return {"checkId": cid}

    def read_open_check(self, caller):
        self.l._role(caller, ROLE_COLLECT)
        acct = self.l._begin()
        row = self.l._get("keycheck:" + acct["keyCheckId"]) if acct.get("keyCheckId") else None
        if row is None or row["state"] != "open" or self._now() - _utc(row["at"]) > CHECK_WAIT:
            return None
        return {"checkId": acct["keyCheckId"], "keyIdFp": row["keyIdFp"]}

    def _judge(self, purpose, fp, found, team_fp, effective, recheck):
        """The first reason against this key, or "". Fal's words only; what Fal does not report is never claimed."""
        if found is not True or team_fp != self.l.account:
            return "key_not_from_account"
        if type(effective) is not dict or set(effective) != {"mode", "permissions", "expiresAt"}:
            return "key_without_end_date"          # the balance reader gives no end date only if Fal gives none
        scope = self.l._scope()
        if scope is None:
            return "key_rights_unknown"
        want = (scope["approvedRender"]["permissions"] if purpose == "render" else
                next(k["effectivePermissions"] for k in scope["readKeys"] if k["role"] == _SCOPE_ROLE[purpose]))
        if effective["permissions"] != want or effective["mode"] == "legacy" or (purpose == "render" and effective["mode"] != "custom"):
            return "key_wrong_rights"
        try:
            left = _utc(effective["expiresAt"]) - self._now()
        except (TypeError, ValueError):
            return "key_without_end_date"
        if purpose == "render" and left > RENDER_LIFE:
            return "key_lasts_too_long"
        if left <= (timedelta(0) if recheck else MIN_LEFT[purpose]):
            return "key_ends_too_soon"
        for p in PURPOSES:
            for part in ("active", "candidate", "retiring"):
                if (self._part(self._slot(p), part) or {}).get("keyIdFp") == fp and not (recheck and p == purpose):
                    return "key_already_in_use"
        return ""

    def record_check(self, caller, *, check_id, found, key_list_digest, team_fp=None, key_id_fp=None, effective=None):
        self.l._role(caller, ROLE_COLLECT)
        _match(ID_RE, check_id), _fp(key_list_digest)
        _need(type(found) is bool)
        acct = self.l._begin()
        row = self.l._get("keycheck:" + check_id)
        _need(row is not None and acct.get("keyCheckId") == check_id and row["state"] == "open"
              and self._now() - _utc(row["at"]) <= CHECK_WAIT, "key_check_stale")
        _need(not found or key_id_fp == row["keyIdFp"])
        reason = self._judge(row["purpose"], row["keyIdFp"], found, team_fp, effective, row["recheck"] is True)
        self.l._finish(acct, self._first_checked(row, reason, effective) + [
            self.l._upd(row, state="refused" if reason else "passed", reason=reason, checkedAt=_iso(self._now()),
                        effective=_canon_json(effective) if effective else "", keyListDigest=key_list_digest),
            self.l._audit("keyCheck", caller, check=check_id, reason=reason)])
        return {"state": "refused" if reason else "passed"}

    def read_check(self, caller, *, check_id):
        """For the page: the result in fixed words, Fal's end date and rights. No fingerprint, no list."""
        self.l._role(caller, ROLE_API)
        row = self.l._get("keycheck:" + _match(ID_RE, check_id))
        _need(row is not None, "not_found")
        eff = json.loads(row.get("effective") or "null") or {}
        state = row["state"]
        if state == "open" and self._now() - _utc(row["at"]) > CHECK_WAIT:
            state = "unanswered"
        return {"purpose": row["purpose"], "state": state, "reason": row.get("reason") or None,
                "checkedAt": row.get("checkedAt") or None, "expiresAt": eff.get("expiresAt"),
                "permissions": eff.get("permissions"), "recheck": row["recheck"] is True, "itself": row.get("itself") is True}

    # ------------------------------------------------------------------ the permit: one save of exactly this key
    def _replaceable(self, acct, purpose):
        slot = self._slot(purpose)
        _need(slot is not None, "keys_not_started")
        _need(self.l._idle(acct), "not_idle")
        self._all_adopted(purpose)
        for p in (_ONE_RUN if purpose in _ONE_RUN else (purpose,)):
            other = self._slot(p)
            _need(not other.get("candidate"), "key_change_unfinished")
            _need(not other.get("retiring"), "key_change_unfinished")
        self.l._key_fence(acct)                       # one change at a time; a new render key that is activated may wait for its shot
        open_permit = self.l._get("keypermit:" + acct["keyPermitId"]) if acct.get("keyPermitId") else None
        # an unused permit ends as soon as a new one is issued: only the newest is ever accepted
        _need(open_permit is None or open_permit["state"] in ("issued", "done", "refused", "void"), "key_change_unfinished")
        return slot

    def read_permit_preview(self, caller, *, check_id):
        """For Studio: the values ADMIN confirms, and their confirmation, from the same place as the command's own."""
        values = self.permit_values(caller, check_id=check_id)
        return {"values": values, "confirm": confirm_hash("keyPermit", self.l.account, self.l.env, ["keycheck:" + check_id], values)}

    def permit_values(self, caller, *, check_id):
        """What ADMIN sees and confirms. Built in one place, used by the preview and by the command."""
        self.l._role(caller, ROLE_API)
        row = self.l._get("keycheck:" + _match(ID_RE, check_id))
        _need(row is not None and row["state"] == "passed" and row["recheck"] is not True, "key_check_stale")
        _need(self._now() - _utc(row["checkedAt"]) <= CHECK_LIFE, "key_check_stale")
        slot = self._slot(row["purpose"])
        _need(slot is not None, "keys_not_started")
        self._all_adopted(row["purpose"])                # said before ADMIN is asked to sign in
        return {"checkId": check_id, "purpose": row["purpose"], "entry": ENTRIES[row["purpose"]], "keyIdFp": row["keyIdFp"],
                "expiresAt": json.loads(row["effective"])["expiresAt"], "replaces": self._part(slot, "active")["version"],
                **({"itself": True} if row.get("itself") is True else {})}

    def issue_permit(self, caller, token, *, check_id, sign_in):
        """``sign_in``: the verified claims of ADMIN's own token (the service passes them, never the caller). The sign-in
        must be newer than Fal's answer, and one sign-in gives one permit. The permit's text is returned once and stored
        only as a digest."""
        acct = self.l._begin()
        values = self.permit_values(caller, check_id=check_id)
        uti = self._owner_once(caller, token, "keyPermit", ["keycheck:" + check_id], values)
        row = self.l._get("keycheck:" + check_id)
        once = self._fresh_once(token, sign_in, started_at=_utc(row["checkedAt"]), used="keyPermit")
        self._replaceable(acct, values["purpose"])
        permit = secrets.token_hex(32)
        pid = sha256(permit.encode()).hexdigest()
        prior = self.l._get("keypermit:" + acct["keyPermitId"]) if acct.get("keyPermitId") else None
        ops = uti + once + [
            self.l._new("keypermit:" + pid, state="issued", at=_iso(self._now()), expiresAt=_iso(self._now() + PERMIT_LIFE),
                        ownerOid=token.oid, **{k: v for k, v in values.items() if k != "expiresAt"}, keyExpiresAt=values["expiresAt"]),
            self.l._upd(row, state="used"),
            self.l._audit("keyPermit", caller, purpose=values["purpose"], check=check_id, uti=token.uti)]
        if prior is not None and prior["state"] == "issued":
            ops.append(self.l._upd(prior, state="void"))
        self.l._finish(acct, ops, keyPermitId=pid)
        return {"permit": permit, "expiresAt": _iso(self._now() + PERMIT_LIFE)}

    def _permit(self, acct, permit, *states):
        pid = sha256(_match(PERMIT_RE, permit).encode()).hexdigest()
        row = self.l._get("keypermit:" + pid)
        _need(row is not None and acct.get("keyPermitId") == pid and row["state"] in states, "key_permit_stale")
        return pid, row

    def read_permit(self, caller, *, permit):
        """For the key service, before it makes a one-time encryption key: is this a permit that could still be used?"""
        self.l._role(caller, ROLE_KEYS)
        _, row = self._permit(self.l._begin(), permit, "issued")
        _need(self._now() <= _utc(row["expiresAt"]), "key_permit_stale")
        return {"purpose": row["purpose"], "expiresAt": row["expiresAt"]}

    def use_permit(self, caller, *, permit, key_id_fp):
        """The last check, in the same write that uses the permit up. ``key_id_fp``: what the service worked out from the
        key it holds. Only after this answer, and only once, may it write. For the render key the old activation ends here:
        from now on nothing can send until the new version is activated."""
        self.l._role(caller, ROLE_KEYS)
        _fp(key_id_fp)
        acct = self.l._begin()
        pid, row = self._permit(acct, permit, "issued")
        slot = self._slot(row["purpose"])
        reason = None
        if self._now() > _utc(row["expiresAt"]):
            reason = "key_permit_stale"
        elif not hmac.compare_digest(key_id_fp, row["keyIdFp"]):
            reason = "key_not_the_checked_one"
        elif not self.l._idle(acct):
            reason = "not_idle"
        elif slot.get("candidate") or slot.get("retiring") or self._part(slot, "active")["version"] != row["replaces"]:
            reason = "key_version_changed"
        if reason:                                  # a permit that met anything unexpected never works again
            self.l._finish(acct, [self.l._upd(row, state="refused", reason=reason), self.l._audit("keyPermitRefused", caller, reason=reason)])
            return {"state": "refused", "reason": reason, "entry": None, "mark": None, "vaultExpiresAt": None}
        mark = secrets.token_hex(16)
        ops = [self.l._upd(row, state="used", usedAt=_iso(self._now()), mark=mark, serviceOid=caller.oid),
               self.l._audit("keyPermitUsed", caller, purpose=row["purpose"])]
        if row["purpose"] == "render":
            act = self.l._activation(acct)
            if act is not None and act.get("state") == "active":
                ops.append(self.l._upd(act, state="revoked", endedBy=pid))
        self.l._finish(acct, ops, keyFence="write")
        return {"state": "write", "reason": None, "entry": row["entry"], "mark": mark,
                "vaultExpiresAt": self._vault_end(row)}

    # ------------------------------------------------------------------ after the write
    def _candidate_ops(self, row, version, caller, command):
        slot = self._slot(row["purpose"])
        n = int(slot.get("count", 0)) + 1
        new = {"version": version, "keyIdFp": row["keyIdFp"], "expiresAt": row["keyExpiresAt"], "at": _iso(self._now()), "vaultEnd": self._vault_end(row),
               **({"itself": True} if row.get("itself") is True else {})}
        return [self.l._upd(row, state="done", version=version),
                self._put(slot, candidate=new, failed=0, count=n, proofId="", refusedWhy=""),
                self._notice(f"{row['purpose']}-{n:06d}", "fal-key-saved", row["purpose"]),
                self.l._new(f"keyhist:{row['purpose']}:{n:06d}", version=version, replaces=row["replaces"], byOid=row["ownerOid"],
                            savedAt=new["at"], expiresAt=row["keyExpiresAt"]),
                self.l._audit(command, caller, purpose=row["purpose"], version=version)]

    def record_saved(self, caller, *, permit, version):
        """The vault answered the write with this version. The same call again gives the same answer."""
        self.l._role(caller, ROLE_KEYS)
        _match(VERSION_RE, version)
        acct = self.l._begin()
        _, row = self._permit(acct, permit, "used", "unclear", "done")
        if row["state"] == "done":
            _need(row["version"] == version, "key_version_changed")
            return {"saved": True}
        self._save(acct, row, version, caller, "keySaved")
        return {"saved": True}

    def _save(self, acct, row, version, caller, command):
        fence = self._fence_after(acct, row["purpose"], {"version": version, "keyIdFp": row["keyIdFp"]}, write_over=True)
        self.l._finish(acct, self._candidate_ops(row, version, caller, command), keyFence=fence)

    def record_unclear(self, caller, *, permit, refused=False):
        """``refused``: the vault said no, so nothing was written. Otherwise nobody knows yet: nothing is written again,
        and the job that reads this entry looks for the permit's mark (``read_unclear``, ``settle_unclear``)."""
        self.l._role(caller, ROLE_KEYS)
        _need(type(refused) is bool)
        acct = self.l._begin()
        _, row = self._permit(acct, permit, "used", "unclear")
        if row["state"] == "unclear":
            return {"state": "unclear"}
        if refused:
            self.l._finish(acct, [self.l._upd(row, state="refused", reason="vault_refused"),
                                  self.l._audit("keySaveUnclear", caller, purpose=row["purpose"], refused=True)], keyFence=self._fence_after(acct, row["purpose"], write_over=True))
            return {"state": "refused"}
        self.l._finish(acct, [self.l._upd(row, state="unclear", looks=0), self._notice("unclear-" + row["mark"], "fal-key-unclear", row["purpose"]),
                              self.l._audit("keySaveUnclear", caller, purpose=row["purpose"], refused=False)])
        return {"state": "unclear"}

    def _unclear(self, acct, caller):
        row = self.l._get("keypermit:" + acct["keyPermitId"]) if acct.get("keyPermitId") else None
        # a service that died between the write and its report leaves "used"; after the wait that is unclear as well
        if row is None or row["state"] not in ("used", "unclear") or _USER[row["purpose"]] != caller.role \
                or self._now() - _utc(row["usedAt"]) < SETTLE_AFTER:
            return None
        return row

    def read_unclear(self, caller):
        self.l._role(caller, *set(_USER.values()))
        row = self._unclear(self.l._begin(), caller)
        return None if row is None else {"purpose": row["purpose"], "entry": row["entry"], "mark": row["mark"], "vaultExpiresAt": self._vault_end(row)}

    @staticmethod
    def _vault_end(row):
        """The vault's own date ends a day early, so that a job stops on our side first."""
        return _iso(_utc(row["keyExpiresAt"]) - timedelta(days=1))

    def settle_unclear(self, caller, *, mark, versions):
        """What the job found in the vault's list: the whole versions that carry the mark. One: that was the write. None: nobody
        knows, because a write can still arrive or the list can be behind; the change stays open. More than one is never
        expected, and stays held for ADMIN."""
        self.l._role(caller, *set(_USER.values()))
        _match(ID_RE, mark)
        _need(type(versions) is list and len(versions) <= 20 and all(type(v) is str and VERSION_RE.fullmatch(v) for v in versions))
        acct = self.l._begin()
        row = self._unclear(acct, caller)
        _need(row is not None and row["mark"] == mark, "key_permit_stale")
        _need(len(versions) <= 1, "key_save_held")
        if versions:
            self._save(acct, row, versions[0], caller, "keySaveFound")
            return {"state": "saved"}
        ops = [self.l._upd(row, state="unclear", looks=int(row.get("looks") or 0) + 1, lookedAt=_iso(self._now())),
               self.l._audit("keySaveNotFound", caller, purpose=row["purpose"])]
        if row["state"] == "used":                       # the service died before it could say anything
            ops.append(self._notice("unclear-" + mark, "fal-key-unclear", row["purpose"]))
        self.l._finish(acct, ops)
        return {"state": "unclear"}

    def _open_write(self, acct):
        row = self.l._get("keypermit:" + acct["keyPermitId"]) if acct.get("keyPermitId") else None
        return row if row is not None and row["state"] in ("used", "unclear") else None

    def _may_close(self, row):
        return (row["state"] == "unclear" and int(row.get("looks") or 0) >= CLOSE_LOOKS
                and self._now() - _utc(row["usedAt"]) >= CLOSE_AFTER)

    def read_close_preview(self, caller):
        """For Studio: what ADMIN confirms after looking in Azure that no such version exists, or after switching it off there."""
        self.l._role(caller, ROLE_API)
        row = self._open_write(self.l._begin())
        _need(row is not None and self._may_close(row), "key_save_open")
        values = {"purpose": row["purpose"], "mark": row["mark"], "usedAt": row["usedAt"]}
        return {"values": values, "confirm": confirm_hash("keyClose", self.l.account, self.l.env, ["keypermit:" + row["mark"]], values)}

    def close_unclear(self, caller, token, *, sign_in):
        """ADMIN ends an unclear write. It makes nothing the key in use and writes nothing to the vault. A version that turns up
        later stays unused: no program is ever told its name."""
        acct = self.l._begin()
        values = self.read_close_preview(caller)["values"]
        uti = self._owner_once(caller, token, "keyClose", ["keypermit:" + values["mark"]], values)
        row = self._open_write(acct)
        once = self._fresh_once(token, sign_in, started_at=None, used="keyClose")
        self.l._finish(acct, uti + once + [self.l._upd(row, state="refused", reason="closed_by_owner"),
                                           self.l._audit("keyClose", caller, purpose=row["purpose"], uti=token.uti)],
                       keyFence=self._fence_after(acct, row["purpose"], write_over=True))
        return {"state": "closed"}

    # ------------------------------------------------------------------ R212: one lasting notice for each saved version
    def read_notices(self, caller):
        self.l._role(caller, ROLE_KEYS, ROLE_COLLECT)
        return {"notices": [{"notice": r["RowKey"][10:], "event": r["event"], "purpose": r["purpose"]}
                            for r in self.l._rows("keynotice:") if r["state"] == "due"][:20]}

    def record_notice(self, caller, *, notice):
        """The line that the email looks for was written into the log. Said before this is confirmed, it is written again: twice, never
        not. Whether an email arrived is a different thing that nothing here knows; the row says so."""
        self.l._role(caller, ROLE_KEYS, ROLE_COLLECT)
        acct, row = self.l._begin(), self.l._get("keynotice:" + _match(NOTICE_RE, notice))
        _need(row is not None, "not_found")
        if row["state"] == "due":
            self.l._finish(acct, [self.l._upd(row, state="logged", loggedAt=_iso(self._now()), delivery="not verified")])
        return {"said": True}

    # ------------------------------------------------------------------ R210: what a job may use
    def read_version(self, caller, *, purpose, use):
        """``use``: "work" (everything) or "proof" (the one named proof run). Anything missing refuses; a job that is
        refused does nothing and never looks for another version."""
        _purpose(purpose)
        self.l._role(caller, _USER[purpose])
        _need(use in ("work", "proof"))
        slot = self._slot(purpose)
        _need(slot is not None, "keys_not_started")
        got = self._part(slot, "candidate" if use == "proof" else "active")
        if purpose == "render" and use == "work":
            # the activation stays the only authority for a send; before it exists there is nothing to send with
            act = self.l._activation(self.l._begin())
            _need(act is not None and act.get("state") == "active", "activation_missing")
            got = next((g for g in (self._part(slot, "candidate"), got) if g and g["version"] == act["vaultVersion"]
                        and g["keyIdFp"] == act["keyIdFp"]), None)
        if purpose == "render" and use == "proof" and got is None:
            acct = self.l._begin()                       # only to be attested again: the activation alone lets anything send
            got = self._part(slot, "active") if self.may_return(acct, self.l._activation(acct)) else None
        _need(got is not None, "key_version_missing")
        return {"entry": ENTRIES[purpose], "version": got["version"], "keyIdFp": got["keyIdFp"],
                "seen": self._seen(slot, got["version"]) is not None, "checksItself": got.get("itself") is True}

    def _confirmed(self, slot, part):
        """Really used lately, with the right key in it, and both end dates known from Fal and from the vault."""
        return self._seen(slot, part["version"]) is not None and part.get("first") is not True and part.get("vaultRead") is True and not part.get("no")

    # ------------------------------------------------------------------ R211, R244: what was really loaded, and the proof
    def _seen(self, slot, version):
        """When a job last loaded exactly this version and found the right key in it. None: not known, or too long ago."""
        at = slot.get("seenAt") if slot.get("seenVersion") == version else None
        return at if at and self._now() - _utc(at) <= SEEN_LIFE else None

    def begin_use(self, caller, *, purpose, version, key_id_fp, proof, vault_end=None, execution=None):
        """A job has read this version from the vault and worked out which key it holds. Another key than the ledger's own record
        stops the job, and Studio shows it. For a new key this opens the one named proof run; a run that was opened before and
        never reported is over and says nothing. Each run is written down before it uses the key, in both cases, and
        ``end_use`` takes it off again. ``vault_end``: the end date that the vault itself gave together with the key."""
        _purpose(purpose)
        self.l._role(caller, _USER[purpose])
        _match(VERSION_RE, version), _fp(key_id_fp)
        _need(type(proof) is bool and not (proof and purpose == "render"))
        _need(execution is None or (type(execution) is str and 0 < len(execution) <= 200))
        if vault_end is not None:
            try:
                vault_end = _iso(_utc(vault_end))
            except (TypeError, ValueError):
                _refuse("invalid_request")
        acct = self.l._begin()
        slot = self._slot(purpose)
        _need(slot is not None, "keys_not_started")
        want = self._part(slot, "candidate") if proof else self._in_use(purpose, slot, self.l._activation(acct))
        _need(want is not None and want["version"] == version, "key_version_changed")
        if not hmac.compare_digest(want["keyIdFp"], key_id_fp):
            self.l._finish(acct, [self._put(slot, wrongVersion=version), self.l._audit("keyWrong", caller, purpose=purpose, version=version)])
            return {"state": "wrong_key", "useId": None}
        seen = dict(seenVersion=version, seenAt=_iso(self._now()), **({"wrongVersion": ""} if slot.get("wrongVersion") == version else {}))
        seen |= dict(seenBy=caller.oid, seenExecution=execution or "")
        if vault_end is not None:                        # both dates are kept, each from the one who knows it; the earlier counts
            name = "candidate" if self._part(slot, "candidate") == want else "active"
            seen[name] = {**want, "vaultEnd": vault_end, "vaultRead": True}
            seen["adopted"] = True
        uid = secrets.token_hex(16)
        run = self._run_ops(purpose, {uid: {"version": version, "keyIdFp": key_id_fp, "at": seen["seenAt"], "byOid": caller.oid, "execution": execution or "",
                                            "claim": str(acct.get("collectorClaim", "0")) if purpose in _ONE_RUN else ""}})
        if not proof:
            self.l._finish(acct, [self._put(slot, **seen), *run])
            return {"state": "right_key", "useId": uid}
        self.l._finish(acct, [*run, self._put(slot, proofId=uid, **seen), self.l._audit("keyProofOpen", caller, purpose=purpose, version=version),
                              self.l._new("keyuse:" + uid, purpose=purpose, version=version, keyIdFp=key_id_fp, at=seen["seenAt"],
                                          byOid=caller.oid, state="open", claim=str(acct.get("collectorClaim", "0")) if purpose != "clip" else "",
                                          epoch=int(acct.get("collectorEpoch", 0)) if purpose != "clip" else 0, execution=execution or "")])
        return {"state": "right_key", "useId": uid}

    def _runs(self, purpose):
        row = self.l._get("keyruns:" + purpose)
        return row, json.loads(row["runs"]) if row is not None else {}

    def _run_ops(self, purpose, new=None, over=()):
        row, runs = self._runs(purpose)
        runs = {u: r for u, r in runs.items() if u not in over and self._now() - _utc(r["at"]) <= RUN_LIMIT} | (new or {})
        lost = (row or {}).get("lostUntil") or ""
        if len(runs) > MAX_RUNS:                         # many runs died: the oldest is forgotten, and nothing is switched off for a day
            runs.pop(min(runs, key=lambda u: runs[u]["at"]))
            lost = _iso(self._now() + RUN_LIMIT)
        new_row = dict(runs=json.dumps(runs), lostUntil=lost)
        return [self.l._new("keyruns:" + purpose, **new_row) if row is None else self.l._upd(row, **new_row)]

    def _held_by_runs(self, purpose, version):
        """Runs that loaded this version and have not said that they are over. One that never will is over when Azure has ended it."""
        row, runs = self._runs(purpose)
        if row is not None and row["lostUntil"] and self._now() < _utc(row["lostUntil"]):
            return ["unknown"]
        return [u for u, r in runs.items() if r["version"] == version and self._now() - _utc(r["at"]) <= RUN_LIMIT]

    def end_use(self, caller, *, use_ids):
        """These runs hold no key any more. Said again, it changes nothing."""
        self.l._role(caller, *set(_USER.values()))
        _need(type(use_ids) is list and 1 <= len(use_ids) <= 10 and all(type(u) is str and ID_RE.fullmatch(u) for u in use_ids))
        acct, ops = self.l._begin(), []
        for p in PURPOSES:
            mine = [u for u, r in self._runs(p)[1].items() if u in use_ids and r["byOid"] == caller.oid] if _USER[p] == caller.role else []
            ops += self._run_ops(p, over=mine) if mine else []
        if ops:
            self.l._finish(acct, ops)
        return {"ended": True}

    def stamp(self, caller, claim):
        """For the ledger's own evidence rows, in the same write: which key, version and use the run that publishes them has loaded.
        The claim belongs to one run alone, and that run was written down with it."""
        uses = {p: {"use": u, "version": r["version"], "keyIdFp": r["keyIdFp"], "execution": r["execution"]} for p in _ONE_RUN
                for u, r in self._runs(p)[1].items() if r["claim"] == str(int(claim)) and r["byOid"] == caller.oid}
        return {"keyUses": _canon_json(uses)} if uses else {}

    def record_archive(self, caller, *, use_id, bind_id, blob_key, blob_etag, size_bytes, sha256):
        """The ledger's own record of a saved clip, together with the key that fetched it: this run's use, version and fingerprint."""
        self.l._role(caller, ROLE_ADOPT_LONG)
        run = self._runs("clip")[1].get(_match(ID_RE, use_id))
        _need(run is not None and run["byOid"] == caller.oid, "key_version_changed")
        return self.l.record_archive(caller, bind_id=bind_id, blob_key=blob_key, blob_etag=blob_etag, size_bytes=size_bytes, sha256_hex=sha256, key_use={"keyUse": use_id, "keyVersion": run["version"], "keyIdFp": run["keyIdFp"], "keyExecution": run["execution"]})

    def _evidence(self, acct, use, item):
        """The ledger's own row that shows what this run did, or "". Never the job's word alone."""
        after = _utc(use["at"])
        if use["purpose"] == "clip":
            row = self.l._get("archive:" + item) if type(item) is str and 0 < len(item) <= 200 else None
            mine = {"keyUse": use["RowKey"][7:], "keyVersion": use["version"], "keyIdFp": use["keyIdFp"], "keyExecution": use["execution"]}
            return row["RowKey"] if row is not None and _utc(row["committedAt"]) >= after and {k: row.get(k) for k in mine} == mine else ""
        epoch, gen = int(acct.get("collectorEpoch", 0)), int(acct.get("lastObsGeneration", 0))
        if (str(acct.get("collectorClaim", "0")), epoch) != (use["claim"], int(use["epoch"])):
            return ""                                    # another run has taken over since this one loaded the key
        mine = {"use": use["RowKey"][7:], "version": use["version"], "keyIdFp": use["keyIdFp"], "execution": use["execution"]}
        tick = self._whole_run(acct, epoch, gen, use["purpose"], mine)                                       # written by this very use
        whole = tick is not None and tick.get("claim") == str(acct.get("collectorClaim", "0")) and bool(tick.get("committedAt")) and _utc(tick["committedAt"]) >= after
        return tick["RowKey"] if whole else ""

    def _whole_run(self, acct, epoch, gen, purpose, mine):
        """The last row of one run of the balance reader that read everything with this key, or None. The request list counts as read by
        the run's own list, or by the lasting record's receipt of that run (R246), which is written only after a whole read."""
        tick, obs = self.l._get(f"ev:tick:d-{epoch}-g{gen}"), self.l._get(f"ev:obs:e{epoch:010d}-g{gen:012d}")
        if None in (tick, obs) or obs.get("ok") is not True or tick.get("tagsRead") is not True or (tick.get("accountFp"), tick.get("env")) != (self.l.account, self.l.env):
            return None
        rec, receipt = self.l._get(f"ev:recon:r-{epoch}-g{gen}"), getattr(self.l, "_receipt", None)
        rows = [tick, obs, rec] if rec is not None and rec.get("readStatus") == "read" else [tick, obs]
        if len(rows) == 2 and (receipt is None or not tick.get("claim") or (receipt(acct, obs, epoch, gen) or {}).get("claim") != tick["claim"]):
            return None                                      # a claim belongs to one run alone, so the receipt is this run's own
        used = [json.loads(r.get("keyUses") or "{}").get(purpose) or {} for r in rows]
        return tick if all({k: u.get(k) for k in mine} == mine for u in used) else None

    def _promote(self, slot):
        return self._put(slot, active=self._part(slot, "candidate"), candidate=None, retiring=self._part(slot, "active"), failed=0, proofId="")

    def record_proof(self, caller, *, use_id, worked, item=None):
        """What became of the one proof run ``use_id``. Said again, it gives the same answer and counts nothing twice. ``worked``
        without the ledger's own rows for it proves nothing and is no failure either. A proven key is in use from here on, also
        while a video is being built; the old one is only switched off later (``read_switch_off``)."""
        _need(type(worked) is bool)
        acct = self.l._begin()
        use = self.l._get("keyuse:" + _match(ID_RE, use_id))
        _need(use is not None, "key_version_changed")
        self.l._role(caller, _USER[use["purpose"]])
        _need(use["byOid"] == caller.oid, "role_denied")
        if use["state"] != "open":
            return {"state": use["state"]}
        purpose, version = use["purpose"], use["version"]
        slot = self._slot(purpose)
        cand = self._part(slot, "candidate")
        _need(cand is not None and (cand["version"], cand["keyIdFp"]) == (version, use["keyIdFp"]) and slot.get("proofId") == use_id, "key_version_changed")
        shown = self._evidence(acct, use, item) if worked and cand.get("itself") is not True else ""
        failed = int(slot.get("failed", 0)) + (0 if worked else 1)
        state = "active" if shown else "discarded" if failed >= MAX_FAILED else "candidate"
        slot_op = (self._promote(slot) if shown else self._put(slot, candidate=None, retiring=cand, failed=0, proofId="") if state == "discarded"
                   else self._put(slot, failed=failed, proofId=""))
        self.l._finish(acct, [slot_op, self.l._upd(use, state=state, evidence=shown, endedAt=_iso(self._now())),
                              self.l._audit("keyProven" if shown else "keyDiscarded" if state == "discarded" else "keyProofFailed" if not worked else "keyProofOpenStill",
                                            caller, purpose=purpose, version=version, use=use_id, evidence=shown)],
                       **({} if state == "candidate" else {"keyFence": self._fence_after(acct, purpose)}))
        return {"state": state}

    def _paid_shot(self, att, part):
        """The saved clip of this attempt, if Fal took it with exactly this key, it is saved, and the charge of that very request is there."""
        if (att.get("vaultVersion"), att.get("keyIdFp"), att["state"]) != (part["version"], part["keyIdFp"], SUBMITTED):
            return None
        item, bind, clip = (self.l._get(k + att["item"]) for k in ("", "bind:", "archive:"))
        good = (item is not None and item.get("lane") == "long-video" and item["state"] == FINAL and item.get("conflict") is not True
                and bind is not None and bind["attemptId"] == att["RowKey"] and int(json.loads(item.get("debits") or "{}").get(bind["requestId"], 0)) > 0
                and (clip or {}).get("bindId") == bind["bindId"])
        return clip if good else None

    def prove_render(self, caller):
        """The first finished paid shot with the new key: Fal took it, the clip is saved, the charge is matched. Worked out
        from the ledger's own rows. Each send writes down the activation, the version and the key it used (``bind_sends``); only a
        shot that names exactly this one counts."""
        self.l._role(caller, ROLE_ADOPT_LONG)
        acct = self.l._begin()
        slot = self._slot("render")
        cand, act = self._part(slot, "candidate"), self.l._activation(acct)
        if cand is None or act is None or (act["vaultVersion"], act["keyIdFp"]) != (cand["version"], cand["keyIdFp"]):
            return {"state": "waiting"}
        for att in self.l._rows("attempt:"):
            if att.get("activationId") != acct["activationId"] or not self._paid_shot(att, cand):
                continue
            item = self.l._get(att["item"])
            self.l._finish(acct, [self._promote(slot), self.l._audit("keyProven", caller, purpose="render", version=cand["version"],
                                                                     item=item["RowKey"], attempt=att["RowKey"])], keyFence=self._fence_after(acct, "render"))
            return {"state": "active"}
        return {"state": "waiting"}

    def read_worked(self, caller, *, purpose):
        """For the rollout and for R258: does the job that asks really use this key, and when did the key last really work? Only from the
        ledger's own rows: billing and requests from the last whole run (of the newest ten), the clip key from a saved clip, the render key from a shot that
        Fal took, that was saved and billed. None: no such row, so it is not known."""
        _purpose(purpose)
        self.l._role(caller, _USER[purpose])
        acct, slot = self.l._begin(), self._slot(purpose)
        _need(slot is not None, "keys_not_started")
        part = self._in_use(purpose, slot, self.l._activation(acct))
        mine = {"version": part["version"], "keyIdFp": part["keyIdFp"]}
        if purpose in _ONE_RUN:
            epoch, gen = int(acct.get("collectorEpoch", 0)), int(acct.get("lastObsGeneration", 0))
            runs = (self._whole_run(acct, epoch, g, purpose, mine) for g in range(gen, max(0, gen - _LOOK_BACK), -1))
            at = [t["committedAt"] for t in [next((r for r in runs if r is not None), None)] if t]
        elif purpose == "clip":
            at = [r["committedAt"] for r in self.l._rows("archive:") if (r.get("keyVersion"), r.get("keyIdFp")) == (part["version"], part["keyIdFp"])]
        else:
            at = [c["committedAt"] for c in (self._paid_shot(a, part) for a in self.l._rows("attempt:")) if c]
        return {"version": part["version"], "confirmed": self._confirmed(slot, part) and slot.get("seenBy") == caller.oid,
                "execution": slot.get("seenExecution") or None, "workedAt": max(at, key=_utc) if at else None}

    def read_stop_state(self, caller):
        """For R258: is everything stopped, is nothing open, and is it still the same stop as at the last look?"""
        self.l._role(caller, ROLE_COLLECT)
        acct = self.l._begin()
        return {"asOf": _iso(self._now()), "admissionStopped": acct.get("admissionStopped") is True, "dispatchStopped": acct.get("dispatchStopped") is True,
                "stopVersion": int(acct.get("stopVersion", 0)), "planOpen": self.l._fence(acct) is not None, "idle": self.l._idle(acct), "keyFence": acct.get("keyFence") or ""}

    def _discardable(self, caller, purpose, version):
        self.l._role(caller, ROLE_API)
        _purpose(purpose), _match(VERSION_RE, version)
        acct = self.l._begin()
        slot = self._slot(purpose)
        cand, act = self._part(slot, "candidate"), self.l._activation(acct)
        _need(cand is not None and cand["version"] == version, "key_version_changed")
        _need(self.l._idle(acct), "not_idle")
        _need(not (purpose == "render" and act is not None and act.get("state") == "active" and act["vaultVersion"] == version),
              "key_in_use")
        return acct, slot, cand

    def read_discard_preview(self, caller, *, purpose, version):
        self._discardable(caller, purpose, version)
        values = {"purpose": purpose, "version": version}
        return {"values": values, "confirm": confirm_hash("keyDiscard", self.l.account, self.l.env, ["keyslot:" + purpose], values)}

    def discard(self, caller, token, *, purpose, version, sign_in):
        """Studio's "Discard" for a saved key that is not in use: it is to be switched off and the present one stays. ADMIN's own
        confirmation and a new sign-in, as for a save. A render key that was already activated is in use, and is not discarded here."""
        acct, slot, cand = self._discardable(caller, purpose, version)
        uti = self._owner_once(caller, token, "keyDiscard", ["keyslot:" + purpose], {"purpose": purpose, "version": version})
        once = self._fresh_once(token, sign_in, started_at=None, used="keyDiscard")
        self.l._finish(acct, uti + once + [self._put(slot, candidate=None, retiring=cand, failed=0, proofId=""),
                                           self.l._audit("keyDiscarded", caller, purpose=purpose, version=version, uti=token.uti)],
                       keyFence=self._fence_after(acct, purpose))
        return {"state": "discarded"}

    def read_switch_off(self, caller):
        """For the key service: versions that are to be switched off. Only one that a proven key replaced, or a discarded
        candidate, ever gets here, only while nothing is built, and only when no run that loaded it is left. None can be added: a run
        is written down only with the version that is in use at that moment. The balance reader
        may look too, so that it can ask the service to do it."""
        self.l._role(caller, ROLE_KEYS, ROLE_COLLECT)
        if not self.l._idle(self.l._begin()):
            return {"versions": []}
        out = []
        for p in PURPOSES:
            slot = self._slot(p)
            old = self._part(slot, "retiring")
            if old is not None and not self._held_by_runs(p, old["version"]):
                in_use = {(self._part(slot, n) or {}).get("version") for n in ("active", "candidate")}
                _need(old["version"] not in in_use, "key_version_changed")
                out.append({"purpose": p, "entry": ENTRIES[p], "version": old["version"]})
        return {"versions": out}

    def begin_switch_off(self, caller, *, purpose, version):
        """Right before the vault is asked. From here Resume is refused until the vault's own answer is written down, however often
        it has to be asked. Nothing is built, and the job of this key has already loaded the version that is in use now."""
        self.l._role(caller, ROLE_KEYS)
        _purpose(purpose), _match(VERSION_RE, version)
        acct = self.l._begin()
        slot = self._slot(purpose)
        _need({"purpose": purpose, "entry": ENTRIES[purpose], "version": version} in self.read_switch_off(caller)["versions"], "key_version_changed")
        active, last = self._part(slot, "active"), self._part(slot, "retiring")
        # a discarded key was used by nothing. A replaced one may go only when its successor was really loaded
        _need(last["at"] >= active["at"] or purpose == "render" or slot.get("seenVersion") == active["version"], "key_version_changed")
        if slot.get("switchingOff") != version:
            self.l._finish(acct, [self._put(slot, switchingOff=version), self.l._audit("keySwitchingOff", caller, purpose=purpose, version=version)],
                           keyFence="write" if self._open_write(acct) is not None else "retire")
        return {"go": True}

    def record_switched(self, caller, *, purpose, version):
        self.l._role(caller, ROLE_KEYS)
        _purpose(purpose), _match(VERSION_RE, version)
        acct = self.l._begin()
        slot = self._slot(purpose)
        old = self._part(slot, "retiring")
        if slot is not None and old is None and slot.get("lastOff") == version:
            return {"off": True}
        _need(old is not None and old["version"] == version and slot.get("switchingOff") == version, "key_version_changed")
        self.l._finish(acct, [self._put(slot, retiring=None, switchingOff="", lastOff=version, lastOffAt=_iso(self._now()), lastOffFp=old["keyIdFp"]),
                              self.l._audit("keySwitchedOff", caller, purpose=purpose, version=version)],
                       keyFence=self._fence_after(acct, purpose, self._part(slot, "candidate"), off_over=True))
        return {"off": True}

    def read_keys_end(self):
        """For today's 14-day warning: the first end among the three read keys in use, in Fal or in the vault. "" if not known."""
        slots = [self._part(self._slot(p), "active") for p in ("billing", "requests", "clip")]
        return min((self._usable_until(x) for x in slots), key=_utc) if all(slots) else ""

    # ------------------------------------------------------------------ R212, R244: what Studio shows
    def _program(self, act):
        """R244: which program and identity the render key is activated for, and whether its approved rules are in force."""
        if act is None or act.get("state") != "active":
            return None
        try:
            in_force = bool(self.l._activated_endpoints(act))
        except LedgerRefused:
            in_force = False
        run = json.loads(act["deployment"])
        return {"image": run["imageDigest"], "identity": run["clientId"], "rulesInForce": in_force}

    def read_status(self, caller):
        """Every key by purpose, from the ledger alone. Never a key, never a fingerprint. The dates are those of the key
        IN USE, so the warning follows a replacement: Fal's, and the earlier of Fal's and the vault's."""
        self.l._role(caller, ROLE_API)
        acct, now, keys = self.l._begin(), self._now(), []
        act, latest = self.l._activation(acct), self.l._get("keycheck:" + acct["keyCheckId"]) if acct.get("keyCheckId") else None
        may_return = self.may_return(acct, act)
        for p in PURPOSES:
            slot = self._slot(p)
            if slot is None:
                return {"started": False, "keys": [], "idle": None, "sendingStopped": None, "endsFirst": None, "unclear": None}
            active, cand = self._part(slot, "active"), self._part(slot, "candidate")
            used = self._in_use(p, slot, act)
            new_in_use = cand is not None and used["version"] == cand["version"]
            left = _utc(self._usable_until(used)) - now
            hist = self.l._get(f"keyhist:{p}:{int(slot['count']):06d}") if int(slot.get("count", 0)) else None
            # an activation says what may be used, not that it is: only a run that loaded the key in the last 24 hours says that
            seen = self._seen(slot, used["version"])
            state = ((("proving" if seen else "activated") if new_in_use else "waiting_for_activation" if p == "render" else "waiting_for_first_run") if cand else
                     "wrong_key" if slot.get("wrongVersion") == used["version"] else "not_confirmed" if used.get("no") else "can_return" if p == "render" and may_return else "ended" if left <= timedelta(0) else "in_use" if self._confirmed(slot, used) else "recorded")
            keys.append({"purpose": p, "version": used["version"], "program": self._program(act) if p == "render" else None, "expiresAt": used["expiresAt"], "usableUntil": self._usable_until(used), "daysLeft": max(left.days, 0), "warn": left <= WARN,
                         "state": state, "seenAt": seen, "checksItself": p == "billing" and self._billing_gone(), "refusedWhy": slot.get("refusedWhy") or None,
                         "failedRuns": int(slot.get("failed", 0)), "oldStillOn": slot.get("retiring") not in (None, ""),
                         "candidateVersion": cand["version"] if cand and not new_in_use else None,
                         "endOldInFalSince": slot.get("lastOffAt") or None,        # the reminder: ADMIN ends the old key in Fal
                         "replacedAt": hist["savedAt"] if hist else None, "savedBy": self._shown(hist["byOid"]) if hist else None,
                         "checkedAt": latest.get("checkedAt") if latest is not None and latest["purpose"] == p
                         and latest["state"] == "passed" and latest["recheck"] is True else None})
        return {"started": True, "keys": keys, "idle": self.l._idle(acct),
                "sendingStopped": acct.get("dispatchStopped") is True and acct.get("admissionStopped") is True,
                "endsFirst": min((k["usableUntil"] for k in keys), key=_utc), "unclear": self._shown_write(acct)}

    def _shown(self, oid):
        """Who saved it, without naming a person: the role, and the end of the account's ID."""
        return f"{'ADMIN' if oid in self.l.owner_oids else 'unknown'} ({oid[-4:]})"

    def _shown_write(self, acct):
        row = self._open_write(acct)
        return None if row is None else {"purpose": row["purpose"], "since": row["usedAt"], "looks": int(row.get("looks") or 0),
                                         "mayEnd": self._may_close(row)}


# The writer's names for the methods above; roles, arguments and answers are in ledger_key_names.
METHODS = {
    "key_start": "start", "key_check_open": "open_check", "key_permit_issue": "issue_permit", "key_discard": "discard", "key_check_first": "check_first", "key_switch_off_begin": "begin_switch_off", "record_key_refused": "record_refused", "record_key_self": "record_self",
    "record_key_check": "record_check", "use_key_permit": "use_permit", "record_key_saved": "record_saved",
    "record_key_unclear": "record_unclear", "record_key_switched": "record_switched", "settle_key_save": "settle_unclear",
    "record_key_proof": "record_proof", "prove_render_key": "prove_render", "key_start_values": "read_start_preview", "key_status": "read_status", "key_check": "read_check",
    "key_permit_values": "read_permit_preview", "key_discard_values": "read_discard_preview", "key_close_values": "read_close_preview",
    "key_close": "close_unclear", "key_use_begin": "begin_use", "key_use_end": "end_use", "key_record_archive": "record_archive", "key_notices": "read_notices", "record_key_notice": "record_notice", "key_open_check": "read_open_check", "key_permit": "read_permit",
    "key_switch_off": "read_switch_off", "key_unclear": "read_unclear", "key_version": "read_version", "key_worked": "read_worked", "key_stop_state": "read_stop_state"}
