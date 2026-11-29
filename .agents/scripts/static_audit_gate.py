#!/usr/bin/env python3
"""Local static audit gate for Sonar/Semgrep shift-left (Chapter 7.2-7.5)."""
import ast
import sys
from pathlib import Path


MAX_COGNITIVE_COMPLEXITY = 15

_NESTING_NODES = (ast.If, ast.For, ast.AsyncFor, ast.While, ast.ExceptHandler, ast.With, ast.AsyncWith)


def _score_node(node: ast.AST, nesting: int) -> int:
    if isinstance(node, _NESTING_NODES):
        return 1 + nesting
    if isinstance(node, ast.IfExp):
        return 1 + nesting
    if isinstance(node, ast.BoolOp):
        return 1
    return 0


def _walk_complexity(node: ast.AST, nesting: int) -> int:
    score = _score_node(node, nesting)
    next_nesting = nesting + 1 if isinstance(node, _NESTING_NODES) else nesting
    for child in ast.iter_child_nodes(node):
        if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        score += _walk_complexity(child, next_nesting)
    return score


def calculate_cognitive_complexity(func_node: ast.AST) -> int:
    """Estimate SonarCloud S3776 cognitive complexity for a Python function AST node."""
    total = 0
    for stmt in getattr(func_node, "body", ()):
        total += _walk_complexity(stmt, 0)
    return total


def audit_cognitive_complexity(
    source: str, filename: str = "<unknown>", max_complexity: int = MAX_COGNITIVE_COMPLEXITY
) -> list[str]:
    """Return findings for functions exceeding SonarCloud S3776 cognitive complexity."""
    findings: list[str] = []
    tree = ast.parse(source, filename=filename)
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            score = calculate_cognitive_complexity(node)
            if score > max_complexity:
                findings.append(
                    f"{filename}:{node.lineno}: cognitive_complexity={score} (max {max_complexity}) in '{node.name}'"
                )
    return findings


def audit_python_source(source: str, filename: str = "<unknown>") -> list[str]:
    """Detect swallowed exceptions and excessive cognitive complexity before PR."""
    findings: list[str] = []
    tree = ast.parse(source, filename=filename)
    for node in ast.walk(tree):
        if isinstance(node, ast.ExceptHandler):
            if len(node.body) == 1 and isinstance(node.body[0], ast.Pass):
                findings.append(f"{filename}:{node.lineno}: swallowed_exception")
    findings.extend(audit_cognitive_complexity(source, filename=filename))
    return findings


def main() -> None:
    targets = [Path(p) for p in sys.argv[1:]]
    all_findings: list[str] = []
    for path in targets:
        if path.suffix == ".py" and path.exists():
            all_findings.extend(audit_python_source(path.read_text(encoding="utf-8"), str(path)))
    for item in all_findings:
        print(item)
    sys.exit(1 if all_findings else 0)


if __name__ == "__main__":
    main()
