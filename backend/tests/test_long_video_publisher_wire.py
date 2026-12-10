"""Drive the pinned real Azure Blob SDK into an in-memory transport, never a network."""

import time
from urllib.parse import parse_qs, urlsplit
from uuid import UUID

import pytest
from azure.core import MatchConditions
from azure.core.credentials import AccessToken
from azure.core.exceptions import AzureError
from azure.core.pipeline.transport import HttpResponse, HttpTransport
from azure.storage.blob import BlobBlock, BlobClient, BlockState

from deadline_send import NotSent
from long_video_publisher import _send_blob, guarded_export_blob

TARGET = "https://fixture.blob.core.windows.net/private-exports"
KEY = f"long-videos/{UUID(int=1)}/{UUID(int=2)}/final.mp4"


class Response(HttpResponse):
    def __init__(self, request, status, headers=None):
        super().__init__(request, None)
        self.status_code = status
        self.headers = {"ETag": '"fixture"', "Last-Modified": "Thu, 10 Dec 2026 10:00:00 GMT", **(headers or {})}
        self.reason = "dummy"

    def body(self):
        return b""


class Wire(HttpTransport):
    def __init__(self, status=201, headers=None):
        self.status, self.headers = status, headers
        self.sent = []

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return None

    def open(self):
        return None

    def close(self):
        return None

    def send(self, request, **kwargs):
        self.sent.append((request.method, request.url, dict(request.headers), request.body))
        return Response(request, self.status, self.headers)


class FakeIdentity:
    def __init__(self):
        self.calls = 0

    def get_token(self, *scopes, **kwargs):
        self.calls += 1
        return AccessToken("not-a-credential", int(time.time()) + 600)


def stage(blob):
    return _send_blob(time.monotonic() + 8, lambda **guard: blob.stage_block("a" * 38, b"dummy", **guard))


def commit(blob):
    return _send_blob(time.monotonic() + 8, lambda **guard: blob.commit_block_list(
        [BlobBlock(block_id="a" * 38, state=BlockState.LATEST)],
        match_condition=MatchConditions.IfMissing, **guard))


def test_exact_sdk_sends_conditional_create_and_attempt_blocks_only():
    wire = Wire()
    with guarded_export_blob(target=TARGET, blob_key=KEY, credential=None, inner_transport=wire) as blob:
        stage(blob)
        commit(blob)
    assert len(wire.sent) == 2
    put, final = wire.sent
    assert put[0] == final[0] == "PUT"
    assert parse_qs(urlsplit(put[1]).query)["comp"] == ["block"]
    assert parse_qs(urlsplit(final[1]).query)["comp"] == ["blocklist"]
    assert urlsplit(final[1]).path == "/private-exports/" + KEY
    assert {k.lower(): v for k, v in final[2].items()}["if-none-match"] == "*"
    from base64 import b64encode
    assert b"<Latest>" + b64encode(b"a" * 38) + b"</Latest>" in final[3]
    assert b"<Committed>" not in final[3]


@pytest.mark.parametrize("status,headers", [
    (503, {}),
    (307, {"Location": "https://other.invalid/wrong"}),
    (401, {"WWW-Authenticate": 'Bearer authorization_uri="https://login.microsoftonline.com/'
                               '00000000-0000-0000-0000-000000000001/oauth2/authorize",'
                               ' resource_id="https://storage.azure.com"'}),
])
def test_exact_sdk_does_not_redrive_mutation(status, headers):
    wire = Wire(status, headers)
    identity = FakeIdentity()
    with guarded_export_blob(target=TARGET, blob_key=KEY, credential=identity, inner_transport=wire) as blob:
        with pytest.raises((AzureError, RuntimeError)):
            commit(blob)
    assert len(wire.sent) == 1
    if status == 401:
        assert identity.calls == 2  # SDK did process the challenge before refusing a second send


def test_unguarded_sdk_is_refused_before_transport():
    wire = Wire()
    with BlobClient(account_url=TARGET.rsplit("/", 1)[0], container_name="private-exports",
                    blob_name=KEY, transport=wire) as blob:
        with pytest.raises(NotSent):
            commit(blob)
    assert not wire.sent


def test_exact_table_sdk_uses_create_and_versioned_replace():
    from azure.data.tables import UpdateMode
    from deadline_send import guarded_table_client
    from long_video_publisher import _send

    # Two separate in-memory services simulate native create and replace.
    create_wire = Wire(204)
    replace_wire = Wire(204)
    entity = {"PartitionKey": f"long-exports:{UUID(int=1)}", "RowKey": str(UUID(int=2)),
              "state": "publishing", "bytes": "4294967296"}
    deadline = time.monotonic() + 8
    with guarded_table_client(endpoint="https://fixture.table.core.windows.net", table_name="LongPublications",
                              credential=FakeIdentity(), inner_transport=create_wire) as table:
        _send(deadline, lambda **guard: table.create_entity(entity, **guard))
    with guarded_table_client(endpoint="https://fixture.table.core.windows.net", table_name="LongPublications",
                              credential=FakeIdentity(), inner_transport=replace_wire) as table:
        _send(deadline, lambda **guard: table.update_entity(
            {**entity, "state": "verified"}, mode=UpdateMode.REPLACE,
            etag='W/"fixture"', match_condition=MatchConditions.IfNotModified, **guard))
    assert len(create_wire.sent) == len(replace_wire.sent) == 1
    assert create_wire.sent[0][0] == "POST" and replace_wire.sent[0][0] == "PUT"
    assert {k.lower(): v for k, v in replace_wire.sent[0][2].items()}["if-match"] == 'W/"fixture"'
