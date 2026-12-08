"""In-memory stand-ins for MongoDB and Elasticsearch, shared by the unit tests."""
from types import SimpleNamespace

from elastic_transport import ConnectionError as EsConnectionError
from pymongo.errors import PyMongoError


def _cond(value, cond):
    if isinstance(cond, dict):
        for op, arg in cond.items():
            if op == "$in":
                ok = value in arg
            elif op == "$gte":
                ok = value is not None and value >= arg
            elif op == "$lte":
                ok = value is not None and value <= arg
            else:
                raise NotImplementedError(op)
            if not ok:
                return False
        return True
    return value == cond


def matches(doc: dict, query: dict) -> bool:
    for key, cond in query.items():
        if key == "$or":
            if not any(matches(doc, sub) for sub in cond):
                return False
        elif not _cond(doc.get(key), cond):
            return False
    return True


class FakeCursor:
    def __init__(self, docs):
        self.docs = list(docs)

    def sort(self, key, direction=None):
        order = key if isinstance(key, list) else [(key, direction)]  # pymongo accepts both forms
        for field, way in reversed(order):  # stable sorts applied from the least significant key
            self.docs.sort(key=lambda d: d[field], reverse=way < 0)
        return self

    def skip(self, n):
        self.docs = self.docs[n:]
        return self

    def limit(self, n):
        self.docs = self.docs[:n]
        return self

    def __iter__(self):
        return iter(dict(d) for d in self.docs)


class FakeCollection:
    """Minimal pymongo collection. `down` fails everything; `fail_updates` fails only update_one."""

    def __init__(self):
        self.docs: list[dict] = []
        self.down = False
        self.fail_updates = False
        self.updates: list[tuple[dict, dict]] = []  # (filter, $set) of every update_one call

    def _check(self):
        if self.down:
            raise PyMongoError("mongo down")

    def create_index(self, *_a, **_k):
        self._check()

    def insert_one(self, doc):
        self._check()
        self.docs.append(dict(doc))

    def update_one(self, flt, update):
        self._check()
        if self.fail_updates:
            raise PyMongoError("update failed")
        self.updates.append((flt, update["$set"]))
        for doc in self.docs:
            if matches(doc, flt):
                doc.update(update["$set"])
                return SimpleNamespace(matched_count=1)
        return SimpleNamespace(matched_count=0)

    def count_documents(self, query):
        self._check()
        return sum(1 for d in self.docs if matches(d, query))

    def find(self, query):
        self._check()
        return FakeCursor(d for d in self.docs if matches(d, query))

    def find_one(self, query):
        self._check()
        return next((dict(d) for d in self.docs if matches(d, query)), None)


class FakeES:
    """Answers the reconciler's single terms+aggregation search from a {file_id: (docs, rejected)} table."""

    def __init__(self):
        self.counts: dict[str, tuple[int, int]] = {}
        self.down = False
        self.requests: list[dict] = []

    def search(self, *, index, size, query, aggs):
        self.requests.append({"index": index, "size": size, "query": query, "aggs": aggs})
        if self.down:
            raise EsConnectionError("es down")
        ids = query["terms"]["file.id"]
        buckets = [
            {"key": i, "doc_count": self.counts[i][0], "rejected": {"doc_count": self.counts[i][1]}}
            for i in ids if self.counts.get(i, (0, 0))[0] > 0
        ]
        return {"aggregations": {"by_file": {"buckets": buckets}}}

def hit(i: int, **src) -> dict:
    source = {"@timestamp": f"2026-11-21T23:{i % 60:02d}:00.000Z", "log": {"level": "INFO"}, "service": {"name": "ssh"},
              "host": {"name": "web-01"}, "user": {"name": "alice"}, "source": {"ip": "10.0.0.1"},
              "event": {"action": "login", "outcome": "success", "id": f"evt-{i}"}, "url": {"path": "/ssh"},
              "message": f"message {i}", "file": {"id": "a" * 32}}
    source.update(src)
    return {"_id": f"log{i:010d}", "_source": source}


class FakeSearchES:
    def __init__(self):
        self.hits: list[dict] = []
        self.total: int | None = None
        self.calls: list[dict] = []
        self.timeouts: list[float | None] = []
        self.down = False

    def options(self, **kw):
        self.timeouts.append(kw.get("request_timeout"))
        return self

    def search(self, **kw):
        self.calls.append(kw)
        if self.down:
            raise EsConnectionError("es down")
        query = kw["query"]
        if "ids" in query:
            wanted = set(query["ids"]["values"])
            found = [h for h in self.hits if h["_id"] in wanted]
            return {"took": 1, "hits": {"total": {"value": len(found), "relation": "eq"}, "hits": found}}
        start = kw.get("from_", 0)
        page = self.hits[start:start + kw["size"]]
        total = len(self.hits) if self.total is None else self.total
        return {"took": 7, "hits": {"total": {"value": total, "relation": "eq"}, "hits": page}}


class FakeHistory:
    def __init__(self):
        self.docs: list[dict] = []
        self.down = False

    def _check(self):
        if self.down:
            raise PyMongoError("mongo down")

    def create_index(self, *_a, **_k):
        self._check()

    def insert_one(self, doc):
        self._check()
        self.docs.append(dict(doc))

    def find(self, _query):
        self._check()
        return FakeCursor(self.docs)
