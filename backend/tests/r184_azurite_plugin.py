"""pytest plugin: every step-1 World runs on a fresh REAL Azurite table (azure-data-tables).

Use: LEDGER_AZURITE_CONN=... NO_PROXY=127.0.0.1 python -m pytest -p r184_azurite_plugin tests/test_r184_*.py
(with tests/ on PYTHONPATH). Without LEDGER_AZURITE_CONN it does nothing."""
import os
import uuid

import pytest

@pytest.fixture(autouse=True)
def _real_tables(monkeypatch, request):
    if not os.environ.get("LEDGER_AZURITE_CONN"):
        yield
        return
    import test_r184_capacity_ledger as base
    from azure.data.tables import TableServiceClient
    import test_r184_ledger_azurite as az
    svc = TableServiceClient.from_connection_string(os.environ["LEDGER_AZURITE_CONN"])
    made = []
    def factory():
        name = "r184s" + uuid.uuid4().hex[:12]
        made.append(name)
        return az.Injecting(svc.create_table(name))
    monkeypatch.setattr(base, "MemTable", factory)
    yield
    for n in made:
        svc.delete_table(n)
