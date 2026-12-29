"""Names and return shapes that readers would otherwise confuse."""

import ast
from pathlib import Path

import pytest

from punt_observe.logging.home_paths import (
    _aliases,  # pyright: ignore[reportPrivateUsage]
)

SOURCES = Path(__file__).resolve().parents[1] / "src"


def _class_names(node: ast.ClassDef) -> list[str]:
    names: set[str] = set()
    for item in node.body:
        if isinstance(item, ast.FunctionDef | ast.AsyncFunctionDef):
            names.add(item.name)
        elif isinstance(item, ast.AnnAssign) and isinstance(item.target, ast.Name):
            names.add(item.target.id)
        elif isinstance(item, ast.Assign):
            names.update(t.id for t in item.targets if isinstance(t, ast.Name))
    return sorted(names)


def test_no_class_body_defines_names_that_differ_only_by_case() -> None:
    sources = sorted(SOURCES.rglob("*.py"))
    assert "redactor.py" in {source.name for source in sources}
    clashes: list[str] = []
    for source in sources:
        for node in ast.walk(ast.parse(source.read_text())):
            if isinstance(node, ast.ClassDef):
                names = _class_names(node)
                lowered = [name.lower() for name in names]
                clashes += [
                    f"{source.name}:{node.name}.{name}"
                    for name in names
                    if lowered.count(name.lower()) > 1
                ]
    assert clashes == []


@pytest.mark.parametrize("value", ["", "relative/home", "/", "/home/someone"])
def test_home_spellings_are_a_set_whatever_the_input(value: str) -> None:
    assert isinstance(_aliases(value), frozenset)


def test_home_spellings_keep_the_lexical_and_resolved_forms(tmp_path: Path) -> None:
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "link"
    link.symlink_to(real)
    assert _aliases(f"{link}/") == {str(link), str(real.resolve())}


def test_an_unresolvable_home_is_still_masked_as_written(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail(path: Path, strict: bool = False) -> Path:
        raise OSError("loop")

    _aliases.cache_clear()
    monkeypatch.setattr(Path, "resolve", fail)
    try:
        assert _aliases("/home/someone") == {"/home/someone"}
    finally:
        _aliases.cache_clear()


def test_a_home_that_links_to_the_root_never_masks_the_root(tmp_path: Path) -> None:
    link = tmp_path / "root"
    link.symlink_to("/")
    assert _aliases(str(link)) == {str(link)}
