"""R206 to R212: the ledger writer's answers for key versions. Attached only when the writer's own switch
``LEDGER_KEY_VERSIONS`` is "1"; without it every name here is unknown to the writer, exactly as in 5.4.4.

The same rules as for the writer's other commands, with the writer's own functions: an app token with exactly one role, this
ledger's account and environment, strict arguments, ADMIN's token where it is needed, fixed refusals, nothing echoed."""
import json
import re

import r184_observability as diag
from azure.core.exceptions import AzureError
from fal_capacity_ledger import LedgerAmbiguous, LedgerConflict, LedgerRefused
from fastapi import Request

import ledger_wire_schema as wire
from ledger_key_names import KEY_COMMANDS, KEY_READS, NEEDS_NEW_SIGN_IN, WITH_LANE
from ledger_key_versions import METHODS, KeyVersions

SWITCH = "LEDGER_KEY_VERSIONS"


def switched_on(env):
    """Half set is not off: any other value than the two known ones stops the start."""
    value = env.get(SWITCH, "0")
    if value not in ("0", "1"):
        raise RuntimeError(SWITCH + " must be 0 or 1")
    return value == "1"


_JOB = re.compile(r"/subscriptions/[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}/resourceGroups/[A-Za-z0-9._()-]{1,90}/providers/Microsoft\.App/jobs/[a-z][a-z0-9-]{0,30}[a-z0-9]")


def key_jobs(env):
    """``LEDGER_KEY_JOBS``: the full Azure names of the three approved jobs. Only their runs may use a key. Anything else stops the start."""
    try:
        jobs = json.loads(env.get("LEDGER_KEY_JOBS", ""))
    except ValueError:
        jobs = None
    if type(jobs) is not dict or set(jobs) != {"render", "reader", "clip"} or not all(type(j) is str and _JOB.fullmatch(j) for j in jobs.values()) \
            or len({j.lower() for j in jobs.values()}) != 3:
        raise RuntimeError("LEDGER_KEY_JOBS must name the three jobs")
    return jobs


def _arguments(body, required, optional, bad):
    types = {**required, **optional}
    if type(body) is not dict or not set(required) <= set(body) <= set(types):
        raise bad("arguments")
    for name, value in body.items():
        kind = "list[str]" if types[name] == "fresh_render" else types[name]
        if not wire.type_ok(kind, value) or (type(value) is str and len(value) > 200) or (type(value) is list and len(value) > 20):
            raise bad("arguments")
    return body


def _logged(name, call):
    """R249: one line for each command, in the writer's own words: what was saved, or why not. Never an argument or an answer."""
    replay = diag.REPLAYED.set(False)
    try:
        result = call()
        # a permit that met something unexpected, or a proof that is not there yet: not what was asked for
        declined = name in ("use_key_permit", "prove_render_key") and result["state"] in ("refused", "waiting")
        diag.emit("writer_command", command=name, reason=result.get("reason") if declined else None,
                  outcome="replayed" if diag.REPLAYED.get() else "declined" if declined else "committed")
        return result
    except LedgerConflict:
        diag.emit("writer_command", command=name, outcome="no_write", reason="concurrent_update", retryable=True)
        raise
    except LedgerRefused as exc:
        diag.emit("writer_command", command=name, outcome="no_write", reason=exc.code)
        raise
    except LedgerAmbiguous:
        diag.emit("writer_command", command=name, outcome="unknown", reason="outcome_unknown")
        raise
    except AzureError:
        diag.emit("writer_command", command=name, outcome="unavailable", reason="storage_unavailable")
        raise
    finally:
        diag.REPLAYED.reset(replay)


def attach(app, ledger, cfg, jwks, *, jobs, svc, bearer, this_ledger, off_loop, reply):
    """Before the writer's general routes, so that only these exact names are answered here."""
    keys = KeyVersions(ledger, jobs)
    ledger.read_keys_end = keys.read_keys_end
    ledger._key_may_return = keys.may_return
    ledger._key_stamp = keys.stamp
    ledger._key_sending = keys.sending
    ledger.bind_sends = True                       # from now on each send names the key it uses

    def add(path, name, roles, owner, required, optional):
        method = getattr(keys, METHODS[name])

        async def handle(request: Request):
            raw = await request.body()

            def run():
                caller = svc.app_caller(bearer(request), cfg, jwks)
                if caller.role not in roles:
                    raise svc.PermissionDenied("role")
                this_ledger(request)
                body = svc._parse(raw)
                if name in WITH_LANE:
                    lane = body.pop("execution_id", None) if type(body) is dict else None
                    if not (type(lane) is str and 1 <= len(lane) <= 64):
                        raise svc.BadRequest("execution_id")
                    caller.execution_id = lane
                args = _arguments(body, required, optional, svc.BadRequest)
                if not owner:
                    call = lambda: method(caller, **args)                                            # noqa: E731
                    return reply(200, {"result": _logged(name, call) if name in KEY_COMMANDS else call()})
                text = request.headers.get("x-ledger-owner-token")
                token = svc.owner_token(text, request.headers.get("x-ledger-confirm"), cfg, jwks)
                # the claims of that very token, which was just verified; never anything from the body
                more = {"sign_in": svc._decode(text, cfg, jwks)[0]} if name in NEEDS_NEW_SIGN_IN else {}
                return reply(200, {"result": _logged(name, lambda: method(caller, token, **args, **more))})
            return await off_loop("general", run)
        app.add_api_route(path + name, handle, methods=["POST"], name=name)

    for name, (roles, owner, required, optional, _) in KEY_COMMANDS.items():
        add("/v1/commands/", name, roles, owner, required, optional)
    for name, (roles, required, _, _) in KEY_READS.items():
        add("/v1/read/", name, roles, False, required, {})
