# v4.3 Stage 3 registry scope evidence

Keep the existing 403 / DENIED contract unless the exact run plan explicitly
pins UNAUTHORIZED for an ACR wrong-identity row. In that one case the checker
requires the exact manifest request to return 401 / UNAUTHORIZED plus one
Bearer challenge with error=insufficient_scope, its service and token realm
bound to the same registry, and the exact repository pull scope. The original
private peer, identity, fixture and digest checks remain mandatory. Neither
token-exchange errors nor an outside-network 401 pass. Challenge parameters
are never used as destinations or copied to a receipt.

The last live failure retained only 401 / UNAUTHORIZED. It did not record the
challenge, so do not relabel that run, claim the production response matches
this contract, or change the approved plan on the basis of that receipt alone.
An explicit scope signature still needs confirmation from Azure before treating
the alternative contract as live acceptance evidence.

## Live focused diagnostic (2026-12-07)

The single named API manifest trace returned 401 / UNAUTHORIZED with one bound
insufficient_scope challenge, after two successful token requests. This
validates the API fixture response format, not the worker probe or any other
Stage 3 case. The next batch must reproduce the evidence on its own.
