"""Local state: registered repos, runs and approvals."""

import fcntl
import hashlib
import json
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path

from .config import LegionError

SCHEMA = """
CREATE TABLE IF NOT EXISTS repos (
    name TEXT PRIMARY KEY,
    slug TEXT NOT NULL UNIQUE,
    image TEXT NOT NULL,
    allow_hosts TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    repo TEXT NOT NULL REFERENCES repos(name),
    idea TEXT NOT NULL,
    issue INTEGER,
    issue_title TEXT,
    issue_body TEXT,
    status TEXT NOT NULL,
    vm TEXT NOT NULL,
    session_id TEXT NOT NULL,
    spec TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS approvals (
    repo TEXT NOT NULL,
    issue INTEGER NOT NULL,
    body_sha256 TEXT NOT NULL,
    approved_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
"""


class Status(StrEnum):
    REFINING = "refining"  # in conversation
    REVIEW = "review"  # spec drafted, waiting at the gate
    PUBLISHED = "published"
    DISCARDED = "discarded"


@dataclass
class Repo:
    name: str
    slug: str
    image: str
    allow_hosts: list[str] = field(default_factory=list)


@dataclass
class Run:
    id: int
    repo: str
    idea: str
    issue: int | None
    issue_title: str | None
    issue_body: str | None
    status: Status
    vm: str
    session_id: str
    spec: str | None
    created_at: str


def body_hash(body: str) -> str:
    """Hash an issue body, ignoring the line-ending changes GitHub makes."""
    return hashlib.sha256(body.replace("\r\n", "\n").strip().encode()).hexdigest()


class Store:
    def __init__(self, home: Path):
        self.home = home
        self.db = sqlite3.connect(home / "legion.db", autocommit=True)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)

    def add_repo(self, repo: Repo) -> None:
        try:
            self.db.execute(
                "INSERT INTO repos VALUES (?, ?, ?, ?)",
                (repo.name, repo.slug, repo.image, json.dumps(repo.allow_hosts)),
            )
        except sqlite3.IntegrityError:
            raise LegionError(f"{repo.name} ({repo.slug}) is already registered") from None

    def repos(self) -> list[Repo]:
        rows = self.db.execute("SELECT * FROM repos ORDER BY name")
        return [Repo(r["name"], r["slug"], r["image"], json.loads(r["allow_hosts"])) for r in rows]

    def repo(self, name: str | None) -> Repo:
        """Look up a repo; with no name, the only one registered."""
        repos = self.repos()
        if name is None:
            if len(repos) == 1:
                return repos[0]
            if repos:
                names = ", ".join(r.name for r in repos)
                raise LegionError(f"Choose a repo with --repo: {names}")
            raise LegionError("No repos registered. Run `legion repo add owner/name`.")
        for repo in repos:
            if name in (repo.name, repo.slug):
                return repo
        raise LegionError(f"No repo called {name}. See `legion repo list`.")

    def create_run(self, **values) -> Run:
        columns = ", ".join(values)
        marks = ", ".join("?" * len(values))
        cursor = self.db.execute(
            f"INSERT INTO runs ({columns}) VALUES ({marks})", tuple(values.values())
        )
        return self.run(cursor.lastrowid)

    def run(self, run_id: int) -> Run:
        row = self.db.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
        if row is None:
            raise LegionError(f"No run {run_id}. See `legion inbox`.")
        return self._run(row)

    def waiting(self) -> list[Run]:
        rows = self.db.execute(
            "SELECT * FROM runs WHERE status IN (?, ?) ORDER BY id",
            (Status.REFINING, Status.REVIEW),
        )
        return [self._run(row) for row in rows]

    def update(self, run: Run, **values) -> None:
        sets = ", ".join(f"{column} = ?" for column in values)
        self.db.execute(f"UPDATE runs SET {sets} WHERE id = ?", (*values.values(), run.id))
        for column, value in values.items():
            setattr(run, column, value)

    def approve(self, repo: str, issue: int, body: str) -> None:
        self.db.execute(
            "INSERT INTO approvals (repo, issue, body_sha256) VALUES (?, ?, ?)",
            (repo, issue, body_hash(body)),
        )

    @contextmanager
    def lock(self, run: Run):
        """Stop two terminals driving the same run."""
        locks = self.home / "locks"
        locks.mkdir(exist_ok=True)
        with open(locks / f"run-{run.id}", "w") as file:
            try:
                fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise LegionError(f"Run {run.id} is open in another terminal") from None
            yield

    @staticmethod
    def _run(row: sqlite3.Row) -> Run:
        return Run(**{**dict(row), "status": Status(row["status"])})
