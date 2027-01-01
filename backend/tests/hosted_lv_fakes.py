"""Local storage stand-ins for the 5.0.1 hosted acceptance suite. No network.

One partition-aware table (finance, projects, publication and attempt rows)
and a file-backed private container shared by worker, assembly and the API.
Both honour ETag conditions, create-only semantics and the deadline guard the
way the existing fakes do, and record every call for the assertions.
"""

from contextlib import contextmanager
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
from threading import RLock
from types import SimpleNamespace

from azure.core import MatchConditions
from azure.core.exceptions import (
    HttpResponseError, ResourceExistsError, ResourceModifiedError, ResourceNotFoundError,
    ServiceResponseError,
)

from deadline_send import emulate_dispatch


class Row(dict):
    def __init__(self, data, version, at=None):
        super().__init__(data)
        self.metadata = {"etag": f'W/"{version}"', "timestamp": at}


def _guard(options):
    if "deadline_guard" in options:
        emulate_dispatch(options)


class MemTable:
    def __init__(self):
        self.rows, self.versions, self.times = {}, {}, {}
        self.now = None               # callable: the storage's own clock, which stamps every batch
        self.lock = RLock()
        self.batches = []
        self.before_batch = None      # callable(operations) -> None; may mutate rows first
        self.lose_ack_after = None    # predicate(operations): apply, then raise (lost ack)
        self.drop_before = None       # predicate(operations): raise without applying

    # -- reads ---------------------------------------------------------
    def get_entity(self, partition_key=None, row_key=None, **_):
        with self.lock:
            key = (partition_key, row_key)
            if key not in self.rows:
                gone = ResourceNotFoundError("missing")
                gone.error_code = "ResourceNotFound"                 # Azure's own word for a row; a missing table says TableNotFound
                raise gone
            return Row(self.rows[key], self.versions[key], self.times.get(key))

    def query_entities(self, query_filter=None, **_):
        partition = query_filter.split("'")[1]
        with self.lock:
            return [Row(v, self.versions[k], self.times.get(k)) for k, v in self.rows.items() if k[0] == partition]

    # -- single writes -------------------------------------------------
    def create_entity(self, entity=None, **options):
        _guard(options)
        with self.lock:
            key = (entity["PartitionKey"], entity["RowKey"])
            if key in self.rows:
                raise ResourceExistsError("exists")
            self.rows[key] = dict(entity)
            self.versions[key] = 1

    def update_entity(self, entity, mode=None, etag=None, match_condition=None, **options):
        _guard(options)
        with self.lock:
            key = (entity["PartitionKey"], entity["RowKey"])
            if key not in self.rows:
                raise ResourceNotFoundError("missing")
            if match_condition is MatchConditions.IfNotModified and etag != f'W/"{self.versions[key]}"':
                raise ResourceModifiedError("etag")
            self.rows[key] = dict(entity)
            self.versions[key] += 1

    # -- batch ---------------------------------------------------------
    def submit_transaction(self, operations, **options):
        if self.before_batch:
            hook, self.before_batch = self.before_batch, None
            hook(operations)
        if self.drop_before and self.drop_before(operations):
            self.drop_before = None
            raise ServiceResponseError("fixture network loss before commit")
        _guard(options)
        with self.lock:
            keys = []
            for op in operations:
                kind, entity = op[:2]
                key = (entity["PartitionKey"], entity["RowKey"])
                if key in keys:
                    raise HttpResponseError("duplicate row")
                keys.append(key)
                if kind == "create" and key in self.rows:
                    err = HttpResponseError(message="exists")
                    err.status_code = 409
                    raise err
                if kind == "update" and (key not in self.rows or op[2]["etag"] != f'W/"{self.versions[key]}"'):
                    err = HttpResponseError(message="etag")
                    err.status_code = 412
                    raise err
            for op in operations:
                kind, entity = op[:2]
                key = (entity["PartitionKey"], entity["RowKey"])
                self.rows[key] = dict(entity)
                self.versions[key] = self.versions.get(key, 0) + 1
                self.times[key] = self.now() if self.now else None
            self.batches.append([op[1]["RowKey"] for op in operations])
        if self.lose_ack_after and self.lose_ack_after(operations):
            self.lose_ack_after = None
            raise ServiceResponseError("fixture lost acknowledgment")

    # -- helpers -------------------------------------------------------
    def finance(self, key):
        return self.rows[("render-finance-v1", key)]

    def snapshot(self):
        with self.lock:
            return {k: dict(v) for k, v in self.rows.items()}, dict(self.versions)

    def restore(self, snap):
        """Restart: a fresh handle built only from persisted rows."""
        fresh = MemTable()
        fresh.rows = {k: dict(v) for k, v in snap[0].items()}
        fresh.versions = dict(snap[1])
        return fresh


class MemBlob:
    def __init__(self, store, name):
        self.store, self.name = store, name
        self.url = f"{store.url}/{name}"

    # state helpers
    @property
    def _state(self):
        return self.store.objects.get(self.name)

    def _props(self):
        st = self._state
        if st is None:
            raise ResourceNotFoundError("missing")
        return {"etag": st["etag"], "size": st["path"].stat().st_size, "metadata": dict(st["metadata"]),
                "content_settings": {"content_type": st["content_type"], "content_encoding": None}}

    def _check(self, etag, match_condition):
        st = self._state
        if st is None:
            raise ResourceNotFoundError("missing")
        if etag is not None and match_condition is MatchConditions.IfNotModified and etag != st["etag"]:
            raise ResourceModifiedError("etag")

    # worker archive (single upload, create-only)
    def upload_blob(self, data, *, overwrite, length, max_concurrency, content_settings, metadata, **_):
        assert overwrite is False and length == len(data)
        with self.store.lock:
            if self._state is not None:
                raise ResourceExistsError("exists")
            self.store.uploads += 1
            self.store._put(self.name, data, content_settings.content_type, metadata)

    # publisher
    def stage_block(self, block_id, data, *, length, **options):
        _guard(options)
        assert len(data) == length <= 2 * 1024 * 1024
        self.store.staged[(self.name, block_id)] = bytes(data)

    def commit_block_list(self, blocks, *, content_settings, metadata, match_condition, **options):
        _guard(options)
        assert match_condition is MatchConditions.IfMissing
        with self.store.lock:
            self.store.final_commits += 1
            if self._state is not None:
                raise ResourceExistsError("exists")
            data = b"".join(self.store.staged[(self.name, b.id)] for b in blocks)
            self.store._put(self.name, data, content_settings.content_type, metadata)

    def get_blob_properties(self, etag=None, match_condition=None, **_):
        self._check(etag, match_condition)
        return self._props()

    def download_blob(self, *, offset, length, etag, match_condition, max_concurrency,
                      raw_request_hook=None, **_):
        assert max_concurrency == 1 and length <= 2 * 1024 * 1024
        if raw_request_hook is not None:
            raw_request_hook(SimpleNamespace(http_request=SimpleNamespace(
                method="GET", url=self.url,
                headers={"If-Match": etag, "x-ms-range": f"bytes={offset}-{offset + length - 1}"})))
        self._check(etag, match_condition)
        self.store.max_read = max(self.store.max_read, length)
        self.store.reads.append((self.name, offset, length))
        with self._state["path"].open("rb") as f:
            f.seek(offset)
            data = f.read(length)
        return SimpleNamespace(readall=lambda: data)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class MemContainer:
    def __init__(self, url, root):
        self.url, self.root = url, Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.objects, self.staged = {}, {}
        self.lock = RLock()
        self.public_access = None
        self.uploads = self.final_commits = self.max_read = 0
        self.reads, self.clients = [], []
        self._n = 0

    def _put(self, name, data, content_type, metadata):
        self._n += 1
        path = self.root / f"obj-{self._n:05d}.bin"
        path.write_bytes(data)
        self.objects[name] = {"path": path, "etag": f'"v{self._n}"', "metadata": dict(metadata),
                              "content_type": content_type}

    def put_file(self, name, path, metadata, content_type="video/mp4"):
        self._n += 1
        self.objects[name] = {"path": Path(path), "etag": f'"v{self._n}"', "metadata": dict(metadata),
                              "content_type": content_type}
        return self.objects[name]["etag"]

    def list_blobs(self, *, name_starts_with):
        """5.5: names, sizes and times only, as Azure lists them."""
        return [{"name": k, "size": v["path"].stat().st_size, "last_modified": datetime.now(timezone.utc), "etag": v["etag"].strip('"')} for k, v in sorted(self.objects.items()) if k.startswith(name_starts_with)]

    def get_container_properties(self, **_):
        return {"public_access": self.public_access}

    def get_blob_client(self, name):
        self.clients.append(name)
        return MemBlob(self, name)

    def sha(self, name):
        return sha256(self.objects[name]["path"].read_bytes()).hexdigest()

    @contextmanager
    def guarded(self, target, key):
        assert target == self.url
        yield MemBlob(self, key)
