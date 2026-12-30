"""Create the first administrator from a local interactive terminal."""

from getpass import getpass
import sys
from uuid import uuid4

from pydantic import ValidationError
from sqlalchemy import select, text
from sqlalchemy.exc import SQLAlchemyError

from .auth import passwords
from .database import session_factory
from .models import Principal
from .schemas import PrincipalCreate
from .services.operations import audit


def bootstrap(sessions, data: PrincipalCreate) -> None:
    if data.role != "ADMIN" or data.password is None:
        raise ValueError("bootstrap requires a human administrator")
    with sessions.begin() as db:
        db.execute(text("SELECT pg_advisory_xact_lock(19517, 1)"))
        if db.scalar(select(Principal.id).where(Principal.role == "ADMIN").limit(1)):
            raise ValueError("An administrator already exists.")
        identifier = uuid4()
        db.add(Principal(id=identifier, username=data.username, role="ADMIN",
                         password_hash=passwords.hash(data.password.get_secret_value())))
        db.flush()
        audit(db, identifier, "ADMIN_BOOTSTRAPPED", "PRINCIPAL", identifier,
              "Interactive local bootstrap", current={"role": "ADMIN", "username": data.username})


def main() -> int:
    if not sys.stdin.isatty():
        print("Use an interactive terminal.", file=sys.stderr)
        return 1
    username = input("Administrator username: ")
    password = getpass("Password: ")
    if password != getpass("Repeat password: "):
        print("Passwords do not match.", file=sys.stderr)
        return 1
    try:
        data = PrincipalCreate(username=username, role="ADMIN", password=password)
        bootstrap(session_factory(), data)
    except ValidationError:
        print("Invalid username or password. Use a password of 12–128 characters.", file=sys.stderr)
        return 1
    except ValueError as error:
        print(str(error), file=sys.stderr)
        return 1
    except (SQLAlchemyError, KeyError):
        print("Bootstrap failed. Check the runtime database configuration.", file=sys.stderr)
        return 1
    print("Administrator created.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
