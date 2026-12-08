#!/usr/bin/env python3
"""LR7: cyclomatic complexity + Halstead metrics gate (radon).

Thresholds come from [tool.studymate.complexity] in pyproject.toml:
  max_cyclomatic                    — McCabe cyclomatic complexity of a function/method (LR7: 10);
  max_function_halstead_volume      — Halstead volume V = N * log2(n) of a function;
  max_function_halstead_difficulty  — Halstead difficulty D = (n1 / 2) * (N2 / n2) of a function;
  max_module_halstead_volume        — Halstead volume of a whole module;
  min_maintainability_index         — radon MI (0..100), derived from Halstead V, CC and LOC.

Usage:
  python tools/complexity_check.py [FILES...] [--json report.json] [--top N]
Without FILES the configured paths are scanned (pre-commit passes the staged files).
Exit code 1 when any threshold is exceeded.
"""

from __future__ import annotations

import argparse
import json
import sys
import tomllib
from dataclasses import asdict, dataclass, field
from pathlib import Path

from radon.complexity import cc_visit
from radon.metrics import h_visit, mi_visit

ROOT = Path(__file__).resolve().parents[1]


@dataclass
class FunctionMetrics:
    file: str
    name: str
    line: int
    cyclomatic: int
    halstead_volume: float = 0.0
    halstead_difficulty: float = 0.0
    halstead_effort: float = 0.0
    halstead_bugs: float = 0.0


@dataclass
class ModuleMetrics:
    file: str
    halstead_volume: float
    halstead_difficulty: float
    halstead_effort: float
    maintainability_index: float
    functions: list[FunctionMetrics] = field(default_factory=list)


def load_config() -> dict:
    with open(ROOT / "pyproject.toml", "rb") as f:
        return tomllib.load(f)["tool"]["studymate"]["complexity"]


def discover(paths: list[str], exclude: list[str]) -> list[Path]:
    files = []
    for base in paths:
        for path in sorted((ROOT / base).rglob("*.py")):
            if not any(part in exclude for part in path.relative_to(ROOT).parts):
                files.append(path)
    return files


def analyse(path: Path) -> ModuleMetrics:
    source = path.read_text(encoding="utf-8")
    rel = str(path.relative_to(ROOT)) if path.is_absolute() else str(path)
    halstead = h_visit(source)
    by_name = dict(halstead.functions)
    functions = []
    for block in cc_visit(source):
        if block.letter == "C":  # a class: its methods are reported separately
            continue
        name = f"{block.classname}.{block.name}" if getattr(block, "classname", None) else block.name
        h = by_name.get(block.name)
        functions.append(
            FunctionMetrics(
                file=rel,
                name=name,
                line=block.lineno,
                cyclomatic=block.complexity,
                halstead_volume=round(h.volume, 1) if h else 0.0,
                halstead_difficulty=round(h.difficulty, 2) if h else 0.0,
                halstead_effort=round(h.effort, 1) if h else 0.0,
                halstead_bugs=round(h.bugs, 3) if h else 0.0,
            )
        )
    return ModuleMetrics(
        file=rel,
        halstead_volume=round(halstead.total.volume, 1),
        halstead_difficulty=round(halstead.total.difficulty, 2),
        halstead_effort=round(halstead.total.effort, 1),
        maintainability_index=round(mi_visit(source, multi=True), 1),
        functions=functions,
    )


def violations(module: ModuleMetrics, cfg: dict) -> list[str]:
    found = []
    for fn in module.functions:
        where = f"{fn.file}:{fn.line} {fn.name}"
        if fn.cyclomatic > cfg["max_cyclomatic"]:
            found.append(f"{where}: cyclomatic complexity {fn.cyclomatic} > {cfg['max_cyclomatic']}")
        if fn.halstead_volume > cfg["max_function_halstead_volume"]:
            found.append(f"{where}: Halstead volume {fn.halstead_volume} > {cfg['max_function_halstead_volume']}")
        if fn.halstead_difficulty > cfg["max_function_halstead_difficulty"]:
            found.append(
                f"{where}: Halstead difficulty {fn.halstead_difficulty} > {cfg['max_function_halstead_difficulty']}"
            )
    if module.halstead_volume > cfg["max_module_halstead_volume"]:
        found.append(
            f"{module.file}: module Halstead volume {module.halstead_volume} > {cfg['max_module_halstead_volume']}"
        )
    if module.maintainability_index < cfg["min_maintainability_index"]:
        found.append(
            f"{module.file}: maintainability index {module.maintainability_index} < {cfg['min_maintainability_index']}"
        )
    return found


def print_summary(modules: list[ModuleMetrics], top: int) -> None:
    functions = [fn for m in modules for fn in m.functions]
    print(f"Analysed {len(modules)} modules, {len(functions)} functions")
    if not functions:
        return
    for title, key in (
        ("cyclomatic complexity", "cyclomatic"),
        ("Halstead volume", "halstead_volume"),
        ("Halstead difficulty", "halstead_difficulty"),
    ):
        print(f"  top {top} by {title}:")
        for fn in sorted(functions, key=lambda f: getattr(f, key), reverse=True)[:top]:
            print(f"    {getattr(fn, key):>8} {fn.file}:{fn.line} {fn.name}")
    worst = min(modules, key=lambda m: m.maintainability_index)
    biggest = max(modules, key=lambda m: m.halstead_volume)
    print(f"  lowest maintainability index: {worst.maintainability_index} {worst.file}")
    print(f"  largest module Halstead volume: {biggest.halstead_volume} {biggest.file}")


def select_files(names: list[str], cfg: dict) -> list[Path]:
    """Files given on the command line (pre-commit passes staged files) or the configured paths."""
    explicit = [Path(f).resolve() for f in names if f.endswith(".py")]
    return explicit or discover(cfg["paths"], cfg["exclude"])


def write_json(path: str, cfg: dict, modules: list[ModuleMetrics], problems: list[str]) -> None:
    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    report = {"thresholds": cfg, "violations": problems, "modules": [asdict(m) for m in modules]}
    out.write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")


def report_result(problems: list[str], cfg: dict) -> int:
    if problems:
        print(f"\nFAILED: {len(problems)} threshold violation(s):", file=sys.stderr)
        for line in problems:
            print(f"  {line}", file=sys.stderr)
        return 1
    limits = ", ".join(f"{k}={v}" for k, v in cfg.items() if k.startswith(("max_", "min_")))
    print(f"Complexity check passed ({limits})")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("files", nargs="*", help="files to check (default: configured paths)")
    ap.add_argument("--json", help="write the full metrics report to this file")
    ap.add_argument("--top", type=int, default=5)
    a = ap.parse_args(argv)
    cfg = load_config()
    modules = [analyse(path) for path in select_files(a.files, cfg)]
    problems = [v for m in modules for v in violations(m, cfg)]
    print_summary(modules, a.top)
    if a.json:
        write_json(a.json, cfg, modules, problems)
    return report_result(problems, cfg)


if __name__ == "__main__":
    sys.exit(main())
