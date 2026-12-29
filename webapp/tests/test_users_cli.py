"""Account management commands (SCRUM-32): `flask users ...`."""
import pytest
from fakes import PASSWORD, FakeUsers, use_users

from app import create_app
from app import users as users_mod
from app.config import Config


@pytest.fixture
def cli(monkeypatch):
    users = use_users(monkeypatch, FakeUsers())
    runner = create_app(type("Cfg", (Config,), {"TESTING": True})).test_cli_runner()

    def run(*args, input=None):
        return runner.invoke(args=["users", *args], input=input)

    return run, users


def create(run, username="alice", role="admin", password=PASSWORD):
    return run("create", "--username", username, "--role", role, "--password-stdin", input=password + "\n")


def test_create_stores_an_argon2id_hash_and_prints_neither_password_nor_hash(cli):
    run, users = cli
    result = create(run)
    assert result.exit_code == 0 and "Created admin 'alice'" in result.output
    (doc,) = users.docs
    assert doc["password_hash"].startswith("$argon2id$") and PASSWORD not in doc["password_hash"]
    assert doc["username"] == "alice" and doc["role"] == "admin" and doc["active"] is True and doc["_id"]
    assert PASSWORD not in result.output and "$argon2" not in result.output
    assert users_mod.verify_password(doc["password_hash"], PASSWORD)


def test_create_can_prompt_twice_with_hidden_input(cli):
    run, users = cli
    result = run("create", "--username", "bob", "--role", "auditor", input=f"{PASSWORD}\n{PASSWORD}\n")
    assert result.exit_code == 0 and users.docs[0]["role"] == "auditor"
    assert PASSWORD not in result.output  # hidden prompt: the echo is off


def test_the_prompt_rejects_two_different_passwords(cli):
    run, users = cli
    result = run("create", "--username", "bob", "--role", "auditor", input=f"{PASSWORD}\n{PASSWORD}x\nnope\nnope\nnope\n")
    assert result.exit_code != 0 and users.docs == []


def test_a_username_is_stored_lower_case_and_trimmed(cli):
    run, users = cli
    assert create(run, "  Alice.B ").exit_code == 0 and users.docs[0]["username"] == "alice.b"


def test_a_duplicate_username_is_refused_whatever_its_case(cli):
    run, users = cli
    create(run, "alice")
    result = create(run, "ALICE")
    assert result.exit_code == 1 and "already exists" in result.output and len(users.docs) == 1


@pytest.mark.parametrize("password", ["", "short", "x" * 11, "x" * 257])
def test_weak_or_oversized_passwords_are_refused(cli, password):
    run, users = cli
    result = create(run, password=password)
    assert result.exit_code == 1 and "password must have" in result.output and users.docs == []


@pytest.mark.parametrize("username", ["", "ab", "-bad", "has space", "semi;colon", "é" * 5, "a" * 65])
def test_bad_usernames_are_refused(cli, username):
    run, users = cli
    result = create(run, username)
    assert result.exit_code != 0 and users.docs == []


def test_an_unknown_role_is_refused(cli):
    run, users = cli
    result = run("create", "--username", "mallory", "--role", "root", "--password-stdin", input=PASSWORD + "\n")
    assert result.exit_code == 2 and users.docs == []


def test_set_password_replaces_the_hash_and_the_old_password_stops_working(cli):
    run, users = cli
    create(run)
    new = "a completely different passphrase"
    result = run("set-password", "--username", "alice", "--password-stdin", input=new + "\n")
    assert result.exit_code == 0 and new not in result.output
    stored = users.docs[0]["password_hash"]
    assert users_mod.verify_password(stored, new) and not users_mod.verify_password(stored, PASSWORD)
    assert users.docs[0]["password_changed_at"]


def test_set_password_for_an_unknown_user_fails(cli):
    run, _ = cli
    result = run("set-password", "--username", "ghost", "--password-stdin", input=PASSWORD + "\n")
    assert result.exit_code == 1 and "unknown user" in result.output


def test_deactivate_activate_and_set_role(cli):
    run, users = cli
    create(run, role="analyst")
    assert run("deactivate", "--username", "alice").exit_code == 0 and users.docs[0]["active"] is False
    assert run("activate", "--username", "alice").exit_code == 0 and users.docs[0]["active"] is True
    assert run("set-role", "--username", "alice", "--role", "auditor").exit_code == 0 and users.docs[0]["role"] == "auditor"
    assert run("set-role", "--username", "alice", "--role", "root").exit_code == 2


def test_list_shows_names_roles_and_state_but_never_hashes(cli):
    run, users = cli
    create(run, "alice", "admin")
    create(run, "bob", "auditor")
    run("deactivate", "--username", "bob")
    result = run("list")
    assert result.output.splitlines() == ["alice\tadmin\tactive", "bob\tauditor\tdisabled"]
    assert "$argon2" not in result.output


def test_a_mongo_outage_is_reported_cleanly(cli):
    run, users = cli
    users.down = True
    result = create(run)
    assert result.exit_code == 1 and "MongoDB is unavailable" in result.output and "Traceback" not in result.output


def test_the_new_account_can_sign_in(monkeypatch):
    users = use_users(monkeypatch, FakeUsers())
    app = create_app(type("Cfg", (Config,), {"TESTING": True}))
    assert app.test_cli_runner().invoke(args=["users", "create", "--username", "carol", "--role", "analyst",
                                              "--password-stdin"], input=PASSWORD + "\n").exit_code == 0
    client = app.test_client()
    token = client.get("/api/v1/auth/session").get_json()["csrf_token"]
    response = client.post("/api/v1/auth/login", json={"username": "carol", "password": PASSWORD},
                           headers={"X-CSRF-Token": token})
    assert response.status_code == 200 and response.get_json()["user"]["role"] == "analyst" and len(users.docs) == 1


# ---- the store functions the commands rest on ------------------------------------------------------------------------
def test_an_invalid_role_is_refused_before_anything_is_stored(cli):
    _, users = cli
    with pytest.raises(users_mod.UserError, match="role must be one of"):
        users_mod.create_user("alice", PASSWORD, "root")
    assert users.docs == []


@pytest.mark.parametrize("call", [
    lambda: users_mod.list_all(),
    lambda: users_mod.set_active("alice", False),
    lambda: users_mod.set_password("alice", PASSWORD),
])
def test_every_store_function_reports_a_mongo_outage_the_same_way(cli, call):
    _, users = cli
    users.down = True
    with pytest.raises(users_mod.UsersUnavailable):
        call()


def test_a_failed_hash_upgrade_never_breaks_the_sign_in(cli, caplog):
    _, users = cli
    weak = users_mod.PasswordHasher(time_cost=1, memory_cost=8, parallelism=1).hash(PASSWORD)
    users.down = True
    with caplog.at_level("WARNING", logger="app.users"):
        users_mod.upgrade_hash_if_needed("0" * 24, weak, PASSWORD)  # must not raise
        users_mod.upgrade_hash_if_needed("not-an-object-id", weak, PASSWORD)
    assert caplog.text.count("could not upgrade a password hash") == 2
