import os


def require_env(name: str) -> str:
    value = os.environ.get(name)  # noqa: TID251 - the one place that reads a required variable
    if not value:
        raise RuntimeError(f"Missing environment variable: {name}")
    return value