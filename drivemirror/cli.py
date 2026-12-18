"""Command-line entry point: ``drivemirror <group> <command> [options]``."""

from __future__ import annotations

import argparse
import importlib
import os
import sys

# group name -> (module path, help text). Each module defines ``register(subparsers)``.
GROUPS = {
    "data": ("drivemirror.data.cli", "list the benchmark scenes and prepare task inputs from the public datasets"),
    "gen": ("drivemirror.generation.cli", "build prompts, export Harbor generation tasks, check and collect deliveries"),
    "eval": (None, "evaluation: fidelity, plausibility, geometry, ego, appearance"),
    "results": ("drivemirror.results.cli", "collect evaluation runs and compose the result tables"),
}
EVAL_AREAS = {
    "fidelity": ("drivemirror.eval.fidelity.cli", "fidelity rubric judging (Rubric / CP pass rates)"),
    "plausibility": ("drivemirror.eval.plausibility.cli", "BEV plausibility judging"),
    "geometry": ("drivemirror.eval.geometry.cli", "virtual-LiDAR Chamfer distance and projected depth (AbsRel, delta1)"),
    "ego": ("drivemirror.eval.ego.cli", "V2C ego trajectory ADE / FDE"),
    "appearance": ("drivemirror.eval.appearance.cli", "front + side view FID / FVD"),
}


def _register(sub: argparse._SubParsersAction, name: str, module: str, help_text: str) -> None:
    parser = sub.add_parser(name, help=help_text, description=help_text)
    inner = parser.add_subparsers(dest=f"{name}_command", metavar="command")
    inner.required = True
    importlib.import_module(module).register(inner)


def build_parser() -> argparse.ArgumentParser:
    from drivemirror import __version__

    parser = argparse.ArgumentParser(prog="drivemirror", description=__doc__)
    parser.add_argument("--version", action="version", version=f"drivemirror {__version__}")
    sub = parser.add_subparsers(dest="group", metavar="group")
    sub.required = True
    for name, (module, help_text) in GROUPS.items():
        if module is not None:
            _register(sub, name, module, help_text)
            continue
        eval_parser = sub.add_parser(name, help=help_text, description=help_text)
        areas = eval_parser.add_subparsers(dest="area", metavar="area")
        areas.required = True
        for area, (area_module, area_help) in EVAL_AREAS.items():
            _register(areas, area, area_module, area_help)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    func = getattr(args, "func", None)
    if func is None:
        print("error: no command selected", file=sys.stderr)
        return 2
    try:
        result = func(args)
    except BrokenPipeError:  # output piped into `head` and the like
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        return 0
    return int(result or 0)


if __name__ == "__main__":
    raise SystemExit(main())
