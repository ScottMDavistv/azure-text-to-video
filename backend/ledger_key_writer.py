"""R206 to R212: the ledger writer's answers for key versions. Attached only when the writer's own switch
``LEDGER_KEY_VERSIONS`` is "1"; without it every name here is unknown to the writer, exactly as in 5.4.4.

The same rules as for the writer's other commands, with the writer's own functions: an app token with exactly one role, this
ledger's account and environment, strict arguments, ADMIN's token where it is needed, fixed refusals, nothing echoed."""
import r184_observability as diag
from azure.core.exceptions import AzureError
from fal_capacity_ledger import LedgerAmbiguous, LedgerConflict, LedgerRefused
from fastapi import Request

import ledger_wire_schema as wire
from ledger_key_names import KEY_COMMANDS, KEY_READS, NEEDS_NEW_SIGN_IN
from ledger_key_versions import METHODS, KeyVersions

SWITCH = "LEDGER_KEY_VERSIONS"


def switched_on(env):
    """Half set is not off: any other value than the two known ones stops the start."""
    value = env.get(SWITCH, "0")
    if value not in ("0", "1"):
        raise RuntimeError(SWITCH + " must be 0 or 1")
    return value == "1"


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


def attach(app, ledger, cfg, jwks, *, svc, bearer, this_ledger, off_loop, reply):
    """Before the writer's general routes, so that only these exact names are answered here."""
    keys = KeyVersions(ledger)
    ledger.read_keys_end = keys.read_keys_end
    ledger._key_may_return = keys.may_return
    ledger._key_stamp = keys.stamp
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
                args = _arguments(svc._parse(raw), required, optional, svc.BadRequest)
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
