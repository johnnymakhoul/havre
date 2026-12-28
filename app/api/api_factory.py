# © 2024 Thoughtworks, Inc. | Licensed under the Apache License, Version 2.0  | See LICENSE.md file for permissions.
from fastapi import FastAPI

from factory.service import Factory


class ApiFactory:
    """What the factory is doing. Read-only on purpose: builds are approved in
    Discord, where it is known who approves."""

    def __init__(self, app: FastAPI, factory: Factory):
        # Not async: it reads the database, so it runs in a worker thread.
        @app.get("/api/factory")
        def get_factory():
            return factory.overview()
