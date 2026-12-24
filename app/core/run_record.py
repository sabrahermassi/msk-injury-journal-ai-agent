"""What made an eval result: the question files, the code and the models. Saved in the results file of every eval that
CLAUDE.md requires, so an old number can be traced, and two runs can be checked before they are compared."""

import hashlib
import os
import subprocess
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from app.core.env import require_env

ROOT = Path(__file__).resolve().parents[2]
CODE = ("app", "pyproject.toml", "uv.lock")  # what an eval runs. Not eval/: each run adds a results file there
NO_VERSION = "version not recorded"  # the rerankers come from Hugging Face, not Ollama, so they have no digest here


def file_hashes(paths: Iterable[Path]) -> dict[str, str]:
    """The SHA-256 of each file's bytes by its path in the repository: the same as tests/fixed_evals.sha256."""
    files = sorted((ROOT / path).resolve() for path in paths)
    return {file.relative_to(ROOT).as_posix() if file.is_relative_to(ROOT) else file.name:
            hashlib.sha256(file.read_bytes()).hexdigest() for file in files}


def model_digests(names: list[str]) -> dict[str, str | None]:
    """Ollama's digest for each model name, so a model that changed under the same name shows up."""
    try:
        from ollama import Client  # noqa: TID251 - reads the model digests, not a model call

        listed = Client(host=require_env("OLLAMA_URL")).list().models
        found = {str(m.model): str(m.digest) for m in listed}
    except Exception:  # noqa: BLE001 - the digest is a note about the run, never a reason to stop it
        found = {}
    return {name: found.get(name) or found.get(f"{name}:latest") for name in names}


def git(*args: str) -> str | None:
    try:
        done = subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, timeout=5, check=True)
        return done.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None


def git_commit() -> str | None:
    return git("rev-parse", "HEAD")


def uncommitted_changes() -> bool | None:
    """True when the code that runs is not the code of the commit. None when git can't say."""
    changed = git("status", "--porcelain", "--", *CODE)
    return None if changed is None else bool(changed)


def run_record(question_files: Iterable[Path], rerankers: Iterable[str] = (), judge_model: str | None = None,
               answer_model: str | None = None) -> dict[str, Any]:
    """The hashes of the question files a run reads, the commit, and the models that are set, with their digests.

    Call it before the first question: a branch, a question file or a model that changes during the run is not what ran."""
    models = {name: os.environ.get(name) or None for name in ("LLM_MODEL", "EMBED_MODEL", "GUARD_MODEL")}  # noqa: TID251 - saved with the run; may be unset
    if judge_model:
        models["JUDGE_MODEL"] = judge_model
    if answer_model:
        models["ANSWER_MODEL"] = answer_model
    return {
        "question_files": file_hashes(question_files),
        "git_commit": git_commit(),
        "uncommitted_changes": uncommitted_changes(),
        "models": models,
        "model_digests": model_digests(sorted({name for name in models.values() if name})),
        "rerankers": {name: NO_VERSION for name in rerankers},
    }
