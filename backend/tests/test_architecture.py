"""Layering rules, enforced by reading imports. No business logic may leak into the wrong layer."""

import ast
from pathlib import Path

APP = Path(__file__).resolve().parents[1] / "app"

# package -> top-level modules it must never import
FORBIDDEN = {
    "domain": {
        "fastapi",
        "starlette",
        "sqlalchemy",
        "pydantic",
        "app.api",
        "app.data",
        "app.services",
    },
    "data": {"fastapi", "starlette", "app.api", "app.services"},
    "services": {"fastapi", "starlette", "app.api"},
    "worker": {"fastapi", "starlette", "app.api"},
}


def imports(path: Path) -> set[str]:
    found = set()
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.Import):
            found.update(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            found.add(node.module)
    return found


def violates(imported: set[str], banned: set[str]) -> list[str]:
    return sorted(i for i in imported for b in banned if i == b or i.startswith(b + "."))


def test_layers_do_not_import_what_they_should_not():
    problems = []
    for package, banned in FORBIDDEN.items():
        for file in (APP / package).rglob("*.py"):
            bad = violates(imports(file), banned)
            if bad:
                problems.append(f"{file.relative_to(APP)} imports {bad}")
    assert not problems, "\n".join(problems)


def test_domain_package_exists_and_is_not_empty():
    assert list((APP / "domain").glob("*.py"))
