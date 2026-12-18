"""Convert an evaluation run root into the results schema.

Reads, for every agent found:

* ``RUN/<agent>/<task>/<case>/fidelity/score.json``      -> ``<task>/fidelity_checkpoints.csv.gz``
* ``RUN/<agent>/<task>/<case>/plausibility/score.json``  -> ``<task>/plausibility.csv``
* ``RUN/<agent>/<task>/<case>/geometry/metrics.json``    -> ``<task>/geometry.csv``
* ``RUN/<agent>/v2c/<case>/ego/metrics.json``            -> ``v2c/ego.csv``
* ``RUN/<agent>/<task>/appearance/metrics.json``         -> ``<task>/appearance.csv``

and writes ``agents.csv`` for the agents present (harness and model of agents other than the 15 reported agents are
taken from ``SUB/<agent>/<task>/<case>/run.json`` when ``--submissions`` is given). The per-area readers are
the ones each evaluation area ships (``aggregate`` / ``collect`` of each evaluation area), so a collected
directory can be fed to ``drivemirror results tables``. ``<task>/usage.csv`` is not produced; an existing one is
kept as it is with ``--merge``.
"""

from __future__ import annotations

import csv
import gzip
import io
import sys
from pathlib import Path
from typing import TextIO

from drivemirror.common.agents import AGENTS, BY_SLUG, SLUGS
from drivemirror.common.cases import TASKS
from drivemirror.common.io import read_json

AGENT_COLUMNS = ["agent", "display_name", "vendor", "harness", "harness_version", "model_id", "reasoning_effort"]
AREAS = ("fidelity", "plausibility", "geometry", "ego", "appearance")


def write_agents_csv(path: Path, agents: list[str] | None = None, extra: dict[str, dict] | None = None) -> int:
    """Write ``agents.csv`` (public metadata for known slugs; ``extra`` fills in unknown agents)."""
    names = agents if agents is not None else SLUGS
    rows = []
    for agent in names:
        meta = dict(BY_SLUG.get(agent) or {"agent": agent, "display_name": agent})
        for key, value in (extra or {}).get(agent, {}).items():
            meta.setdefault(key, value)
        rows.append(meta)
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=AGENT_COLUMNS, lineterminator="\n", extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow({k: row.get(k, "") for k in AGENT_COLUMNS})
    return len(rows)


def _ordered(names: set[str]) -> list[str]:
    return [a for a in SLUGS if a in names] + sorted(a for a in names if a not in SLUGS)


def _agents_with(run_root: Path, task: str, pattern: str) -> set[str]:
    return {p.parts[len(run_root.parts)] for p in run_root.glob(f"*/{task}/{pattern}")}


def _sort_rows(rows: list[dict]) -> list[dict]:
    order = {a: i for i, a in enumerate(SLUGS)}
    return sorted(rows, key=lambda r: (order.get(r["agent"], len(order)), r["agent"]))


def _read_text(path: Path) -> str | None:
    if not path.is_file():
        return None
    if path.suffix == ".gz":
        with gzip.open(path, "rt", encoding="utf-8", newline="") as handle:
            return handle.read()
    return path.read_text(encoding="utf-8")


def _merge_into(path: Path, previous: str | None) -> int:
    """Keep the rows of ``previous`` whose agent is not in the freshly written ``path``; returns the row count."""
    current = _read_text(path) or ""
    new_rows = list(csv.reader(io.StringIO(current)))
    if previous is None or not new_rows:
        return max(len(new_rows) - 1, 0)
    header, body = new_rows[0], new_rows[1:]
    old = list(csv.reader(io.StringIO(previous)))
    if not old or old[0] != header:
        raise ValueError(f"{path}: cannot merge, existing header differs ({old[0] if old else None} vs {header})")
    replaced = {row[0] for row in body}
    rows = [row for row in old[1:] if row and row[0] not in replaced] + body
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(header)
    writer.writerows(rows)
    if path.suffix == ".gz":
        with open(path, "wb") as handle, gzip.GzipFile(filename="", mode="wb", fileobj=handle, mtime=0) as gz:
            gz.write(buffer.getvalue().encode("utf-8"))
    else:
        path.write_text(buffer.getvalue(), encoding="utf-8")
    return len(rows)


def collect(run_root: Path | None, out: Path, *, tasks: tuple[str, ...] = TASKS, agents: list[str] | None = None,
            submissions: Path | None = None, areas: tuple[str, ...] = AREAS, merge: bool = False,
            log: TextIO = sys.stderr) -> dict:
    """Write the results CSVs into ``out``; returns ``{"<task>/<file>": row count}``.

    With ``merge=True`` existing files in ``out`` are kept and only the rows of the collected agents are
    replaced, so new agents can be added to an existing results directory.
    """
    from drivemirror.results.tables import area_module

    appearance, ego, fidelity, geometry, plausibility = (
        area_module(a) for a in ("appearance", "ego", "fidelity", "geometry", "plausibility"))
    fidelity_collect = area_module("fidelity", "collect")

    out = Path(out)
    wanted = set(agents) if agents else None
    written: dict[str, int] = {}
    present: set[str] = set()
    extra: dict[str, dict] = {}

    def keep(names: set[str]) -> list[str]:
        return _ordered({a for a in names if wanted is None or a in wanted})

    snapshot: dict[str, str | None] = {}
    if merge and out.is_dir():
        for path in sorted(out.glob("*/*.csv*")) + [out / "agents.csv"]:
            snapshot[path.relative_to(out).as_posix()] = _read_text(path)

    def note(key: str, count: int, names: list[str]) -> None:
        if merge:
            count = _merge_into(out / key, snapshot.get(key))
        written[key] = count
        present.update(names)
        print(f"[results] {key}: {count} rows ({len(names)} agents)", file=log)

    run_root = Path(run_root) if run_root else None
    if run_root is not None and not run_root.is_dir():
        raise FileNotFoundError(f"run root not found: {run_root}")
    for task in tasks:
        if run_root is not None and "fidelity" in areas:
            names = keep(_agents_with(run_root, task, "*/fidelity/score.json"))
            if names:
                count = fidelity.write_rows(fidelity.csv_path(out, task),
                                            fidelity_collect.checkpoint_rows(run_root, task, names))
                note(f"{task}/fidelity_checkpoints.csv.gz", count, names)
        if run_root is not None and "plausibility" in areas:
            rows = [r for r in plausibility.rows_from_runs(run_root, task) if wanted is None or r["agent"] in wanted]
            if rows:
                count = plausibility.write_rows(plausibility.csv_path(out, task), _sort_rows(rows))
                note(f"{task}/plausibility.csv", count, _ordered({r["agent"] for r in rows}))
        if run_root is not None and "geometry" in areas:
            names = keep(_agents_with(run_root, task, "*/geometry"))
            rows = geometry.collect(run_root, task, names) if names else []
            if rows:
                count = geometry.write_rows(geometry.csv_path(out, task), rows)
                note(f"{task}/geometry.csv", count, _ordered({r["agent"] for r in rows}))
        if run_root is not None and "ego" in areas and task == "v2c":
            names = keep(_agents_with(run_root, task, "*/ego"))
            rows = ego.collect(run_root, task, names) if names else []
            if rows:
                count = ego.write_rows(ego.csv_path(out, task), rows)
                note(f"{task}/ego.csv", count, _ordered({r["agent"] for r in rows}))
        if run_root is not None and "appearance" in areas:
            names = keep(_agents_with(run_root, task, "appearance/metrics.json"))
            rows = []
            for agent in names:
                try:
                    rows += appearance.collect(run_root, task, [agent])
                except ValueError as exc:
                    print(f"[results] skip appearance {agent}/{task}: {exc}", file=log)
            if rows:
                appearance.write_csv(rows, out / task / "appearance.csv")
                note(f"{task}/appearance.csv", len(rows), _ordered({r["agent"] for r in rows}))
        if submissions is not None:
            for path in sorted(Path(submissions).glob(f"*/{task}/*/run.json")):
                agent = path.parents[2].name
                if agent not in BY_SLUG and agent not in extra:
                    record = read_json(path)
                    extra[agent] = {"harness": record.get("harness", ""),
                                    "harness_version": record.get("harness_version", ""),
                                    "model_id": record.get("model", "")}
    if present:
        count = write_agents_csv(out / "agents.csv", _ordered(present), extra)
        if merge:
            count = _merge_into(out / "agents.csv", snapshot.get("agents.csv"))
        written["agents.csv"] = count
        print(f"[results] agents.csv: {count} agents", file=log)
    else:
        print("[results] nothing to collect (no score.json / metrics.json found)", file=log)
    return written


def released_agents_csv(path: Path) -> int:
    """Write ``agents.csv`` for all 15 reported agents in reported V2C order."""
    return write_agents_csv(path, [row["agent"] for row in AGENTS])
