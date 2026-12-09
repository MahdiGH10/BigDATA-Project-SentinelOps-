"""Account management for operators (SCRUM-32):  flask --app app:create_app users --help

The password is read from a hidden prompt or from stdin (--password-stdin), never from an argument: arguments end up in the
shell history and in the process list. Nothing here prints a password or a hash.
"""
import sys

import click
from flask.cli import AppGroup

from . import users
from .access import ROLES

users_cli = AppGroup("users", help="Create and manage SentinelOps accounts.")


def _password(from_stdin: bool, *, confirm: bool = True) -> str:
    if from_stdin:
        return sys.stdin.readline().rstrip("\r\n")
    return click.prompt("Password", hide_input=True, confirmation_prompt=confirm)


def _run(action) -> None:
    try:
        action()
    except users.UserError as exc:
        raise click.ClickException(str(exc)) from exc
    except users.UsersUnavailable as exc:
        raise click.ClickException(str(exc)) from exc


password_option = click.option("--password-stdin", "from_stdin", is_flag=True,
                               help="Read the password from the first line of stdin instead of prompting.")


@users_cli.command("create")
@click.option("--username", required=True)
@click.option("--role", type=click.Choice(ROLES), required=True)
@password_option
def create(username: str, role: str, from_stdin: bool) -> None:
    """Create an account."""
    password = _password(from_stdin)
    _run(lambda: users.create_user(username, password, role))
    click.echo(f"Created {role} '{users.normalize_username(username)}'.")


@users_cli.command("set-password")
@click.option("--username", required=True)
@password_option
def set_password(username: str, from_stdin: bool) -> None:
    """Replace an account's password."""
    password = _password(from_stdin)
    _run(lambda: users.set_password(username, password))
    click.echo("Password updated.")


@users_cli.command("set-role")
@click.option("--username", required=True)
@click.option("--role", type=click.Choice(ROLES), required=True)
def set_role(username: str, role: str) -> None:
    """Change an account's role (applies to open sessions on their next request)."""
    _run(lambda: users.set_role(username, role))
    click.echo(f"Role of '{username}' is now {role}.")


@users_cli.command("deactivate")
@click.option("--username", required=True)
def deactivate(username: str) -> None:
    """Disable an account: its open sessions stop working on their next request."""
    _run(lambda: users.set_active(username, False))
    click.echo(f"'{username}' deactivated.")


@users_cli.command("activate")
@click.option("--username", required=True)
def activate(username: str) -> None:
    """Re-enable an account."""
    _run(lambda: users.set_active(username, True))
    click.echo(f"'{username}' activated.")


@users_cli.command("list")
def list_users() -> None:
    """List accounts (username, role, state). Hashes are never shown."""
    def show() -> None:
        for doc in users.list_all():
            state = "active" if doc.get("active") else "disabled"
            click.echo(f"{doc['username']}\t{doc['role']}\t{state}")
    _run(show)
