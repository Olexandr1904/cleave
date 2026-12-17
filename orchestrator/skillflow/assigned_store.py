"""AssignedStore: each project's To do list (the operator's assigned tickets Cleave does not take), its hidden
tickets and its last read, in reviewer.db. Written by the assigned poll, read by the Tickets view, claimed by its Take."""
from __future__ import annotations

import json
import logging
import sqlite3
import threading
from dataclasses import asdict, dataclass

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class AssignedTicket:
    key: str
    summary: str
    status: str
    priority: str
    issue_type: str
    url: str
    labels: tuple[str, ...]
    offers: tuple[str, ...]   # repo ids Take may label for, in order; empty when `blocked`
    blocked: str = ""         # the repo id the ticket is labelled for that is not eligible, else ""


@dataclass(frozen=True)
class AssignedRead:
    read_at: str   # the last successful read; "" when none
    error: str     # the last read's error, "" when it succeeded


class AssignedStore:
    """On reviewer.db's autocommit connection (connect() uses isolation_level=None)."""

    def __init__(self, conn: sqlite3.Connection):
        self._conn = conn
        self._lock = threading.Lock()
        self._claimed: dict[tuple[str, str], int] = {}   # a claimed ticket's position, for its restore

    def replace(self, project: str, tickets: list[AssignedTicket], now: str) -> None:
        with self._lock:
            self._conn.execute("BEGIN")
            try:
                self._conn.execute("DELETE FROM assigned_tickets WHERE project = ?", (project,))
                self._conn.executemany(
                    "INSERT INTO assigned_tickets (project, key, position, data) VALUES (?, ?, ?, ?)",
                    [(project, t.key, i, _dump(t)) for i, t in enumerate(tickets)])
                self._set_read(project, now, now, "")
                self._conn.execute("COMMIT")
            except BaseException:
                self._conn.execute("ROLLBACK")
                raise

    def failed(self, project: str, error: str, now: str) -> None:
        """The last read failed: the list and the last successful read's time are kept."""
        with self._lock:
            found = self._conn.execute("SELECT read_at FROM assigned_reads WHERE project = ?", (project,)).fetchone()
            self._set_read(project, found[0] if found else "", now, error)

    def listed(self, project: str) -> list[AssignedTicket]:
        rows = self._conn.execute(
            "SELECT key, data FROM assigned_tickets WHERE project = ? ORDER BY position", (project,)).fetchall()
        return [t for t in (_readable(project, key, data) for key, data in rows) if t is not None]

    def read_of(self, project: str) -> AssignedRead | None:
        found = self._conn.execute(
            "SELECT read_at, error FROM assigned_reads WHERE project = ?", (project,)).fetchone()
        return None if found is None else AssignedRead(*found)

    def forget(self, project: str) -> None:
        """The project has no To do column any more: its list, its hidden tickets and its read go."""
        with self._lock:
            self._conn.execute("DELETE FROM assigned_tickets WHERE project = ?", (project,))
            self._conn.execute("DELETE FROM hidden_tickets WHERE project = ?", (project,))
            self._conn.execute("DELETE FROM assigned_reads WHERE project = ?", (project,))

    def projects(self) -> list[str]:
        return [row[0] for row in self._conn.execute("SELECT project FROM assigned_reads ORDER BY project")]

    def claim(self, project: str, key: str) -> AssignedTicket | None:
        """Delete the ticket's row and return it, in one statement: of two presses only one gets it."""
        with self._lock:
            found = self._conn.execute(
                "DELETE FROM assigned_tickets WHERE project = ? AND key = ? RETURNING position, data",
                (project, key)).fetchone()
            if found is None:
                return None
            self._claimed[(project, key)] = found[0]
            return _readable(project, key, found[1])

    def restore(self, project: str, ticket: AssignedTicket) -> None:
        """Put a claimed ticket back at its position (a later replace may have changed the list: then it goes last)."""
        with self._lock:
            position = self._claimed.pop((project, ticket.key), None)
            if position is None:
                position = (self._conn.execute(
                    "SELECT COALESCE(MAX(position), -1) + 1 FROM assigned_tickets WHERE project = ?",
                    (project,)).fetchone()[0])
            self._conn.execute(
                "INSERT OR IGNORE INTO assigned_tickets (project, key, position, data) VALUES (?, ?, ?, ?)",
                (project, ticket.key, position, _dump(ticket)))

    def hide(self, project: str, key: str, now: str) -> bool:
        """Move a listed ticket out of the list into the hidden ones, in one transaction against a poll's replace.
        False when it is not listed."""
        with self._lock:
            self._conn.execute("BEGIN")
            try:
                found = self._conn.execute(
                    "DELETE FROM assigned_tickets WHERE project = ? AND key = ? RETURNING data",
                    (project, key)).fetchone()
                if found is not None:
                    self._conn.execute(
                        "INSERT OR REPLACE INTO hidden_tickets (project, key, data, hidden_at) VALUES (?, ?, ?, ?)",
                        (project, key, found[0], now))
                self._conn.execute("COMMIT")
            except BaseException:
                self._conn.execute("ROLLBACK")
                raise
            return found is not None

    def unhide(self, project: str, key: str) -> bool:
        """Forget a hidden ticket (the next poll lists it again). False when it was not hidden."""
        with self._lock:
            found = self._conn.execute(
                "DELETE FROM hidden_tickets WHERE project = ? AND key = ? RETURNING key", (project, key)).fetchone()
        return found is not None

    def prune_hidden(self, project: str, keep: set[str]) -> None:
        """Forget the project's hidden tickets not in `keep`, the keys its tracker still lists: one done, reassigned
        or out of To Do would never come back to unhide."""
        with self._lock:
            gone = [(project, key) for (key,) in self._conn.execute(
                "SELECT key FROM hidden_tickets WHERE project = ?", (project,)).fetchall() if key not in keep]
            self._conn.executemany("DELETE FROM hidden_tickets WHERE project = ? AND key = ?", gone)

    def hidden(self, project: str) -> list[AssignedTicket]:
        rows = self._conn.execute(
            "SELECT key, data FROM hidden_tickets WHERE project = ? ORDER BY hidden_at, key", (project,)).fetchall()
        return [t for t in (_readable(project, key, data) for key, data in rows) if t is not None]

    def hidden_keys(self, project: str) -> set[str]:
        return {row[0] for row in self._conn.execute("SELECT key FROM hidden_tickets WHERE project = ?", (project,))}

    def _set_read(self, project: str, read_at: str, now: str, error: str) -> None:
        self._conn.execute(
            "INSERT INTO assigned_reads (project, read_at, error, updated_at) VALUES (?, ?, ?, ?) "
            "ON CONFLICT (project) DO UPDATE SET read_at = excluded.read_at, error = excluded.error, "
            "updated_at = excluded.updated_at", (project, read_at, error, now))


def _dump(ticket: AssignedTicket) -> str:
    data = asdict(ticket)
    del data["key"]
    return json.dumps(data)


def _readable(project: str, key: str, data: str) -> AssignedTicket | None:
    # One damaged row must not take the column down.
    try:
        fields = json.loads(data)
        return AssignedTicket(key=key, **{**fields, "labels": tuple(fields["labels"]),
                                          "offers": tuple(fields["offers"])})
    except (ValueError, TypeError, KeyError) as e:
        logger.warning("Assigned ticket %s of %s not read: %s", key, project, type(e).__name__)
        return None
