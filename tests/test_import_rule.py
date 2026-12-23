"""An earlier project never imports a later one, except where CLAUDE.md ("Layout") says so."""

import ast
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[1]
ORDER = ["core", "semantic_search", "ask_notes", "rag_evals", "agent", "redesign", "journal"]
# A file, or a folder ending in "/", and the later projects it may import. Same list as in CLAUDE.md.
EXCEPTIONS = {
    "app/ask_notes/best_search.py": {"rag_evals"},
    "app/ask_notes/evaluation/": {"rag_evals"},
    "app/agent/golden_run.py": {"redesign"},
    "app/core/contract.py": {"ask_notes", "agent", "journal"},
}


def imported_modules(path: Path, root: Path) -> list[tuple[int, str]]:
    """Every module the file imports, with its line, also inside functions. `from app import x` counts as app.x."""
    package = path.relative_to(root).parent.parts
    found: list[tuple[int, str]] = []
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            found += [(node.lineno, alias.name) for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            start = package[: len(package) - node.level + 1] if node.level else ()
            module = ".".join([*start, *([node.module] if node.module else [])])
            found += [(node.lineno, f"{module}.{alias.name}") for alias in node.names]
    return found


def problems(root: Path, exceptions: dict[str, set[str]]) -> list[str]:
    """Each import of a later project that no exception covers, then each exception that no import uses."""
    found: list[str] = []
    unused = {(place, project) for place, projects in exceptions.items() for project in projects}
    for path in sorted((root / "app").rglob("*.py")):
        name = path.relative_to(root).as_posix()
        project = name.split("/")[1]
        if project not in ORDER:  # app/api.py and the other files directly in app/ start the app: they may import all
            continue
        for line, module in imported_modules(path, root):
            parts = module.split(".")
            if parts[0] != "app" or len(parts) < 2 or parts[1] not in ORDER or ORDER.index(parts[1]) <= ORDER.index(project):
                continue
            allowed = {(place, parts[1]) for place, projects in exceptions.items() if parts[1] in projects
                       and (name.startswith(place) if place.endswith("/") else name == place)}
            unused -= allowed
            if not allowed:
                found.append(f"{name}:{line} imports the later project {parts[1]}. Move the shared code to app/core/, "
                             "or ask the owner for an exception.")
    return found + [f"{place} no longer imports {project}: remove the exception here and in CLAUDE.md."
                    for place, project in sorted(unused)]


def test_no_project_imports_a_later_one() -> None:
    found = problems(ROOT, EXCEPTIONS)
    assert not found, "\n".join(found)


def test_every_project_folder_has_a_place_in_the_order() -> None:
    folders = {p.parent.relative_to(ROOT / "app").parts[0] for p in (ROOT / "app").glob("*/**/*.py")}
    assert folders == set(ORDER), "Add a new project to ORDER, or the rule does not check it."


def test_claude_md_names_the_same_exceptions() -> None:
    text = (ROOT / "CLAUDE.md").read_text(encoding="utf-8")
    listed = text.split("The only exceptions:\n", 1)[1].split("\n- ", 1)[0]
    named = {line.split("`")[1] for line in listed.splitlines() if line.startswith("  - `app/")}
    assert named == set(EXCEPTIONS)


# ---------- the check itself, on made-up files ----------

@pytest.mark.parametrize("code", [
    "from app.agent.tools import x",
    "import app.agent.tools",
    "from app import agent",
    "from ..agent import tools",
    "def f():\n    from app.agent import tools",
])
def test_an_import_of_a_later_project_fails(tmp_path: Path, code: str) -> None:
    file = tmp_path / "app" / "ask_notes" / "answer.py"
    file.parent.mkdir(parents=True)
    file.write_text(code, encoding="utf-8")
    (found,) = problems(tmp_path, {})
    assert found.startswith("app/ask_notes/answer.py:") and "app/core/" in found and "ask the owner" in found
    assert problems(tmp_path, {"app/ask_notes/answer.py": {"agent"}}) == []
    assert len(problems(tmp_path, {"app/ask_notes/answer.py": {"journal"}})) == 2  # another project: not covered, and unused


def test_an_import_of_an_earlier_project_passes(tmp_path: Path) -> None:
    file = tmp_path / "app" / "agent" / "tools.py"
    file.parent.mkdir(parents=True)
    file.write_text("import json\nimport app\nfrom app.ask_notes.answer import ask\nfrom . import memory", encoding="utf-8")
    assert problems(tmp_path, {}) == []


def test_an_unused_exception_fails(tmp_path: Path) -> None:
    (found,) = problems(tmp_path, {"app/ask_notes/": {"rag_evals"}})
    assert "remove the exception" in found


def test_the_retrievers_load_without_the_reranker_library() -> None:
    """sentence_transformers takes seconds to load, so it loads only when MiniLM is used. A new process: pytest may have it."""
    code = "import sys, app.rag_evals.retrievers; sys.exit('sentence_transformers' in sys.modules)"
    assert subprocess.run([sys.executable, "-c", code], cwd=ROOT, check=False).returncode == 0
