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
    record_proof    a job used exactly the candidate and it worked: it becomes ACTIVE       (the job of that key)
    record_switched the old version was switched off in the vault                           (key service)

Rows, all in the ledger's one partition, so that every step is one conditional write with the account row:
    keyslot:<purpose>   active, candidate, retiring: {version, keyIdFp, expiresAt, at}, and a counter
    keycheck:<id>, keypermit:<id>, keyhist:<purpose>:<n>, signin:<sign-in id>

Safe by construction:
- a version is never guessed: a missing slot or version is a refusal, and the job then does nothing;
- an unclear write is settled by looking for the permit's mark in the vault, never by writing again;
- the old version is switched off only after the proof, and only the version that the proven one replaced.
"""
from datetime import timedelta
import json
import re
import secrets
from hashlib import sha256
import hmac

from fal_capacity_ledger import (FINAL, ROLE_ADOPT_LONG, ROLE_API, ROLE_COLLECT, ROLE_DISPATCH, SHA256_RE,
                                 LedgerRefused, _canon_json, _iso, _utc, confirm_hash)
from sign_in_claims import NotFresh, check_fresh_sign_in
from ledger_key_names import ENTRIES, PERMIT_RE, PURPOSES, ROLE_KEYS, VERSION_RE

_SCOPE_ROLE = {"billing": "billing", "requests": "requests", "clip": "adopter"}
_USER = {"render": ROLE_DISPATCH["long-video"], "billing": ROLE_COLLECT, "requests": ROLE_COLLECT, "clip": ROLE_ADOPT_LONG}
_ONE_RUN = ("billing", "requests")                # both are used by one run, so only one of them may be new at a time

CHECK_LIFE = timedelta(minutes=10)                # from Fal's answer to the permit
CHECK_WAIT = timedelta(minutes=30)                # how long an unanswered check stays open
PERMIT_LIFE = timedelta(minutes=5)
SETTLE_AFTER = timedelta(minutes=10)              # an unclear write can still arrive for a while
RENDER_LIFE = timedelta(days=30)
MIN_LEFT = {"render": timedelta(days=1), "billing": timedelta(days=7), "requests": timedelta(days=7), "clip": timedelta(days=7)}
WARN = timedelta(days=14)
MAX_FAILED = 2
ID_RE = re.compile(r"[0-9a-f]{32}")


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
            self.l._new("keyslot:" + p, active=_canon_json({**versions[p], "at": now}), candidate="", retiring="", failed=0, count=0)
            for p in PURPOSES] + [self.l._audit("keyStart", caller, uti=token.uti)]
            + self.l._op_new(operation_id, "key_start", args, result))
        return result

    # ------------------------------------------------------------------ R209: the check, before anything is saved
    def open_check(self, caller, *, purpose, key_id_fp=None):
        """Only the fingerprint of the key's ID. Without one: the key that is in use now (R244). It changes no key, so it
        needs no new sign-in. One is open at a time."""
        self.l._role(caller, ROLE_API)
        _purpose(purpose)
        acct = self.l._begin()
        slot = self._slot(purpose)
        _need(slot is not None, "keys_not_started")
        key_id_fp = self._in_use(purpose, slot, self.l._activation(acct))["keyIdFp"] if key_id_fp is None else _fp(key_id_fp)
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
        self.l._finish(acct, [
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
                "permissions": eff.get("permissions"), "recheck": row["recheck"] is True}

    # ------------------------------------------------------------------ the permit: one save of exactly this key
    def _replaceable(self, acct, purpose):
        slot = self._slot(purpose)
        _need(slot is not None, "keys_not_started")
        _need(self.l._idle(acct), "not_idle")
        for p in (_ONE_RUN if purpose in _ONE_RUN else (purpose,)):
            other = self._slot(p)
            _need(not other.get("candidate"), "key_change_unfinished")
            _need(not other.get("retiring"), "key_change_unfinished")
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
        return {"checkId": check_id, "purpose": row["purpose"], "entry": ENTRIES[row["purpose"]], "keyIdFp": row["keyIdFp"],
                "expiresAt": json.loads(row["effective"])["expiresAt"], "replaces": self._part(slot, "active")["version"]}

    def issue_permit(self, caller, token, *, check_id, sign_in):
        """``sign_in``: the verified claims of ADMIN's own token (the service passes them, never the caller). The sign-in
        must be newer than Fal's answer, and one sign-in gives one permit. The permit's text is returned once and stored
        only as a digest."""
        acct = self.l._begin()
        values = self.permit_values(caller, check_id=check_id)
        uti = self._owner_once(caller, token, "keyPermit", ["keycheck:" + check_id], values)
        row = self.l._get("keycheck:" + check_id)
        try:
            fresh = check_fresh_sign_in(sign_in, owner_object_id=token.oid, started_at=_utc(row["checkedAt"]), now=self._now())
        except NotFresh as exc:
            _refuse(exc.code)
        _need(self.l._get("signin:" + fresh.sign_in_id) is None, "sign_in_used")
        self._replaceable(acct, values["purpose"])
        permit = secrets.token_hex(32)
        pid = sha256(permit.encode()).hexdigest()
        prior = self.l._get("keypermit:" + acct["keyPermitId"]) if acct.get("keyPermitId") else None
        ops = uti + [
            self.l._new("signin:" + fresh.sign_in_id, used="keyPermit", at=_iso(self._now())),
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
                ops.append(self.l._upd(act, state="revoked"))
        self.l._finish(acct, ops)
        # the vault's own date ends a day early, so that a job stops on our side first
        return {"state": "write", "reason": None, "entry": row["entry"], "mark": mark,
                "vaultExpiresAt": _iso(_utc(row["keyExpiresAt"]) - timedelta(days=1))}

    # ------------------------------------------------------------------ after the write
    def _candidate_ops(self, row, version, caller, command):
        slot = self._slot(row["purpose"])
        n = int(slot.get("count", 0)) + 1
        new = {"version": version, "keyIdFp": row["keyIdFp"], "expiresAt": row["keyExpiresAt"], "at": _iso(self._now())}
        return [self.l._upd(row, state="done", version=version),
                self._put(slot, candidate=new, failed=0, count=n, proven=False),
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
        self.l._finish(acct, self._candidate_ops(row, version, caller, "keySaved"))
        return {"saved": True}

    def record_unclear(self, caller, *, permit, refused=False):
        """``refused``: the vault said no, so nothing was written. Otherwise nobody knows yet: nothing is written again,
        and the job that reads this entry looks for the permit's mark (``read_unclear``, ``settle_unclear``)."""
        self.l._role(caller, ROLE_KEYS)
        _need(type(refused) is bool)
        acct = self.l._begin()
        _, row = self._permit(acct, permit, "used", "unclear")
        if row["state"] == "unclear":
            return {"state": "unclear"}
        state = "refused" if refused else "unclear"
        self.l._finish(acct, [self.l._upd(row, state=state, reason="vault_refused" if refused else ""),
                              self.l._audit("keySaveUnclear", caller, purpose=row["purpose"], refused=refused)])
        return {"state": state}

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
        return None if row is None else {"purpose": row["purpose"], "entry": row["entry"], "mark": row["mark"]}

    def settle_unclear(self, caller, *, mark, versions):
        """What the job found in the vault's list: the versions that carry the mark. One: that was the write. None: nothing
        was written. More than one is never expected, and stays held for ADMIN."""
        self.l._role(caller, *set(_USER.values()))
        _match(ID_RE, mark)
        _need(type(versions) is list and len(versions) <= 20 and all(type(v) is str and VERSION_RE.fullmatch(v) for v in versions))
        acct = self.l._begin()
        row = self._unclear(acct, caller)
        _need(row is not None and row["mark"] == mark, "key_permit_stale")
        _need(len(versions) <= 1, "key_save_held")
        if versions:
            self.l._finish(acct, self._candidate_ops(row, versions[0], caller, "keySaveFound"))
            return {"state": "saved"}
        self.l._finish(acct, [self.l._upd(row, state="refused", reason="not_written"),
                              self.l._audit("keySaveAbsent", caller, purpose=row["purpose"])])
        return {"state": "not_saved"}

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
        _need(got is not None, "key_version_missing")
        return {"entry": ENTRIES[purpose], "version": got["version"], "keyIdFp": got["keyIdFp"],
                "proven": use == "proof" and slot.get("proven") is True}

    # ------------------------------------------------------------------ R211: the proof, then the old version goes
    def _promote(self, slot):
        return self._put(slot, active=self._part(slot, "candidate"), candidate=None, retiring=self._part(slot, "active"), failed=0, proven=False)

    def record_proof(self, caller, *, purpose, version, worked):
        """Billing, requests: one complete run of the balance reader. Clip: the first clip it saved. The render key is not
        proven by a job's word: ``prove_render``."""
        _need(purpose in ("billing", "requests", "clip"))
        self.l._role(caller, _USER[purpose])
        _match(VERSION_RE, version)
        _need(type(worked) is bool)
        acct = self.l._begin()
        slot = self._slot(purpose)
        cand = self._part(slot, "candidate")
        if slot is not None and cand is None and worked and (self._part(slot, "active") or {}).get("version") == version:
            return {"state": "active"}                                       # said twice
        _need(cand is not None and cand["version"] == version, "key_version_changed")
        if worked:
            if not self.l._idle(acct):                                       # kept; taken in when nothing is built
                if slot.get("proven") is not True:
                    self.l._finish(acct, [self._put(slot, proven=True), self.l._audit("keyWorked", caller, purpose=purpose, version=version)])
                return {"state": "proven"}
            self.l._finish(acct, [self._promote(slot), self.l._audit("keyProven", caller, purpose=purpose, version=version)])
            return {"state": "active"}
        if slot.get("proven") is True:                                       # it has worked; a later fault is not the key's
            return {"state": "proven"}
        failed = int(slot.get("failed", 0)) + 1
        if failed < MAX_FAILED:
            self.l._finish(acct, [self._put(slot, failed=failed), self.l._audit("keyProofFailed", caller, purpose=purpose, failed=failed)])
            return {"state": "candidate"}
        self.l._finish(acct, [self._put(slot, candidate=None, retiring=cand, failed=0, proven=False),
                              self.l._audit("keyDiscarded", caller, purpose=purpose, version=version)])
        return {"state": "discarded"}

    def prove_render(self, caller):
        """The first finished paid shot with the new key: Fal took it, the clip is saved, the charge is matched. Worked out
        from the ledger's own rows. Every send after the candidate was saved used it, because the old activation ended
        before the write and a send is bound to the activation."""
        self.l._role(caller, ROLE_ADOPT_LONG)
        acct = self.l._begin()
        slot = self._slot("render")
        cand, act = self._part(slot, "candidate"), self.l._activation(acct)
        if cand is None or act is None or (act["vaultVersion"], act["keyIdFp"]) != (cand["version"], cand["keyIdFp"]):
            return {"state": "waiting"}
        for att in self.l._rows("attempt:"):
            if not att.get("sendingAt") or _utc(att["sendingAt"]) <= _utc(cand["at"]):
                continue
            item = self.l._get(att["item"])
            if (item is None or item.get("lane") != "long-video" or item["state"] != FINAL or item.get("conflict") is True
                    or not any(int(d) > 0 for d in json.loads(item.get("debits") or "{}").values())
                    or self.l._get("archive:" + item["RowKey"]) is None or self.l._get("bind:" + item["RowKey"]) is None):
                continue
            self.l._finish(acct, [self._promote(slot), self.l._audit("keyProven", caller, purpose="render", version=cand["version"],
                                                                     item=item["RowKey"])])
            return {"state": "active"}
        return {"state": "waiting"}

    def discard(self, caller, *, purpose, version):
        """Studio's "Discard" for a saved key that is not in use: it is switched off and the present one stays. A render key
        that was already activated is in use, and is not discarded here."""
        self.l._role(caller, ROLE_API)
        _purpose(purpose), _match(VERSION_RE, version)
        acct = self.l._begin()
        slot = self._slot(purpose)
        cand, act = self._part(slot, "candidate"), self.l._activation(acct)
        _need(cand is not None and cand["version"] == version, "key_version_changed")
        _need(self.l._idle(acct), "not_idle")
        _need(not (purpose == "render" and act is not None and act.get("state") == "active" and act["vaultVersion"] == version),
              "key_in_use")
        self.l._finish(acct, [self._put(slot, candidate=None, retiring=cand, failed=0, proven=False),
                              self.l._audit("keyDiscarded", caller, purpose=purpose, version=version)])
        return {"state": "discarded"}

    def read_switch_off(self, caller):
        """For the key service: versions that are to be switched off. Only one that a proven key replaced, or a discarded
        candidate, ever gets here. The balance reader may look too, so that it can ask the service to do it."""
        self.l._role(caller, ROLE_KEYS, ROLE_COLLECT)
        out = []
        for p in PURPOSES:
            slot = self._slot(p)
            old = self._part(slot, "retiring")
            if old is not None:
                in_use = {(self._part(slot, n) or {}).get("version") for n in ("active", "candidate")}
                _need(old["version"] not in in_use, "key_version_changed")
                out.append({"purpose": p, "entry": ENTRIES[p], "version": old["version"]})
        return {"versions": out}

    def record_switched(self, caller, *, purpose, version):
        self.l._role(caller, ROLE_KEYS)
        _purpose(purpose), _match(VERSION_RE, version)
        acct = self.l._begin()
        slot = self._slot(purpose)
        old = self._part(slot, "retiring")
        if slot is not None and old is None and slot.get("lastOff") == version:
            return {"off": True}
        _need(old is not None and old["version"] == version, "key_version_changed")
        self.l._finish(acct, [self._put(slot, retiring=None, lastOff=version, lastOffAt=_iso(self._now()), lastOffFp=old["keyIdFp"]),
                              self.l._audit("keySwitchedOff", caller, purpose=purpose, version=version)])
        return {"off": True}

    def read_keys_end(self):
        """For today's 14-day warning: the first end, in Fal, among the three read keys in use. "" if not known."""
        slots = [self._part(self._slot(p), "active") for p in ("billing", "requests", "clip")]
        return min((x["expiresAt"] for x in slots), key=_utc) if all(slots) else ""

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
        """Every key by purpose, from the ledger alone. Never a key, never a fingerprint. The end date is Fal's, of the key
        IN USE, so the warning follows a replacement. Vault dates are never used for it."""
        self.l._role(caller, ROLE_API)
        acct, now, keys = self.l._begin(), self._now(), []
        act, latest = self.l._activation(acct), self.l._get("keycheck:" + acct["keyCheckId"]) if acct.get("keyCheckId") else None
        for p in PURPOSES:
            slot = self._slot(p)
            if slot is None:
                return {"started": False, "keys": [], "idle": None, "sendingStopped": None, "endsFirst": None}
            active, cand = self._part(slot, "active"), self._part(slot, "candidate")
            used = self._in_use(p, slot, act)
            new_in_use = cand is not None and used["version"] == cand["version"]
            left = _utc(used["expiresAt"]) - now
            hist = self.l._get(f"keyhist:{p}:{int(slot['count']):06d}") if int(slot.get("count", 0)) else None
            keys.append({"purpose": p, "version": used["version"], "program": self._program(act) if p == "render" else None, "expiresAt": used["expiresAt"], "daysLeft": max(left.days, 0), "warn": left <= WARN,
                         "state": ("proving" if new_in_use else "waiting_for_activation" if p == "render" else "waiting_for_first_run") if cand else "in_use",
                         "failedRuns": int(slot.get("failed", 0)), "oldStillOn": slot.get("retiring") not in (None, ""),
                         "candidateVersion": cand["version"] if cand and not new_in_use else None,
                         "endOldInFalSince": slot.get("lastOffAt") or None,        # the reminder: ADMIN ends the old key in Fal
                         "replacedAt": hist["savedAt"] if hist else None, "byOwner": hist is not None,
                         "checkedAt": latest.get("checkedAt") if latest is not None and latest["purpose"] == p
                         and latest["state"] == "passed" and latest["recheck"] is True else None})
        return {"started": True, "keys": keys, "idle": self.l._idle(acct),
                "sendingStopped": acct.get("dispatchStopped") is True and acct.get("admissionStopped") is True,
                "endsFirst": min(k["expiresAt"] for k in keys)}


# The writer's names for the methods above; roles, arguments and answers are in ledger_key_names.
METHODS = {
    "key_start": "start", "key_check_open": "open_check", "key_permit_issue": "issue_permit", "key_discard": "discard",
    "record_key_check": "record_check", "use_key_permit": "use_permit", "record_key_saved": "record_saved",
    "record_key_unclear": "record_unclear", "record_key_switched": "record_switched", "settle_key_save": "settle_unclear",
    "record_key_proof": "record_proof", "prove_render_key": "prove_render", "key_start_values": "read_start_preview", "key_status": "read_status", "key_check": "read_check",
    "key_permit_values": "read_permit_preview", "key_open_check": "read_open_check", "key_permit": "read_permit",
    "key_switch_off": "read_switch_off", "key_unclear": "read_unclear", "key_version": "read_version"}
