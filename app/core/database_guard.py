"""Which database may a run touch? The evals run only on a *_eval database, the tests only on a *_test one.

Both write and delete rows, and an eval reads whole notes, so neither may ever reach the real journal.
"""

import os
import re
from collections.abc import Mapping

import psycopg
from psycopg.conninfo import conninfo_to_dict

DATABASE_URLS = ("DATABASE_URL", "READER_DATABASE_URL", "ADMIN_DATABASE_URL")
MAX_NAME_BYTES = 63  # Postgres cuts a longer name, so its ending would be lost and another database opened


def ends_in(name: str, suffix: str) -> bool:
    return name.endswith(suffix) and len(name.encode()) <= MAX_NAME_BYTES


def name_problem(key: str, url: str, suffix: str) -> str | None:
    """Why this URL is refused, or None. Never shows the URL: it holds a password."""
    try:
        name = str(conninfo_to_dict(url).get("dbname") or "")  # the name psycopg connects to, ?dbname= included
    except psycopg.ProgrammingError:
        return f"{key} is not a valid database URL"
    if not re.fullmatch(r"[\w-]+", name):  # empty, or a "/" in the password moved part of it into the name
        return f"{key} has no plain database name"
    return None if ends_in(name, suffix) else f"{key} names the database {name!r}"


def require_eval_database(env: Mapping[str, str] = os.environ, reader: bool = False) -> str:  # noqa: TID251 - the tests pass their own
    """Stop unless every database URL that is set names the same *_eval database. Returns its name.

    reader=True: READER_DATABASE_URL must be set too, for an eval whose agent uses askDatabase.
    """
    needed = {"DATABASE_URL", "READER_DATABASE_URL"} if reader else {"DATABASE_URL"}
    problems = [f"{key} is not set" for key in DATABASE_URLS if key in needed and not env.get(key)]
    urls = {key: env[key] for key in DATABASE_URLS if env.get(key)}
    problems += [problem for key, url in urls.items() if (problem := name_problem(key, url, "_eval"))]
    names = set() if problems else {str(conninfo_to_dict(url)["dbname"]) for url in urls.values()}
    if len(names) > 1:
        problems.append(f"the URLs name different databases: {', '.join(sorted(names))}")
    if problems:
        raise SystemExit(
            f"The evals run only on an eval database, whose name ends in _eval, never on your real notes. {'; '.join(problems)}.\n"
            "Use --env-file .env.eval. README.md, \"Eval database\", says how to create the database and that file."
        )
    return names.pop()
