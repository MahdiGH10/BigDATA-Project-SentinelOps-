"""Fakes for the search tests: an Elasticsearch that records the request it gets, and a tiny Mongo collection."""
from elastic_transport import ConnectionError as EsConnectionError
from pymongo.errors import PyMongoError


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


class _Cursor:
    def __init__(self, docs):
        self.docs = list(docs)

    def sort(self, key, direction):
        self.docs.sort(key=lambda d: d[key], reverse=direction < 0)
        return self

    def limit(self, n):
        self.docs = self.docs[:n]
        return self

    def __iter__(self):
        return iter(dict(d) for d in self.docs)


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
        return _Cursor(self.docs)
