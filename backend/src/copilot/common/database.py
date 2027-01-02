"""The database of the running app, for the dependencies of every feature."""

from typing import Annotated

from fastapi import Depends, Request

from copilot.core.db import Database


def get_database(request: Request) -> Database:
    """The pool that the app factory put into `app.state`."""
    database: Database = request.app.state.database
    return database


DatabaseDep = Annotated[Database, Depends(get_database)]
