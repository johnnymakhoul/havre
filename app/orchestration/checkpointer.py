# © 2024 Thoughtworks, Inc. | Licensed under the Apache License, Version 2.0  | See LICENSE.md file for permissions.
"""Where orchestrated runs keep their state between steps: a SQLite file of its
own, next to the app's data, so runs survive restarts and the file can be
deleted without losing project data."""
import os
import sqlite3

from langgraph.checkpoint.sqlite import SqliteSaver

CHECKPOINTS_FILE = "orchestrator_checkpoints.db"


def checkpoints_path(data_persistence_path: str) -> str:
    """The checkpoint file in the folder of the app's data file."""
    folder = os.path.dirname(os.path.abspath(data_persistence_path))
    return os.path.join(folder, CHECKPOINTS_FILE)


def sqlite_checkpointer(path: str) -> SqliteSaver:
    folder = os.path.dirname(os.path.abspath(path))
    os.makedirs(folder, exist_ok=True)
    # One connection shared by the request threads; SqliteSaver locks around it.
    connection = sqlite3.connect(path, check_same_thread=False)
    saver = SqliteSaver(connection)
    saver.setup()
    return saver
