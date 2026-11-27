# SEC-01–03 offline identity candidate

Local dependency: independently reviewed Draft #95
9a11d7037515142871895532742849e8aa15b077, whose membership revocation and job
semantics are preserved. Protected main remains
1a4c25c93562572958d760abc0b26799c966cf52. No runner/workflow correction imported.

| Slice | Entry point | Evidence |
|---|---|---|
| SEC-01 | scripts/validate_dev_identity_alignment.py CONTEXT.json | test_identity_alignment.py: actual CLI, normal/-O, exact browser constants, GUID audience, delegated scope and origin mismatches |
| SEC-02 | project_oidc.verify_project_token via existing application routes | test_signing_key_cache.py and existing test_project_api_security.py: signature/claims, bounded fetch/cache, rotation/cooldown/expiry, dependency classification |
| SEC-03 | real FastAPI project create/queue/status/metadata/download endpoints | test_signed_project_http.py: signed RSA fixtures, real token/mapping/membership boundaries, cross-project/revocation/inactive/unknown denials without writes/send/media reads |

## Alignment without activation

The optional offline alignment CLI consumes an exact explicit snapshot, with keys
browser_tenant, server_tenant, spa_client, api_audience, delegated_scope,
redirect_origin, browser_origin, api_origin, allowed_api_origin. All empty means
UNCONFIGURED; partial values are rejected. Tenant and API values are compared to
the existing frontend source constants. SPA must be a distinct canonical GUID;
it is an input snapshot of VITE_ENTRA_SPA_CLIENT_ID, not registration inventory.
The expected server audience is a GUID and delegated scope is
api://GUID/access_as_user. Existing runtime support for configured api:// audience
is retained for compatibility; the alignment checker flags that legacy value.
No live token audience, permission/consent or SPA registration is proved.

Current frontend supports only localhost:5173 and its 127.0.0.1 alias, both using
the existing localhost redirect. Same-origin /projects proxy behavior is retained.
Cross-origin configuration is refused by this dev alignment checker pending real
origin/redirect/CORS review. No CORS widening or restriction on token azp/appid is
added. Inventory and owner policy are prerequisites to any app-caller restriction.
No config is automatically changed or fetched. Runtime remains default-disabled.

## Signing keys and error semantics

The default verifier now has one process-local configured-issuer cache, at most
32 RSA keys, 300-second validity, one refresh per 30 seconds, and serialized
refresh to prevent a request stampede. Unknown kids do not allocate negative-cache
entries. Rotation refreshes once cooldown permits; an unknown key during cooldown
is a 401 when a valid key set is available. Known cached keys are usable only until
their cache deadline. At expiry or unavailable key dependency the route returns
503, without accepting expired cached evidence. No signature, issuer, tenant,
audience, expiry, delegated-scope or active mapping check was removed.

Header algorithm, bounded kid and token size are checked before fetch. Trusted URL
comes only from existing exact single-tenant configuration, never token claims.
Direct HTTPS transport has a five-second deadline budget, bounded 64KiB response,
no proxy, redirects, retries or alternate endpoints. DNS/TLS are OS dependencies;
a socket deadline cannot impose a hard wall-clock bound on a stuck system DNS
resolver. No live DNS/network timing proof is claimed. Error text is fixed, no
raw token/response/key or arbitrary exception output is exposed.

401: invalid/unverifiable token or unknown key against a usable key set.
403: authentic identity missing delegated scope, unknown/inactive/invalid internal
mapping, or unauthorized project membership. 503: key dependency unavailable.
Existing Azure storage dependency handling remains unchanged. The explicit test
key-client injection seam remains; production uses the bounded default cache.

## What was not proved

Synthetic RSA keys are generated inside tests, never real credentials. HTTP tests
replace storage/queue/private-media transport only; they do not bypass signature,
claim, internal mapping or membership checks. Private media is a byte fixture,
not proof of Azure private networking. Revocation denies future requests only;
no claim about recalling already delivered bytes or interrupting an established
response. No live Entra tenant, registration, consent, R11 or deployment checks.
No SEC-04–06, settings, roles, reviewer dispatch, publication, installs or spending.
Later fal work awaits parent acknowledgement and was not started.
