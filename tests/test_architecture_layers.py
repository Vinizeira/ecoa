from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _imports(path: Path) -> set[str]:
    relative = path.relative_to(ROOT).with_suffix("")
    package = list(relative.parts[:-1])
    imported: set[str] = set()
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if not isinstance(node, ast.ImportFrom):
            continue
        if node.level:
            base = package[:len(package) - node.level + 1]
            if node.module:
                base.extend(node.module.split("."))
            imported.add(".".join(base))
        elif node.module:
            imported.add(node.module)
    return imported


def test_domain_does_not_depend_on_outer_layers() -> None:
    forbidden = (
        "ecoa.application",
        "ecoa.infrastructure",
        "ecoa.presentation",
        "ecoa.runtime",
        "ecoa.ui",
        "ecoa.gui",
    )
    modules = (ROOT / "ecoa" / "domain").rglob("*.py")

    for path in modules:
        assert not any(name.startswith(forbidden) for name in _imports(path)), path


def test_application_does_not_depend_on_adapters_or_presentation() -> None:
    forbidden = ("ecoa.infrastructure", "ecoa.presentation", "ecoa.runtime", "ecoa.ui", "ecoa.gui")
    modules = (ROOT / "ecoa" / "application").rglob("*.py")

    for path in modules:
        assert not any(name.startswith(forbidden) for name in _imports(path)), path


def test_legacy_gui_import_reexports_presentation_overlay() -> None:
    from ecoa.gui import OverlayGUI
    from ecoa.presentation.overlay import OverlayGUI as PresentationOverlayGUI

    assert OverlayGUI is PresentationOverlayGUI
