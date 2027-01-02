"""Named intake scopes (Release 5.2): dependency-free, shared by the API and workers.

While intake is paused, STUDIO_INTAKE_SCOPES may name capabilities that are still
admitted; everything else stays refused. STUDIO_INTAKE_PAUSED=all is the hard
stop: it is "paused" to every existing check and also ignores every scope, so
every mutating API method (anything but GET, HEAD, OPTIONS) is refused except the
owner's long-video cancel (see Stop routes). It is not
a storage write freeze: audited Admin reads still record their access-audit row,
and running jobs and reconciliation are not stopped. Only the exact lower-case
"all" is the hard stop; any other non-"false" value is "paused" and still admits
a validly configured scope. While intake is paused, anything other than a
comma-separated list of known, distinct scope names opens nothing. When intake
is fully open (exactly "false") the scope list is not consulted at all, so a
malformed list neither opens nor closes anything there (as in 5.2.0).

Stop routes (Release 5.2.1): the owner's long-video cancel is admitted in every
intake state, the hard stop included, because it only stops work. It does write
the finance ledger (cancel marker, audit, released holds), so "all" is not a
ledger freeze; a storage migration needs its own freeze. After the stop no new
shot is claimed. The worker reads the cancellation after each claim, before its
last ownership checks and the provider call; a shot that already passed that
read may still be submitted, and any charge is decided by settlement (a refused
or unconfirmed submit leaves an unconfirmed hold, not a proved charge). Its hold
is kept for settlement; only untouched shots are released.

Scopes:
- long-video-quotes (API): the long-video quote POST routes (four, plus the R184 ledger preview and the 5.3 redo quote).
- ledger-setup (API, R184 P11 12-22): the owner's ledger setup step previews and commands
  (record cutover, pilot scope, freeze, baseline, activation, Resume). Each command still needs the
  owner's Ledger.Owner token and the preview's confirm hash at the writer.
- film-versions (API, 5.4): keeping a logo, and previewing and approving a version of a finished video. Paid to
  Azure inside its own daily limit; it cannot reach Fal or the ledger's money.
- long-video-render (worker job, Release 5.2.1): lets the long-video worker admit
  a new paid or synthetic shot while intake is paused. It has no HTTP routes, so
  the API middleware never admits a request through it.

This module imports only the standard library so the worker image (which has no
web framework) can use it. api_access re-exports these names.
"""
import os
import re

INTAKE_SCOPES_ENV = "STUDIO_INTAKE_SCOPES"
INTAKE_HARD_STOP = "all"
# Only the isolated Dev acceptance lane sets this test-only flag; Production never does.
DEV_QUOTE_FLAG = "ENABLE_V501_DEV_QUOTE_ONLY"
QUOTE_SCOPE = "long-video-quotes"
RENDER_SCOPE = "long-video-render"
SETUP_SCOPE = "ledger-setup"
VERSION_SCOPE = "film-versions"
_SETUP_STEP = (r"(?:record-cutover|record-pilot-scope|freeze-for-baseline|cancel-freeze|quiet-period-start|"
               r"activation-challenge|record-activation|resume|revoke-activation|record-render-policy|"
               r"accept-key-policy)")
_SCOPE_ID = r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}"
INTAKE_SCOPE_ROUTES = {
    QUOTE_SCOPE: tuple(re.compile(pattern, re.ASCII) for pattern in (
        rf"/projects/{_SCOPE_ID}/long-video/quote",
        rf"/projects/{_SCOPE_ID}/long-video/quotes",
        rf"/projects/{_SCOPE_ID}/long-video/images",                              # 5.4: keeps one private picture
        rf"/projects/{_SCOPE_ID}/long-video/quotes/{_SCOPE_ID}/redo",             # 5.3: a new quote, commits nothing
        rf"/projects/{_SCOPE_ID}/long-video/quotes/{_SCOPE_ID}/approve",
        rf"/projects/{_SCOPE_ID}/long-video/quotes/{_SCOPE_ID}/ledger-preview",   # R184 mode: registers the quote, holds nothing
        rf"/projects/{_SCOPE_ID}/long-video/quotes/{_SCOPE_ID}/cancel",
    )),
    VERSION_SCOPE: tuple(re.compile(pattern, re.ASCII) for pattern in (           # 5.4: its own money limit, never Fal
        rf"/projects/{_SCOPE_ID}/film-logos",
        rf"/projects/{_SCOPE_ID}/film-logos/[0-9a-f]{{64}}/treated",
        rf"/projects/{_SCOPE_ID}/film-scripts/parsed",
        rf"/projects/{_SCOPE_ID}/film-scripts",
        rf"/projects/{_SCOPE_ID}/film-descriptions",
        rf"/projects/{_SCOPE_ID}/film-checks",                                   # 5.5: asks for the check of a finished video
        rf"/projects/{_SCOPE_ID}/content-overrides",                             # 5.5 (R259): these three also need a new sign-in
        rf"/projects/{_SCOPE_ID}/film-viewings",
        rf"/projects/{_SCOPE_ID}/film-viewings/{_SCOPE_ID}/release",
        rf"/projects/{_SCOPE_ID}/film-versions/preview",
        rf"/projects/{_SCOPE_ID}/film-versions",
        rf"/projects/{_SCOPE_ID}/film-services/start",                            # 5.4.2: its Stop is a stop route below
        rf"/projects/{_SCOPE_ID}/film-segments/{_SCOPE_ID}/[1-9][0-9]?/(?:bin|back)",  # 5.5: the bin of saved clips; deletes nothing
    )),
    # No HTTP route: only the worker's admission check consults this scope.
    RENDER_SCOPE: (),
    SETUP_SCOPE: tuple(re.compile(pattern, re.ASCII) for pattern in (
        rf"/projects/{_SCOPE_ID}/ledger/setup/{_SETUP_STEP}/preview",            # commits nothing
        rf"/projects/{_SCOPE_ID}/ledger/setup/{_SETUP_STEP}",
        rf"/projects/{_SCOPE_ID}/fal-keys/checks",                               # 5.5 (R205): only with the page's own switch
        rf"/projects/{_SCOPE_ID}/fal-keys/checks/[0-9a-f]{{32}}/(?:preview|permit)",
        rf"/projects/{_SCOPE_ID}/fal-keys/(?:save|discard|discard/preview|unclear/preview|unclear/close|runs/preview|runs/close|handover|handover/preview|start|start/preview)",
    )),
}
# Route-level actions each scope may open (pre-review L2): a route gate must
# name its action, so a future write reusing the gate stays closed by default.
INTAKE_SCOPE_ACTIONS = {
    QUOTE_SCOPE: frozenset({"mint", "approve", "cancel"}),
    RENDER_SCOPE: frozenset({"admit"}),
    SETUP_SCOPE: frozenset({"setup"}),
    VERSION_SCOPE: frozenset({"version"}),
}
_SCOPE_NAME = re.compile(r"[a-z][a-z0-9-]{0,62}", re.ASCII)
# Release 5.2.1 (ChatGPT Medium 1): the owner's long-video cancel is the
# durable live stop. It fences future shot claims (the worker reads the
# cancellation before every claim and dispatch), lets accepted work finish and
# releases only unattempted holds. It only reduces work, so it is admitted in
# every intake state, including the "all" hard stop, and needs no scope. Dev
# quote mode keeps its own permit and is not changed.
INTAKE_STOP_ROUTES = (
    re.compile(rf"/projects/{_SCOPE_ID}/long-video/quotes/{_SCOPE_ID}/cancel", re.ASCII),
    # R184 P11: the ledger's global Stop only latches admission and dispatch.
    re.compile(rf"/projects/{_SCOPE_ID}/ledger/setup/stop", re.ASCII),
    # 5.4.2: the owner's Stop of voice-overs, translations, logos and looks. It approves and starts nothing.
    re.compile(rf"/projects/{_SCOPE_ID}/film-services/stop", re.ASCII),
)


def _env(environ):
    return os.environ if environ is None else environ


def intake_hard_stopped(environ=None):
    return _env(environ).get("STUDIO_INTAKE_PAUSED", "false") == INTAKE_HARD_STOP


def intake_scopes(environ=None):
    """The configured scopes, or none at all if the setting is malformed."""
    raw = _env(environ).get(INTAKE_SCOPES_ENV, "")
    if raw == "":
        return frozenset()
    names = raw.split(",")
    if (len(names) != len(set(names))
            or any(_SCOPE_NAME.fullmatch(name) is None or name not in INTAKE_SCOPE_ROUTES
                   for name in names)):
        return frozenset()
    return frozenset(names)


def intake_scope_open(scope, environ=None):
    """True when work in this scope may proceed: intake fully open, or paused
    (not hard-stopped) with the scope named."""
    env = _env(environ)
    paused = env.get("STUDIO_INTAKE_PAUSED")
    # Unset is not "open" here: the long-video route gate and the worker have
    # always refused without an explicit "false" (pre-review Medium, 2026-12-13).
    if (scope not in INTAKE_SCOPE_ROUTES or paused is None or paused == INTAKE_HARD_STOP
            or env.get(DEV_QUOTE_FLAG, "false") not in {"", "false"}):
        # Dev quote mode keeps its own permit and never uses scopes (pre-review L1).
        return False
    if paused == "false":
        return True
    return scope in intake_scopes(env)


def intake_scope_allows(scope, action, environ=None):
    """Route-level check: the scope is open and covers this exact action."""
    return (isinstance(action, str) and action in INTAKE_SCOPE_ACTIONS.get(scope, ())
            and intake_scope_open(scope, environ))


def intake_scope_for(method, path):
    """The single scope whose exact route list contains this POST, or None."""
    if method != "POST" or not isinstance(path, str):
        return None
    found = [scope for scope, routes in INTAKE_SCOPE_ROUTES.items()
             if any(route.fullmatch(path) for route in routes)]
    return found[0] if len(found) == 1 else None


def intake_stop_route(method, path):
    """True only for an exact POST to a stop route (the long-video cancel)."""
    return (method == "POST" and isinstance(path, str)
            and any(route.fullmatch(path) for route in INTAKE_STOP_ROUTES))
