"""The one check that keeps every eval off the real notes, and the proof that every eval script calls it."""

import ast
from functools import cache
from pathlib import Path

import pytest

from app.agent.injection_eval import READ_TOOLS
from app.agent.tools import default_registry
from app.core.database_guard import require_eval_database

EVAL = "postgresql://u:secret@localhost/injury_eval"
REAL = "postgresql://u:secret@localhost/injury_ai"


# ---------- the check ----------

def test_an_eval_database_is_allowed_and_its_name_returned() -> None:
    assert require_eval_database({"DATABASE_URL": EVAL}) == "injury_eval"
    all_three = {"DATABASE_URL": EVAL, "READER_DATABASE_URL": EVAL, "ADMIN_DATABASE_URL": EVAL}
    assert require_eval_database(all_three, reader=True) == "injury_eval"
    assert require_eval_database({"DATABASE_URL": f"{REAL}?dbname=injury_eval"}) == "injury_eval"


@pytest.mark.parametrize("url", [
    REAL,
    f"{EVAL}?dbname=injury_ai",  # psycopg connects to the query's name, not the path's
    "postgresql://u:secret@localhost",
    "postgresql://[secret",
    "postgresql://u:a/secret@localhost/injury_eval",
    "postgresql://u:secret@localhost/" + "a" * 63 + "_eval",  # Postgres would cut the ending off
])
@pytest.mark.parametrize("key", ["DATABASE_URL", "READER_DATABASE_URL", "ADMIN_DATABASE_URL"])
def test_any_other_database_is_refused_with_how_to_fix_it(key: str, url: str) -> None:
    with pytest.raises(SystemExit) as stopped:
        require_eval_database({"DATABASE_URL": EVAL, "READER_DATABASE_URL": EVAL, "ADMIN_DATABASE_URL": EVAL, key: url})
    said = str(stopped.value)
    assert key in said and "ends in _eval" in said and "README.md" in said and "secret" not in said


def test_the_urls_must_name_the_same_database() -> None:
    with pytest.raises(SystemExit, match="different databases: a_eval, b_eval"):
        require_eval_database({"DATABASE_URL": "postgresql://u@h/a_eval", "READER_DATABASE_URL": "postgresql://r@h/b_eval"})


def test_a_missing_url_is_refused() -> None:
    with pytest.raises(SystemExit, match="DATABASE_URL is not set"):
        require_eval_database({})
    with pytest.raises(SystemExit, match="READER_DATABASE_URL is not set"):
        require_eval_database({"DATABASE_URL": EVAL}, reader=True)


# From a script's main(), follow every name it uses, and see if one opens a database. Nothing runs.
# It follows too much rather than too little (a class counts as all its methods), so a new eval can't slip through.

APP = Path(__file__).parents[2] / "app"
# Not evals: the app's own commands, for the real database. (agent.tools only prints the list of tools.)
APP_SCRIPTS = {"app.agent.agent", "app.agent.chat", "app.agent.mcp_server", "app.agent.tools", "app.ask_notes.setup_db",
               "app.core.query_log_report", "app.core.audit_report", "app.core.accounts"}
FAKE_READERS = {"app.agent.injection_eval"}  # its note tools are fakes: see the test below
EXCEPTIONS = {"app.redesign.measure_data"}  # measures the owner's real notes on purpose; only the owner runs it
Node = tuple[str, str]  # module, name


@cache
def tree(module: str) -> ast.Module | None:
    path = APP.parent.joinpath(*module.split(".")).with_suffix(".py")
    return ast.parse(path.read_text(encoding="utf-8")) if path.exists() else None


@cache
def names(module: str) -> tuple[dict[str, list[ast.stmt]], dict[str, Node]]:
    """What the module defines at its top level, and what each imported name stands for ("" = the module itself)."""
    defined: dict[str, list[ast.stmt]] = {}
    imported: dict[str, Node] = {}
    found = tree(module)
    assert found is not None
    for node in found.body:
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            defined.setdefault(node.name, []).append(node)
        elif isinstance(node, ast.Assign | ast.AnnAssign):
            for target in node.targets if isinstance(node, ast.Assign) else [node.target]:
                for name in ast.walk(target):
                    if isinstance(name, ast.Name):
                        defined.setdefault(name.id, []).append(node)
    for inner in ast.walk(found):  # imports inside a function count too
        if isinstance(inner, ast.ImportFrom) and inner.module:
            for alias in inner.names:
                whole = f"{inner.module}.{alias.name}"
                imported[alias.asname or alias.name] = (whole, "") if tree(whole) else (inner.module, alias.name)
        elif isinstance(inner, ast.Import):
            for alias in inner.names:
                imported[alias.asname or alias.name.split(".")[0]] = (alias.name, "")
    return defined, imported


def used(module: str, code: ast.AST) -> set[Node]:
    defined, imported = names(module)
    found: set[Node] = set()
    for node in ast.walk(code):
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and imported.get(node.value.id, ("", "x"))[1] == "":
            found.add((imported[node.value.id][0], node.attr))
        elif isinstance(node, ast.Name) and node.id in defined:
            found.add((module, node.id))
        elif isinstance(node, ast.Name) and imported.get(node.id, ("", ""))[1]:
            found.add(imported[node.id])
    return found


def opens_database(module: str, code: ast.AST) -> bool:
    todo, seen = used(module, code), set[Node]()
    while todo:
        node = todo.pop()
        if node == ("psycopg", "connect"):
            return True
        if node in seen or tree(node[0]) is None:
            continue
        seen.add(node)
        defined, imported = names(node[0])
        for statement in defined.get(node[1], []):
            todo |= used(node[0], statement)
        if node[1] not in defined and node[1] in imported:  # a name passed on by another module
            todo.add(imported[node[1]])
    return False


def main_steps(module: str) -> list[ast.stmt]:
    """The statements a run goes through: the __main__ block, with main() opened up."""
    found = tree(module)
    assert found is not None
    block = next((n for n in found.body if isinstance(n, ast.If) and "__main__" in ast.unparse(n.test)), None)
    steps: list[ast.stmt] = []
    for statement in block.body if block else []:
        main = names(module)[0].get("main") if ast.unparse(statement).startswith("main(") else None
        steps += main[0].body if main and isinstance(main[0], ast.FunctionDef) else [statement]
    return steps


def is_safe(module: str) -> bool:
    """The check is its own statement of main(), and nothing before it opens a database."""
    for step in main_steps(module):
        if isinstance(step, ast.Expr | ast.Assign) and isinstance(step.value, ast.Call) and ast.unparse(step.value.func) == "require_eval_database":
            return True
        if opens_database(module, step):
            return False
    return True


def scripts() -> list[str]:
    modules = [".".join(path.relative_to(APP.parent).with_suffix("").parts) for path in sorted(APP.rglob("*.py"))]
    return [module for module in modules if main_steps(module)]


def test_every_eval_that_opens_a_database_checks_it_first() -> None:
    unsafe = {module for module in scripts() if not is_safe(module)} - APP_SCRIPTS - FAKE_READERS
    missing = sorted(unsafe - EXCEPTIONS)
    assert not missing, f"{', '.join(missing)}: call require_eval_database() (app/core/database_guard.py) first in main()"
    assert unsafe == EXCEPTIONS  # an exception that no longer needs one is removed from the list


def test_the_scan_sees_the_evals_we_know() -> None:
    """If the scan went blind, the test above would pass on nothing."""
    known = {"app.rag_evals.load_notes", "app.rag_evals.harness", "app.rag_evals.compare", "app.rag_evals.threshold",
             "app.rag_evals.judge", "app.redesign.compare", "app.redesign.synthetic", "app.agent.tool_choice", "app.agent.golden_run",
             "app.agent.server_check", "app.ask_notes.evaluation.not_found", "app.ask_notes.evaluation.answers", "app.ask_notes.evaluation.pdf_search",
             "app.ask_notes.evaluation.pdf_golden_run", "app.ask_notes.evaluation.rerank_cutoff", "app.ask_notes.evaluation.judge_check",
             "app.journal.highlights_eval"}
    opening = {module for module in scripts() if any(opens_database(module, step) for step in main_steps(module))}
    assert opening == known | APP_SCRIPTS | FAKE_READERS | EXCEPTIONS


def test_the_injection_eval_fakes_every_tool_that_reads_the_notes() -> None:
    """The others only calculate, ask the user, or propose a write that nobody confirms."""
    assert set(default_registry("test-user").names()) - set(READ_TOOLS) == {"calculator", "addNote", "rememberFact", "askUser"}
