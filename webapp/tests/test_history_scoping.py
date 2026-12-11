"""Search history belongs to the signed-in user (SCRUM-32): two users never see each other's searches."""
from datetime import UTC, datetime, timedelta

import pytest
from fakes import FakeHistory, FakeSearchES, FakeUsers, hit, signed_in, use_users

from app import create_app
from app.access import ROLES
from app.config import Config
from app.services import search as search_mod

HTML = {"Accept": "text/html"}


class Cfg(Config):
    TESTING = True
    HISTORY_ASYNC = False


@pytest.fixture
def world(monkeypatch):
    fes, hist = FakeSearchES(), FakeHistory()
    fes.hits = [hit(1)]
    monkeypatch.setattr(search_mod, "es", lambda: fes)
    monkeypatch.setattr(search_mod, "mongo", lambda: {"search_history": hist})
    users = use_users(monkeypatch, FakeUsers())
    app = create_app(Cfg)

    def client(name, role="analyst"):
        return signed_in(app.test_client(), monkeypatch, role, username=name, users=users)

    return client, hist, app, monkeypatch


def queries(client) -> list[str]:
    return [item["query"] for item in client.get("/api/v1/search-history").get_json()["items"]]


def test_each_search_is_saved_under_the_signed_in_users_immutable_id(world):
    client, hist, _, _ = world
    alice, bob = client("alice"), client("bob")
    alice.get("/api/v1/logs?q=from-alice")
    bob.get("/api/v1/logs?q=from-bob")
    assert {d["query"]: d["user_id"] for d in hist.docs} == {
        "from-alice": str(alice.user["_id"]), "from-bob": str(bob.user["_id"])}


def test_two_signed_in_users_cannot_see_each_others_history(world):
    client, _, _, _ = world
    alice, bob = client("alice"), client("bob")
    alice.get("/api/v1/logs?q=alice-1")
    alice.get("/api/v1/logs?q=alice-2")
    bob.get("/api/v1/logs?q=bob-1")
    assert sorted(queries(alice)) == ["alice-1", "alice-2"]
    assert queries(bob) == ["bob-1"]


@pytest.mark.parametrize("role", ROLES)
def test_the_scope_is_the_same_for_every_role_nobody_reads_others_history(world, role):
    client, _, _, _ = world
    me, other = client("me", role), client("someone-else", "admin")
    other.get("/api/v1/logs?q=private")
    me.get("/api/v1/logs?q=mine")
    assert queries(me) == ["mine"]


def test_a_username_does_not_stand_in_for_the_id(world):
    """The key is the immutable ID: a new account that reuses a deleted account's username starts with an empty history."""
    client, hist, app, monkeypatch = world
    old = client("alice")
    old.get("/api/v1/logs?q=old-secret")
    users = FakeUsers()
    reborn = signed_in(app.test_client(), monkeypatch, "analyst", username="alice", users=users)
    assert reborn.user["_id"] != old.user["_id"]
    assert queries(reborn) == []


def test_entries_saved_before_sign_in_existed_belong_to_nobody(world):
    client, hist, _, _ = world
    hist.docs.append({"query": "legacy", "created_at": datetime.now(UTC)})  # no user_id, as written before SCRUM-32
    hist.docs.append({"user_id": None, "query": "null-owner", "created_at": datetime.now(UTC)})
    assert queries(client("alice")) == []


def test_the_response_never_exposes_owner_ids(world):
    client, _, _, _ = world
    alice = client("alice")
    alice.get("/api/v1/logs?q=x")
    (item,) = alice.get("/api/v1/search-history").get_json()["items"]
    assert "user_id" not in item and "_id" not in item


def test_the_limit_applies_to_my_entries_not_to_the_whole_collection(world):
    client, hist, _, _ = world
    alice, bob = client("alice"), client("bob")
    base = datetime(2026, 12, 1, tzinfo=UTC)
    for i in range(5):
        hist.docs.append({"user_id": str(alice.user["_id"]), "query": f"a{i}", "created_at": base + timedelta(minutes=i)})
    for i in range(10):  # bob's newer entries must not push alice's out of her top 3
        hist.docs.append({"user_id": str(bob.user["_id"]), "query": f"b{i}", "created_at": base + timedelta(hours=1, minutes=i)})
    assert [i["query"] for i in alice.get("/api/v1/search-history?limit=3").get_json()["items"]] == ["a4", "a3", "a2"]


def test_exports_and_non_recorded_calls_do_not_enter_anyones_history(world):
    client, hist, _, _ = world
    alice = client("alice")
    alice.get("/api/v1/logs/export?q=x")
    alice.get("/api/v1/logs?q=y&record=false")
    assert hist.docs == []


def test_the_history_page_needs_the_history_permission_and_a_session(world):
    client, _, app, _ = world
    assert app.test_client().get("/history", headers=HTML).status_code == 302
    assert client("alice").get("/history", headers=HTML).status_code == 200


def test_background_saving_keeps_the_owner(monkeypatch):
    fes, hist = FakeSearchES(), FakeHistory()
    monkeypatch.setattr(search_mod, "es", lambda: fes)
    monkeypatch.setattr(search_mod, "mongo", lambda: {"search_history": hist})
    app = create_app(type("Async", (Config,), {"TESTING": True, "HISTORY_ASYNC": True}))
    alice = signed_in(app.test_client(), monkeypatch, "analyst", username="alice")
    assert alice.get("/api/v1/logs?q=async").status_code == 200
    for _ in range(100):
        if hist.docs:
            break
        __import__("time").sleep(0.02)
    assert [d["user_id"] for d in hist.docs] == [str(alice.user["_id"])]
