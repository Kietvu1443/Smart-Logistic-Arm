"""Local PostgreSQL connection settings. Passwords come from the environment."""

import os

from sqlalchemy import URL


def database_url(*, test: bool = False, migrate: bool = False) -> URL:
    role = "migration" if migrate else "runtime"
    port_name = "KILO_DB_TEST_PORT" if test else "KILO_DB_PORT"
    return URL.create(
        "postgresql+psycopg",
        username="kilo_migrate" if migrate else "kilo_runtime",
        password=os.environ[f"KILO_DB_{role.upper()}_PASSWORD"],
        host=os.environ.get("KILO_DB_HOST", "127.0.0.1"),
        port=int(os.environ.get(port_name, "55433" if test else "55432")),
        database="kilo_arm_test" if test else "kilo_arm_dev",
    )
