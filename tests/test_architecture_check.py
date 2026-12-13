from __future__ import annotations

import ast

from scripts.check_architecture import (
    DEFERRED_SCC_EDGE_RATIONALES,
    MAX_FUNCTION_SCOPE_IMPORTS,
    MAX_MODULE_LINES,
    MODULE_LINE_BUDGETS,
    MODULE_LINE_WHITELIST,
    _function_code_lines,
    _ImportVisitor,
    _strict_violations,
    _strongly_connected_components,
    analyze,
)


def test_function_code_length_excludes_docstrings() -> None:
    tree = ast.parse(
        "def example():\n"
        "    '''Summary.\n\n"
        "    Effects:\n"
        "    filesystem-read\n"
        "    '''\n"
        "    return None\n"
    )
    function = tree.body[0]
    assert isinstance(function, ast.FunctionDef)
    assert _function_code_lines(function) == 2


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


def test_deferred_scc_edges_have_explicit_rationales() -> None:
    report = analyze()
    approved_edges = {
        (f"taskledger.{source}", f"taskledger.{target}"): rationale
        for source, targets in DEFERRED_SCC_EDGE_RATIONALES.items()
        for target, rationale in targets.items()
    }
    observed_edges = set(report["deferred_scc_edges"])

    assert observed_edges
    assert observed_edges <= set(approved_edges)
    assert all(approved_edges[edge].strip() for edge in observed_edges)
    assert all(
        rationale.strip()
        for targets in DEFERRED_SCC_EDGE_RATIONALES.values()
        for rationale in targets.values()
    )

    report_with_unreviewed_edge = {
        **report,
        "deferred_scc_edges": [
            *report["deferred_scc_edges"],
            ("taskledger.storage.index_cache", "taskledger.services.unreviewed"),
        ],
    }
    assert any(
        "unreviewed deferred imports" in violation
        for violation in _strict_violations(report_with_unreviewed_edge)
    )


def test_architecture_report_captures_import_and_size_baseline() -> None:
    report = analyze()

    assert report["metrics"]["production_python_files"] > 0
    assert report["metrics"]["package_loc"] > 0
    assert isinstance(report["multi_module_sccs"], list)
    assert isinstance(report["eager_multi_module_sccs"], list)
    assert report["eager_multi_module_sccs"] == []
    assert max(map(len, report["multi_module_sccs"]), default=0) <= 14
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
        "storage_to_task_store_facade",
        "services_to_cli",
        "domain_to_storage_or_services",
    }
    assert isinstance(report["function_scope_imports"], list)
    assert isinstance(report["modules_over_1200_lines"], list)
    assert {
        item["module"] for item in report["modules_over_1200_lines"]
    } <= MODULE_LINE_WHITELIST.keys()
    assert all(reason.strip() for reason in MODULE_LINE_WHITELIST.values())
    assert isinstance(report["functions_over_250_lines"], list)
    assert set(MODULE_LINE_WHITELIST) == set(MODULE_LINE_BUDGETS)
    assert all(limit > MAX_MODULE_LINES for limit in MODULE_LINE_BUDGETS.values())


def test_oversize_module_budgets_reject_growth() -> None:
    report = analyze()
    module = next(iter(MODULE_LINE_BUDGETS))
    budget = MODULE_LINE_BUDGETS[module]
    report_with_growth = {
        **report,
        "modules_over_1200_lines": [
            {
                **item,
                "lines": budget + 1,
            }
            if item["module"] == module
            else item
            for item in report["modules_over_1200_lines"]
        ],
    }

    assert any(
        "ratcheted line budgets" in violation
        for violation in _strict_violations(report_with_growth)
    )
