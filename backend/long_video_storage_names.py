"""Release 5.2.2: one validator for the long-video table names.

Used by the API (quotes, approval, cancel, status, export), the hosted roles
(worker, settlement, assembly) and the ledger setup job, so that every process
accepts and refuses exactly the same configurations (ChatGPT review of ed6f317,
Mediums 1 and 2).

Names
  AZURE_JOBS_TABLE              live jobs table: history, projects, memberships.
  V52_LONG_VIDEO_LEDGER_TABLE   separate long-video ledger (optional unless required).
  V50_LONG_VIDEO_SOURCE_TABLE   long-video source attestations.

Pilot requirement
  V52_LONG_VIDEO_REQUIRE_LEDGER_SPLIT = "true" makes the separate ledger
  mandatory: a process with the requirement on and no ledger setting refuses
  instead of falling back to the jobs table. In that mode the source table must
  also be named, and all three names must be valid and pairwise distinct
  (Azure table names are case-insensitive). Absent or exactly "false": the
  5.2.1 behaviour (ledger optional; without it the jobs table is the ledger).
  Any other value, including a blank one, refuses (ChatGPT ed2dfea, M6).

Storage binding (ChatGPT ed2dfea, M7)
  With the requirement on, the API stamps every quote it saves with a
  fingerprint of the storage account and the three canonical names. The API
  (approve, export) and every hosted role check that stamp against their own
  configuration before loading keys or dispatching, so a copy of a reservation
  in another table, or another account, holds.

Cross-process agreement is not something one process can prove. The runbook
reads back the same account and the same three names on the API revision and
all jobs before arming; in-band, a job whose ledger differs from the API's
cannot find the approved quote and holds before any dispatch.
"""

import hashlib
import re

JOBS_TABLE_ENV = "AZURE_JOBS_TABLE"
LEDGER_TABLE_ENV = "V52_LONG_VIDEO_LEDGER_TABLE"
SOURCE_TABLE_ENV = "V50_LONG_VIDEO_SOURCE_TABLE"
REQUIRE_SPLIT_ENV = "V52_LONG_VIDEO_REQUIRE_LEDGER_SPLIT"
TABLE_NAME = re.compile(r"[A-Za-z][A-Za-z0-9]{2,62}")
ACCOUNT_NAME = re.compile(r"[a-z0-9]{3,24}")
BINDING_FIELD = "storageBinding"


class StorageNamesInvalid(ValueError):
    """Fixed reason only; never echoes a configured name."""


def split_required(env):
    if REQUIRE_SPLIT_ENV not in env:
        return False
    value = env[REQUIRE_SPLIT_ENV]
    if value == "false":
        return False
    if value == "true":
        return True
    raise StorageNamesInvalid("ledger_split_requirement_invalid")


def table_names(env, *, need_sources=False, need_split=False):
    """Return (jobs, ledger or None, sources or None) after validating them together.

    ledger is None only when no ledger is configured and the split is not
    required (5.2.1). sources is None only when it is not configured and not
    needed. Every name present must be valid; all present names must differ
    case-insensitively from one another.
    """
    required = split_required(env) or need_split
    jobs = env.get(JOBS_TABLE_ENV, "")
    split = LEDGER_TABLE_ENV in env
    if required and not split:
        raise StorageNamesInvalid("ledger_split_required")
    ledger = env[LEDGER_TABLE_ENV] if split else None
    has_sources = SOURCE_TABLE_ENV in env
    if (need_sources or required) and not has_sources:
        raise StorageNamesInvalid("source_table_required")
    sources = env[SOURCE_TABLE_ENV] if has_sources else None
    names = [n for n in (jobs, ledger, sources) if n is not None]
    if not all(type(n) is str and TABLE_NAME.fullmatch(n) for n in names):
        raise StorageNamesInvalid("table_name_invalid")
    if len({n.lower() for n in names}) != len(names):
        raise StorageNamesInvalid("table_names_collide")
    return jobs, ledger, sources


def storage_binding(env):
    """The pilot storage fingerprint, or None when the split is not required.

    sha256 over a fixed label, the storage account and the three canonical
    (lower-cased) table names. Never contains or echoes a name itself.
    """
    if not split_required(env):
        return None
    jobs, ledger, sources = table_names(env)
    account = env.get("AZURE_STORAGE_ACCOUNT", "")
    if type(account) is not str or not ACCOUNT_NAME.fullmatch(account):
        raise StorageNamesInvalid("storage_account_invalid")
    text = "|".join(("lv-storage-binding-v1", account, jobs.lower(), ledger.lower(), sources.lower()))
    return hashlib.sha256(text.encode()).hexdigest()
