"""R184 step 2: ASGI entrypoint for ca-textvideo-ledger-writer (internal ingress only).

All configuration is required and pinned; a missing value stops startup (fail closed):
  LEDGER_TENANT_ID, LEDGER_AUDIENCE (api://<app id>), LEDGER_ROLE_OIDS (JSON {role: [oid]}),
  LEDGER_OWNER_OIDS (JSON [oid]), LEDGER_STUDIO_CLIENT_ID, LEDGER_ACCOUNT_FP, LEDGER_ENVIRONMENT,
  LEDGER_STORAGE_ACCOUNT, LEDGER_TABLE (LvLedgerF522 or LvLedgerS522), LEDGER_SHAPES (JSON specs),
  LEDGER_ACCOUNT_AUDIENCES (JSON [{account, environment, audience}], one writer audience per
  account, one-to-one; step-2b H1), LEDGER_TAG_SECRET (from a Key Vault secret reference), AZURE_CLIENT_ID (the writer's own
  managed identity, the only Table Data Contributor on the ledger table).
Run: uvicorn ledger_writer_main:app --host 0.0.0.0 --port 8080
"""

from datetime import datetime, timezone
import json
import os

from azure.data.tables import TableServiceClient

from fal_capacity_ledger import Ledger
from ledger_writer_service import CachedJwks, WriterConfig, create_app
from storage import get_credential


def build_app():
    cfg = WriterConfig.from_env()
    table = TableServiceClient(
        endpoint=f"https://{os.environ['LEDGER_STORAGE_ACCOUNT']}.table.core.windows.net",
        credential=get_credential(),
        # Stop budget (step-2b M1): each storage call is bounded; no hidden SDK retries
        # (ledger writes already pass retry_total=0; a failed read is 503, retried by the client)
        connection_timeout=2,
        read_timeout=3,
        retry_total=0,
    ).get_table_client(os.environ["LEDGER_TABLE"])
    secret = os.environ["LEDGER_TAG_SECRET"].encode()
    if len(secret) < 32:
        raise RuntimeError("LEDGER_TAG_SECRET must be at least 32 bytes")
    ledger = Ledger(table, account=cfg.account, environment=cfg.environment,
                    clock=lambda: datetime.now(timezone.utc), shapes=json.loads(os.environ["LEDGER_SHAPES"]),
                    owner_oids=list(cfg.owner_oids), tag_secret=secret)
    return create_app(ledger, cfg, CachedJwks(cfg.jwks_url))


app = build_app() if os.environ.get("LEDGER_WRITER_AUTOSTART") == "1" else None
