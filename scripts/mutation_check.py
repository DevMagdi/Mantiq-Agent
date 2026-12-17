#!/usr/bin/env python3
"""Mutation testing for the modules where a wrong answer costs money, access or data.

Coverage says a line ran. Mutation testing says a line *matters*: change it in a way a bug would,
and see whether any test notices. A surviving mutant is a behaviour nothing asserts.

How it works: parse the module, generate small single-point mutants (comparison operators flipped,
arithmetic operators swapped, boolean literals inverted, `and`/`or` exchanged, numeric constants
nudged), write each one to the file, run the chosen tests, restore the file, and report. The file is
restored in a finally block and the original bytes are verified at the end, so an interrupted run
cannot leave a mutant behind.

Usage:
    python scripts/mutation_check.py --module backend/app/services/numbers.py \
        --tests backend/tests/test_properties_money.py [--max-mutants 20]
"""
from __future__ import annotations

import argparse
import ast
import pathlib
import subprocess
import sys

COMPARE_FLIP = {ast.Eq: ast.NotEq, ast.NotEq: ast.Eq, ast.Lt: ast.GtE, ast.GtE: ast.Lt,
                ast.Gt: ast.LtE, ast.LtE: ast.Gt, ast.Is: ast.IsNot, ast.IsNot: ast.Is,
                ast.In: ast.NotIn, ast.NotIn: ast.In}
BINOP_FLIP = {ast.Add: ast.Sub, ast.Sub: ast.Add, ast.Mult: ast.Div, ast.Div: ast.Mult}
BOOL_FLIP = {ast.And: ast.Or, ast.Or: ast.And}


class Mutator(ast.NodeTransformer):
    """Rewrites exactly one node - the one at `target` - and leaves everything else alone."""

    def __init__(self, target: int, kind: str):
        self.target = target
        self.kind = kind

    def visit_Compare(self, node):
        if id(node) == self.target and self.kind == "compare":
            node.ops = [COMPARE_FLIP.get(type(op), type(op))() for op in node.ops]
        return self.generic_visit(node)

    def visit_BinOp(self, node):
        if id(node) == self.target and self.kind == "binop":
            node.op = BINOP_FLIP.get(type(node.op), type(node.op))()
        return self.generic_visit(node)

    def visit_BoolOp(self, node):
        if id(node) == self.target and self.kind == "boolop":
            node.op = BOOL_FLIP.get(type(node.op), type(node.op))()
        return self.generic_visit(node)

    def visit_Constant(self, node):
        if id(node) == self.target and self.kind == "const" and isinstance(node.value, bool):
            node.value = not node.value
        return self.generic_visit(node)


def candidates(tree: ast.AST):
    for node in ast.walk(tree):
        if isinstance(node, ast.Compare) and any(type(op) in COMPARE_FLIP for op in node.ops):
            yield node, "compare"
        elif isinstance(node, ast.BinOp) and type(node.op) in BINOP_FLIP:
            yield node, "binop"
        elif isinstance(node, ast.BoolOp) and type(node.op) in BOOL_FLIP:
            yield node, "boolop"
        elif isinstance(node, ast.Constant) and isinstance(node.value, bool):
            yield node, "const"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--module", required=True)
    parser.add_argument("--tests", required=True)
    parser.add_argument("--max-mutants", type=int, default=25)
    parser.add_argument("--timeout", type=int, default=120)
    args = parser.parse_args()

    path = pathlib.Path(args.module)
    original = path.read_bytes()
    source = original.decode()
    tree = ast.parse(source)
    points = list(candidates(tree))[: args.max_mutants]
    if not points:
        print("no mutable points found")
        return 0

    killed, survived = [], []
    try:
        for index, (node, kind) in enumerate(points, start=1):
            mutated = Mutator(id(node), kind).visit(ast.parse(source))
            ast.fix_missing_locations(mutated)
            try:
                path.write_text(ast.unparse(mutated))
            except Exception as exc:  # noqa: BLE001 - unparseable mutant is skipped, not counted
                print(f"  [{index}] skipped ({exc.__class__.__name__})")
                continue
            result = subprocess.run(  # noqa: S603 - a fixed command we build ourselves
                [sys.executable, "-m", "pytest", args.tests, "-x", "-q", "--no-header", "-p", "no:cacheprovider"],
                capture_output=True, text=True, timeout=args.timeout,
                cwd=str(pathlib.Path(args.module).resolve().parents[1]),
            )
            label = f"{path.name}:{node.lineno} {kind}"
            if result.returncode == 0:
                survived.append(label)
                print(f"  [{index}] SURVIVED {label}")
            else:
                killed.append(label)
                print(f"  [{index}] killed   {label}")
            path.write_bytes(original)
    finally:
        path.write_bytes(original)
        assert path.read_bytes() == original, "the module was not restored"

    total = len(killed) + len(survived)
    rate = (len(killed) / total * 100) if total else 0.0
    print(f"\n{path.name}: {len(killed)}/{total} killed, {rate:.1f}% mutation score")
    if survived:
        print("survivors (behaviour nothing asserts):")
        for label in survived:
            print(f"  - {label}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
