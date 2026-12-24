"""Applies the numbered SQL files in app/core/migrations/, each one once, and records them in schema_migrations.

Forward only: a mistake is fixed by a new file, never by editing one that was applied.
"""

import hashlib
import re
from dataclasses import dataclass
from pathlib import Path

import psycopg

MIGRATIONS = Path(__file__).with_name("migrations")
FILE_NAME = re.compile(r"(\d{3})_\w+\.sql")
LOCK_ID = 4_218_001  # any fixed number that nothing else in this database locks

RECORD_TABLE = """
CREATE TABLE IF NOT EXISTS schema_migrations (
    number      INTEGER PRIMARY KEY,
    fingerprint TEXT NOT NULL,
    applied_at  TIMESTAMPTZ NOT NULL DEFAULT now()
)
"""


@dataclass(frozen=True)
class Migration:
    number: int
    name: str
    sql: str
    fingerprint: str  # SHA-256 of the file


def read_migrations(folder: Path = MIGRATIONS) -> list[Migration]:
    """The migration files, in number order. Refuses a badly named file, and two files with one number."""
    found: dict[int, Migration] = {}
    for path in sorted(p for p in folder.iterdir() if p.suffix.lower() == ".sql"):  # .SQL too, so it is refused, not skipped
        match = FILE_NAME.fullmatch(path.name)
        if match is None:
            raise ValueError(f"{path.name} is not a migration name: use three digits, _ and a name, like 002_login.sql")
        number, content = int(match.group(1)), path.read_bytes()
        if number in found:
            raise ValueError(f"{found[number].name} and {path.name} have the same number: give the newer one the next free number")
        found[number] = Migration(number, path.name, content.decode("utf-8"), hashlib.sha256(content).hexdigest())
    return list(found.values())


def migrate(conn: psycopg.Connection, folder: Path = MIGRATIONS) -> None:
    """Apply the files this database does not have yet. Each one commits together with its record, or not at all.

    The connection must be in autocommit mode, so that each file gets its own transaction. It keeps the lock until
    it closes: a second run waits for everything the first one does on its connection.
    """
    if not conn.autocommit:
        raise ValueError("migrate needs a connection in autocommit mode")
    migrations = read_migrations(folder)
    conn.execute("SELECT pg_advisory_lock(%s)", (LOCK_ID,))
    conn.execute(RECORD_TABLE)
    applied: dict[int, str] = dict(conn.execute("SELECT number, fingerprint FROM schema_migrations").fetchall())

    changed = [m.name for m in migrations if m.number in applied and applied[m.number] != m.fingerprint]
    if changed:
        raise ValueError(f"{', '.join(changed)} changed after it was applied to this database. "
                         "Put the file back as it was, and make the change in a new migration.")
    unknown = sorted(applied.keys() - {m.number for m in migrations})
    if unknown:
        print(f"Warning: this database is newer than the code. It has migrations with no file: {', '.join(map(str, unknown))}.")

    for migration in migrations:
        if migration.number in applied:
            continue
        with conn.transaction():
            conn.execute(migration.sql)  # our own trusted file, never user input
            conn.execute("INSERT INTO schema_migrations (number, fingerprint) VALUES (%s, %s)",
                         (migration.number, migration.fingerprint))
        print(f"Applied {migration.name}")
