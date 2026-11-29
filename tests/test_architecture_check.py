from __future__ import annotations

import ast

from scripts.check_architecture import (
    MAX_FUNCTION_SCOPE_IMPORTS,
    _ImportVisitor,
    _strict_violations,
    _strongly_connected_components,
    analyze,
)


def test_strongly_connected_components_reports_only_cycles() -> None:
    graph = {
        "a": {"b"},
        "b": {"a", "c"},
        "c": {"c"},
        "d": set(),
    }

    assert _strongly_connected_components(graph) == [["a", "b"]]


def test_runtime_import_edges_exclude_deferred_imports() -> None:
    modules = {"pkg.source", "pkg.eager", "pkg.deferred", "pkg.types"}
    visitor = _ImportVisitor("pkg.source", "pkg", modules)
    visitor.visit(
        ast.parse(
            """
import pkg.eager

def deferred():
    import pkg.deferred

if TYPE_CHECKING:
    import pkg.types
"""
        )
    )

    assert visitor.edges == {"pkg.eager", "pkg.deferred", "pkg.types"}
    assert visitor.eager_edges == {"pkg.eager"}
    assert len(visitor.function_imports) == 1


def test_architecture_report_captures_import_and_size_baseline() -> None:
    report = analyze()

    assert report["metrics"]["production_python_files"] > 0
    assert report["metrics"]["package_loc"] > 0
    assert isinstance(report["multi_module_sccs"], list)
    assert isinstance(report["eager_multi_module_sccs"], list)
    assert report["eager_multi_module_sccs"] == []
    assert report["metrics"]["function_scope_imports"] == len(
        report["function_scope_imports"]
    )
    assert _strict_violations(report) == []
    assert report["metrics"]["function_scope_imports"] <= MAX_FUNCTION_SCOPE_IMPORTS
    over_budget_report = {
        **report,
        "metrics": {
            **report["metrics"],
            "function_scope_imports": MAX_FUNCTION_SCOPE_IMPORTS + 1,
        },
    }
    assert any(
        "exceed the budget" in violation
        for violation in _strict_violations(over_budget_report)
    )
    assert set(report["layer_violations"]) == {
        "storage_to_services",
        "services_to_cli",
        "domain_to_storage_or_services",
    }
    assert isinstance(report["function_scope_imports"], list)
    assert isinstance(report["modules_over_1500_lines"], list)
    assert isinstance(report["functions_over_250_lines"], list)
