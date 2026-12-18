"""Synchronous persistence entry point for the backend."""

from fastapi import Request
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from .config import database_url


def session_factory(*, test: bool = False) -> sessionmaker:
    engine = create_engine(database_url(test=test), pool_pre_ping=True, hide_parameters=True)
    return sessionmaker(engine)


def request_session(request: Request):
    with request.app.state.sessions() as session:
        yield session
