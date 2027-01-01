"""R184 step 2: ASGI entrypoint for ca-textvideo-ledger-writer (internal ingress only).

All configuration is required and pinned; a missing or inconsistent value stops startup:
  LEDGER_TENANT_ID, LEDGER_AUDIENCE (api://<app id>; tokens are validated against the bare app
  id GUID, as Entra v2 issues them), LEDGER_ROLE_OIDS (JSON {role: [oid]}), LEDGER_OWNER_OIDS
  (JSON [oid]), LEDGER_STUDIO_CLIENT_ID, LEDGER_ACCOUNT_FP, LEDGER_ENVIRONMENT,
  LEDGER_INVENTORY (JSON: the ONE deployment inventory every writer is generated from; see
  ledger_writer_service.validate_inventory), LEDGER_SHAPES (JSON specs), LEDGER_TAG_SECRET (from
  a Key Vault secret reference), AZURE_CLIENT_ID (this writer's own managed identity; must equal
  its inventory entry's identity).
  12-22: LEDGER_INIT_ACCOUNT (optional): when set it must equal LEDGER_ACCOUNT_FP exactly, and
  startup creates this ledger's account row if it does not exist (create-only; an existing row is
  never touched). Any other value stops startup. Set it for one revision, then remove it.
Step-2c Medium: the storage account and table come from this writer's inventory entry, and the
credential is that managed identity explicitly (no default credential chain).
Run: uvicorn ledger_writer_main:app --host 0.0.0.0 --port 8080
"""

from datetime import datetime, timezone
import json
import os
import time
import r184_observability as diag

from azure.data.tables import TableServiceClient
from azure.identity import ManagedIdentityCredential

from fal_capacity_ledger import Ledger, price_cards
from ledger_key_names import ROLE_KEYS
from ledger_key_writer import switched_on
from ledger_writer_service import CachedJwks, WriterConfig, create_app


def build_app():
    started, started_at = time.monotonic(), datetime.now(timezone.utc).isoformat()
    keys = switched_on(os.environ)                       # 5.5 (R210): off unless LEDGER_KEY_VERSIONS is 1
    cfg = WriterConfig.from_env(more_roles=(ROLE_KEYS,) if keys else ())
    entry = cfg.entry
    if os.environ["AZURE_CLIENT_ID"] != entry["identity"]:
        raise RuntimeError("AZURE_CLIENT_ID is not this writer's inventory identity")
    table = TableServiceClient(
        endpoint=f"https://{entry['storageAccount']}.table.core.windows.net",
        credential=ManagedIdentityCredential(client_id=entry["identity"]),
        # Stop budget (step-2b M1): each storage call is bounded; no hidden SDK retries
        # (ledger writes already pass retry_total=0; a failed read is 503, retried by the client)
        connection_timeout=2,
        read_timeout=3,
        retry_total=0,
    ).get_table_client(entry["table"])
    secret = os.environ["LEDGER_TAG_SECRET"].encode()
    if len(secret) < 32:
        raise RuntimeError("LEDGER_TAG_SECRET must be at least 32 bytes")
    ledger = Ledger(table, account=cfg.account, environment=cfg.environment,
                    clock=lambda: datetime.now(timezone.utc), shapes=json.loads(os.environ["LEDGER_SHAPES"]),
                    owner_oids=list(cfg.owner_oids), tag_secret=secret,
                    cards=price_cards(os.environ["LEDGER_PRICE_CARDS"]) if "LEDGER_PRICE_CARDS" in os.environ else None,
                    coverage=os.environ.get("LEDGER_COVERAGE"),        # set but empty is refused, as any other wrong value
                    residual_accepted=os.environ.get("LEDGER_COVERAGE_RESIDUAL"),      # the terms the read ``coverage`` names; anything else is refused
                    reconciled=os.environ["LEDGER_COVERAGE_RECONCILED"].split(",") if "LEDGER_COVERAGE_RECONCILED" in os.environ else ())      # digests of ``held``
    init = os.environ.get("LEDGER_INIT_ACCOUNT")
    if init is not None:
        if init != cfg.account:
            raise RuntimeError("LEDGER_INIT_ACCOUNT does not name this writer's account")
        print(json.dumps({"ledger": "init-account", "account": cfg.account, "result": ledger.ensure_account()}),
              flush=True)
    app = create_app(ledger, cfg, CachedJwks(cfg.jwks_url), key_versions=keys)
    diag.startup("writer", started, started_at, stage="initialized")
    return app


app = build_app() if os.environ.get("LEDGER_WRITER_AUTOSTART") == "1" else None
