"""Tests that need a real MongoDB: set MONGO_TEST_URL (CI provides a service container). Each test gets its own database."""
import os
import unittest
import uuid

URL = os.getenv("MONGO_TEST_URL")


def needs_mongo(cls):
    try:
        import pymongo  # noqa: F401
    except ImportError:
        return unittest.skip("pymongo is not installed")(cls)
    return unittest.skipUnless(URL, "set MONGO_TEST_URL to run the MongoDB tests")(cls)


class MongoCase(unittest.TestCase):
    def setUp(self):
        from pymongo import MongoClient
        self.client = MongoClient(URL, serverSelectionTimeoutMS=3000)
        self.name = f"test_{uuid.uuid4().hex[:12]}"
        self.db = self.client[self.name]
        self.addCleanup(self.client.close)
        self.addCleanup(self.client.drop_database, self.name)
