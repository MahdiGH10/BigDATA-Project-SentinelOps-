import os
import uuid

import pytest

# Unit tests mock ES/Mongo/Redis: skip the real boot-time connectivity probe (it would wait on timeouts).
os.environ.setdefault("STARTUP_CHECK", "0")

MONGO_TEST_URL = os.getenv("MONGO_TEST_URL")


@pytest.fixture
def mongo_db(monkeypatch):
    """A real, empty MongoDB database for one test, dropped afterwards. Skipped when MONGO_TEST_URL is not set.

    Fakes cannot honour atomic updates, positional operators or aggregation semantics, which is exactly what the alerting,
    ML-monitoring and reporting code relies on, so that code is tested against the real thing."""
    if not MONGO_TEST_URL:
        pytest.skip("set MONGO_TEST_URL to run the real-MongoDB tests")
    from pymongo import MongoClient
    client = MongoClient(MONGO_TEST_URL, serverSelectionTimeoutMS=3000)
    name = f"test_{uuid.uuid4().hex[:12]}"
    db = client[name]
    from app.routes import pages
    from app.services import alerts, incidents, ml_monitor, reports
    for module in (alerts, incidents, ml_monitor, reports, pages):
        monkeypatch.setattr(module, "mongo", lambda db=db: db)
    yield db
    client.drop_database(name)
    client.close()
