"""R208, R259: the API's side of ADMIN's new sign-in: the request's own token, checked as every project token is, and then
for the sign-in itself. What counts as a new sign-in with a second factor is decided in sign_in_claims, which the ledger
writer uses as well. ``proven`` is the shape agreed with the 5.5 working chat."""
import jwt

from sign_in_claims import (CLOCK_SKEW, MAX_AGE, START_LIFETIME, FreshSignIn, NotFresh, _id,  # noqa: F401
                            check_fresh_sign_in)

STUDIO_CLIENT = "6d5e9e96-8be6-445c-9176-3b67d020612c"  # Studio's public client ID, as the gateway pins it


def verify_fresh_sign_in(token, *, owner_object_id, started_at, client_id=STUDIO_CLIENT, now=None,
                         jwks_client_factory=None):
    """For the API's own audience: the whole check of a project token first (signature, issuer, tenant, audience, scope,
    Studio as the client), then the sign-in itself. Raises the errors of project_oidc, or NotFresh."""
    from project_oidc import verify_entra_access_claims
    if _id(client_id) is None:
        raise NotFresh("sign_in_not_configured")
    verify_entra_access_claims(token, jwks_client_factory=jwks_client_factory, expected_client_id=client_id)
    # The same string was verified in the line above; this only reads the claims that function does not return.
    claims = jwt.decode(token, options={"verify_signature": False})
    return check_fresh_sign_in(claims, owner_object_id=owner_object_id, started_at=started_at, now=now)


def proven_sign_in(project_id, headers, *, started_at=None, now=None, jwks_client_factory=None):
    """(the project owner's user ID in the API, the FreshSignIn) for the request's own bearer token, or NotFresh.
    Studio sends the token of the new sign-in as the ordinary ``Authorization`` header, so the gateway needs no new
    header. To allow one action for one sign-in, save ``sign_in_id`` create-only with the action."""
    from fastapi import HTTPException
    import long_video_routes as lv
    values = headers.getlist("authorization") if hasattr(headers, "getlist") else [headers.get("authorization")]
    if len(values) != 1 or type(values[0]) is not str or not values[0].startswith("Bearer "):
        raise NotFresh("sign_in_unreadable")
    seen = []
    try:
        with lv._ledger_tables() as (owners, _):
            user = lv._owner(str(project_id), values[0], table=owners, seen=seen)
        fresh = verify_fresh_sign_in(values[0][7:].strip(), owner_object_id=seen[0].entra_object_id, started_at=started_at,
                                     now=now, jwks_client_factory=jwks_client_factory)
    except NotFresh:
        raise
    except HTTPException as refused:
        code = {401: "sign_in_unreadable", 403: "sign_in_wrong_account"}.get(refused.status_code, "sign_in_unclear")
        raise NotFresh(code) from None
    except Exception:                       # keys away, storage away, a token that changed its mind: never a yes
        raise NotFresh("sign_in_unclear") from None
    return user, fresh


def proven(project_id, headers):
    """The shape agreed with the 5.5 working chat (R259): the owner's user ID, or NotFresh."""
    return proven_sign_in(project_id, headers)[0]
