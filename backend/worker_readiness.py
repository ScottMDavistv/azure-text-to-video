"""
Fail-closed configuration checks for the video worker.

No cloud connections or paid provider requests are made.

Budget checks use operator-provided estimates and are
NOT authoritative spending controls.
"""

import os

from fal_provider import validate_model_id
from provider_config import get_provider_name, validate_provider_config, ProviderConfigurationError
from provider_credentials import credential_is_configured
from render_budget import (
    BudgetConfigurationError,
    BudgetLimitError,
    check_budget_preflight,
)


class WorkerNotReadyError(RuntimeError):
    pass


def env_enabled(name):
    return os.getenv(
        name, ""
    ).strip().lower() in {
        "1",
        "true",
        "yes",
    }


def worker_readiness():
    provider = get_provider_name()

    model_id = os.getenv(
        "FAL_MODEL_ID", ""
    ).strip()

    valid_model = False

    if model_id:
        try:
            validate_model_id(model_id)
            valid_model = True
        except ValueError:
            pass

    try:
        validated_provider = validate_provider_config()
    except ProviderConfigurationError:
        validated_provider = {"enabled": False, "provider": "disabled"}

    # There is no live, authenticated financial-ledger reservation gate
    # wired to the worker. Never infer this from environment flags or an
    # estimate-only budget check.
    durable_cost_enforcement = False

    checks = {
        "provider_allowed_by_application": (
            validated_provider["provider"] == "fal"
            and validated_provider["enabled"] is True
        ),
        "durable_cost_enforcement": durable_cost_enforcement,
        "worker_consumption_enabled": env_enabled(
            "ENABLE_WORKER_CONSUMPTION"
        ),
        "live_rendering_enabled": env_enabled(
            "ENABLE_LIVE_VIDEO_RENDERING"
        ),
        "billing_risk_acknowledged": env_enabled(
            "ACKNOWLEDGE_PROVIDER_BILLING_RISK"
        ),
        "fal_provider_selected": provider == "fal",
        "fal_model_configured": valid_model,
        "fal_credential_present": (
            credential_is_configured("fal")
        ),
        "azure_storage_account_configured": bool(
            os.getenv(
                "AZURE_STORAGE_ACCOUNT", ""
            ).strip()
        ),
        "azure_jobs_queue_configured": bool(
            os.getenv(
                "AZURE_JOBS_QUEUE", ""
            ).strip()
        ),
    }

    budget_status = "not_configured"

    try:
        check_budget_preflight()
        budget_status = "estimated_preflight_passed"
        checks["budget_estimate_passed"] = True
    except (
        BudgetConfigurationError,
        BudgetLimitError,
    ):
        checks["budget_estimate_passed"] = False

    ready = all(checks.values())

    return {
        "service": "textvideo-worker",
        "ready_for_live_execution": ready,
        "checks": checks,
        "budget_status": budget_status,
        "durable_cost_enforcement": durable_cost_enforcement,
        "provider_access_verified": False,
        "azure_connectivity_verified": False,
    }


def require_worker_readiness():
    status = worker_readiness()

    if not status["ready_for_live_execution"]:
        missing = sorted(
            key
            for key, passed in status["checks"].items()
            if not passed
        )

        raise WorkerNotReadyError(
            "Worker startup blocked by configuration: "
            + ", ".join(missing)
        )

    return status


ONE_CLIP_PILOT_FLAG = "ENABLE_ONE_CLIP_PILOT_READINESS"
STUDIO_VAULT_RENDER_FLAG = "ENABLE_STUDIO_VAULT_RENDER"
STUDIO_RENDER_FLAG = "ENABLE_LOCAL_STUDIO_ONE_CLIP"


def studio_vault_render_requested():
    """Treat partial Studio configuration as Studio, never as legacy."""
    return (os.getenv(STUDIO_RENDER_FLAG) not in (None, "", "false")
            or os.getenv("STUDIO_HOSTED_FAL_WORKER") not in (None, "", "false")
            or any(name.upper().startswith(("STUDIO_FAL_", "ENABLE_STUDIO_VAULT_"))
                   for name in os.environ))


def studio_vault_render_enabled():
    from hosted_studio_one_clip import role_enabled
    if os.getenv(STUDIO_VAULT_RENDER_FLAG) != "true":
        return False
    if os.getenv("STUDIO_HOSTED_FAL_WORKER") not in (None, "", "false"):
        return role_enabled("worker")
    return os.getenv(STUDIO_RENDER_FLAG) == "true"


ONE_CLIP_ROLES = {"worker": ("FAL_KEY",), "settlement": ("FAL_BILLING_KEY", "FAL_REQUESTS_KEY")}


# Re-review R4-13: every paid or render switch that must be OFF for the
# settlement-only process. The integrated tree tests that duration_policy's
# Studio PAID_SWITCHES are all listed here.
SETTLEMENT_PROHIBITED_SWITCHES = (
    "ENABLE_FAL_ONE_CLIP",
    "ENABLE_STUDIO_VAULT_RENDER",
    "ENABLE_PAID_FAL_WORKER",
    "ENABLE_ONE_CLIP_PILOT_READINESS",
    "ACKNOWLEDGE_PROVIDER_BILLING_RISK",
    "ENABLE_WORKER_CONSUMPTION",
    "ENABLE_LIVE_VIDEO_RENDERING",
    "ENABLE_PAID_STUDIO_REQUESTS",
    "ENABLE_ONE_CLIP_INTAKE",
    "STUDIO_HOSTED_FAL_ENABLED",
    "STUDIO_HOSTED_FAL_WORKER",
)
SETTLEMENT_PROHIBITED_CREDENTIALS = ("FAL_KEY", "FAL_API_KEY")
SETTLEMENT_PROVIDER_SETTINGS = ("VIDEO_PROVIDER", "VIDEO_RENDER_PROVIDER")


def paid_off_violations(environ=None):
    """Re-review 2, R4-13: the ONE paid-off predicate.

    Used by settlement readiness, collect preflight and the collect CLI check.
    Returns the names that break "paid off" (empty list = paid off):
    - a switch is off only when absent, empty or exactly "false";
    - a render credential breaks it when present at all, even empty;
    - a provider setting breaks it unless absent, empty or "disabled".
    """
    env = os.environ if environ is None else environ
    bad = [n for n in SETTLEMENT_PROHIBITED_SWITCHES if env.get(n) not in (None, "", "false")]
    bad += [n for n in SETTLEMENT_PROHIBITED_CREDENTIALS if n in env]
    bad += [n for n in SETTLEMENT_PROVIDER_SETTINGS if env.get(n) not in (None, "", "disabled")]
    return bad


def one_clip_readiness(role="worker", read_keys=None, *, vault_key=None):
    """Readiness for the single-job one-clip pilot lane ONLY.

    role selects the credentials that role uses: the worker needs the render key
    (FAL_KEY); owner settlement needs two read-only Fal keys, FAL_BILLING_KEY
    (billing events) and FAL_REQUESTS_KEY (request records), which must be distinct
    from each other and from any render key. The settlement keys are passed in memory as
    read_keys=(billing, requests) by the owner settlement tool; they are never read from,
    or written to, the environment. All other lane checks are shared.

    worker_readiness() above is unchanged and stays hard-blocked for every other
    paid path. This lane's cost control is per job and durable: an open USD
    reservation covering the pinned 50-cent profile, re-verified and fenced
    (ETag-conditional) after the intent claim and before the single POST.
    Every flag must be exactly 'true'; generic queue consumption and generic
    live rendering must be off. Default: not ready.
    """
    if role not in ONE_CLIP_ROLES:
        raise ValueError("Unknown one-clip readiness role")
    exact = lambda name: os.getenv(name) == "true"
    value = lambda name: os.getenv(name, "").strip()
    if role == "settlement":
        # R4 (ChatGPT cross-branch High): settlement readiness is separate from
        # submit readiness. Settling the original request needs only its own
        # switch and the two read keys; every render/paid switch must be OFF
        # and no render credential may be present in the process.
        # Re-review R4-13: one explicit inventory, each switch checked on its own.
        bad = set(paid_off_violations())
        checks = {
            "settlement_enabled": exact("ENABLE_ONE_CLIP_SETTLEMENT"),
            "azure_storage_account_configured": bool(os.getenv("AZURE_STORAGE_ACCOUNT", "").strip()),
            # Present at all (even empty) counts, matching collect preflight.
            "render_credential_absent": not bad & set(SETTLEMENT_PROHIBITED_CREDENTIALS),
            "render_provider_disabled": not bad & set(SETTLEMENT_PROVIDER_SETTINGS),
        }
        for name in SETTLEMENT_PROHIBITED_SWITCHES:
            checks[name.lower() + "_off"] = name not in bad
    else:
        checks = {
            "one_clip_pilot_readiness_enabled": exact(ONE_CLIP_PILOT_FLAG),
            "one_clip_enabled": exact("ENABLE_FAL_ONE_CLIP"),
            "paid_worker_enabled": exact("ENABLE_PAID_FAL_WORKER"),
            "billing_risk_acknowledged": exact("ACKNOWLEDGE_PROVIDER_BILLING_RISK"),
            "azure_storage_account_configured": bool(os.getenv("AZURE_STORAGE_ACCOUNT", "").strip()),
            "generic_queue_consumption_off": not env_enabled("ENABLE_WORKER_CONSUMPTION"),
            "generic_live_rendering_off": not env_enabled("ENABLE_LIVE_VIDEO_RENDERING"),
        }
    if role == "worker":
        if studio_vault_render_requested():
            checks["studio_vault_render_only"] = (studio_vault_render_enabled() and not any(
                name in os.environ for name in ("FAL_KEY", "FAL_API_KEY", "FAL_BILLING_KEY", "FAL_REQUESTS_KEY"))
            )
            checks["fal_credential_present"] = type(vault_key) is str and bool(vault_key)
        else:
            checks["fal_credential_present"] = credential_is_configured("fal")
    else:
        pair = read_keys if isinstance(read_keys, tuple) and len(read_keys) == 2 else ("", "")
        billing, requests_key = (k.strip() if isinstance(k, str) else "" for k in pair)
        render = value("FAL_KEY")
        checks["fal_billing_credential_present"] = bool(billing)
        checks["fal_requests_credential_present"] = bool(requests_key)
        # Two different read-only keys, neither of them a render (spending) key.
        checks["fal_read_keys_distinct"] = (bool(billing) and bool(requests_key) and billing != requests_key
                                            and render not in (billing, requests_key))
    return {
        "service": "one-clip-pilot",
        "role": role,
        "ready_for_live_execution": all(value is True for value in checks.values()),
        "checks": checks,
        "cost_enforcement": "per-job durable USD reservation covering the pinned profile, fenced before POST",
    }


def require_one_clip_readiness(role="worker", read_keys=None, *, vault_key=None):
    status = (one_clip_readiness(role, read_keys) if vault_key is None else
              one_clip_readiness(role, read_keys, vault_key=vault_key))
    if not status["ready_for_live_execution"]:
        missing = sorted(key for key, passed in status["checks"].items() if passed is not True)
        raise WorkerNotReadyError("One-clip pilot blocked by configuration: " + ", ".join(missing))
    return status
