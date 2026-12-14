"""Mutation testing: plant one small bug at a time and check that the tests notice.

Flips comparison, arithmetic and boolean operators, boolean constants and ``not``,
one site at a time, then runs the unit tests and the evals. A *killed* mutant was
caught; a *surviving* one is a behaviour no test pins down.

    python quality/mutate.py . src/robot_blackbox/triggers.py 40 7   # root, file, sample size, seed

Writes quality/results/mutation_<module>.json. Slow (each mutant runs the suite); not part of CI.
Some survivors are equivalent mutants (e.g. performance-tuning constants) and need no test.
"""

from __future__ import annotations

import ast
import json
import random
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

SWAP = {ast.Gt: ast.GtE, ast.GtE: ast.Gt, ast.Lt: ast.LtE, ast.LtE: ast.Lt, ast.Eq: ast.NotEq, ast.NotEq: ast.Eq,
        ast.Add: ast.Sub, ast.Sub: ast.Add, ast.Mult: ast.Div, ast.And: ast.Or, ast.Or: ast.And}
Site = Tuple[str, ast.AST, Optional[int]]


def find_sites(tree: ast.AST) -> List[Site]:
    sites: List[Site] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Compare):
            sites += [("cmp", node, i) for i, op in enumerate(node.ops) if type(op) in SWAP]
        elif isinstance(node, ast.BinOp) and type(node.op) in SWAP:
            sites.append(("bin", node, None))
        elif isinstance(node, ast.BoolOp) and type(node.op) in SWAP:
            sites.append(("bool", node, None))
        elif isinstance(node, ast.Constant) and isinstance(node.value, bool):
            sites.append(("boolc", node, None))
        elif isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
            sites.append(("not", node, None))
    return sites


class _DropNot(ast.NodeTransformer):
    def __init__(self, pos: Tuple[int, int]):
        self.pos = pos

    def visit_UnaryOp(self, x: ast.UnaryOp) -> ast.AST:
        self.generic_visit(x)
        if (x.lineno, x.col_offset) == self.pos and isinstance(x.op, ast.Not):
            return x.operand
        return x


def mutate(original: str, kind: str, node: Any, i: Optional[int]) -> Optional[str]:
    """Source with exactly one mutation at ``node``, or None if the site can't be found again."""
    tree = ast.parse(original)
    if kind == "not":
        return ast.unparse(_DropNot((node.lineno, node.col_offset)).visit(tree))
    same = [x for x in ast.walk(tree) if type(x) is type(node)
            and getattr(x, "lineno", None) == node.lineno and getattr(x, "col_offset", None) == node.col_offset]
    if not same:
        return None
    m: Any = same[0]
    if kind == "cmp" and i is not None:
        m.ops[i] = SWAP[type(m.ops[i])]()
    elif kind in ("bin", "bool"):
        m.op = SWAP[type(m.op)]()
    elif kind == "boolc":
        m.value = not m.value
    return ast.unparse(tree)


def caught(root: Path) -> bool:
    """Do the unit tests or the evals fail on the current (mutated) source?"""
    try:
        r = subprocess.run([sys.executable, "-m", "pytest", "-q", "-x", "-p", "no:cacheprovider", str(root / "tests")],
                           cwd=root, capture_output=True, timeout=120)
        if r.returncode != 0:
            return True
        r = subprocess.run([sys.executable, str(root / "evals/run.py"), "--no-write"], cwd=root, capture_output=True,
                           timeout=120)
        return r.returncode != 0
    except subprocess.TimeoutExpired:  # a mutant that hangs the suite is caught too
        return True


def main() -> int:
    root = Path(sys.argv[1]).resolve()
    target = sys.argv[2]
    n = int(sys.argv[3]) if len(sys.argv) > 3 else 40
    seed = int(sys.argv[4]) if len(sys.argv) > 4 else 7
    src_path = root / target
    original = src_path.read_text(encoding="utf-8")
    sites = find_sites(ast.parse(original))
    random.Random(seed).shuffle(sites)
    results: List[Dict[str, Any]] = []
    for kind, node, i in sites[:n]:
        mutated = mutate(original, kind, node, i)
        if mutated is None:
            continue
        try:
            src_path.write_text(mutated, encoding="utf-8")
            killed = caught(root)
        finally:
            src_path.write_text(original, encoding="utf-8")
        line = original.splitlines()[node.lineno - 1].strip()
        results.append({"line": node.lineno, "kind": kind, "killed": killed, "code": line[:100]})
        print(("KILLED  " if killed else "SURVIVED"), target, node.lineno, kind, line[:90], flush=True)
    k = sum(r["killed"] for r in results)
    print(f"SCORE {target}: {k}/{len(results)} killed")
    out = root / "quality" / "results"
    out.mkdir(parents=True, exist_ok=True)
    (out / f"mutation_{Path(target).stem}.json").write_text(
        json.dumps({"file": target, "sampled": len(results), "killed": k, "mutants": results}, indent=1),
        encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
