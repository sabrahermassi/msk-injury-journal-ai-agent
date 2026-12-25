"""The owner reads the audit log, 50 rows at a time, newest first.

    uv run --env-file .env python -m app.core.audit_report [--user <email>] [--from 2026-12-01] [--to 2026-12-31] [--page 2]
"""

import argparse
from datetime import date, datetime, time, timedelta

from app.core.accounts import terminal_user
from app.core.db import connect

PAGE = 50


def midnight(day: date) -> datetime:
    """When the day starts on this computer, like the printed times. The database may be in another timezone."""
    return datetime.combine(day, time.min).astimezone()


def read_rows(user_id: str | None, first: date | None, last: date | None, page: int) -> list[tuple[datetime, str | None, str, str | None, str, str]]:
    """One page. No user: every row, also those with no user (failed log ins, deleted accounts)."""
    with connect(with_vectors=False, read_limits=True) as conn:
        rows = conn.execute(
            "SELECT at, user_id, action, thing_id, result, request_id::text FROM audit_log"
            " WHERE (%(user)s::text IS NULL OR user_id = %(user)s)"
            " AND (%(start)s::timestamptz IS NULL OR at >= %(start)s)"
            " AND (%(end)s::timestamptz IS NULL OR at < %(end)s)"
            " ORDER BY at DESC, id DESC LIMIT %(limit)s OFFSET %(offset)s",
            {"user": user_id, "start": midnight(first) if first else None, "end": midnight(last + timedelta(days=1)) if last else None,
             "limit": PAGE, "offset": (page - 1) * PAGE},
        ).fetchall()
    return [(row[0], row[1], row[2], row[3], row[4], row[5]) for row in rows]


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="The audit log: who did what. Ids only.")
    parser.add_argument("--user", metavar="EMAIL", help="only this account's rows")
    parser.add_argument("--from", dest="first", type=date.fromisoformat, help="from this day (YYYY-MM-DD)")
    parser.add_argument("--to", dest="last", type=date.fromisoformat, help="up to and with this day")
    parser.add_argument("--page", type=int, default=1, help=f"{PAGE} rows a page")
    args = parser.parse_args(argv)
    if args.page < 1:
        parser.error("--page starts at 1")
    user_id = terminal_user(args.user, "--user") if args.user else None
    rows = read_rows(user_id, args.first, args.last, args.page)
    for at, user, action, thing, result, request_id in rows:
        print(f"{at.astimezone():%Y-%m-%d %H:%M:%S}  {user or '-'}  {action}  {thing or '-'}  {result}  {request_id}")
    if not rows:
        print("No rows.")
    elif len(rows) == PAGE:
        print(f"More rows: add --page {args.page + 1}")


if __name__ == "__main__":
    main()
