"""Score every pair of datasources in a folder with the grouping score and the proposed changes, against labels.

The check of CUSTOM-SQL-PLAN section 14.4. It runs, on your own machine, the workflow's own discovery and parsing
(which unzip only the .tds/.twb definitions of a package; extracts are never opened) and scores each pair of
datasources as a Propose run does, before table matching (tables count under their own names). A labels file says
which datasources share a business subject: the groups expected. For each score it prints how far apart the pairs of
one subject and the pairs of different subjects are, and how many pairs reach the cutoff that sends a pair to Genie
Code. It prints counts only, never datasource names, unless you ask for them with --list or --show-pairs.

    uv run python scripts/check_grouping_scores.py ~/tableau/files --list > labels.yaml   # then edit the subjects
    uv run python scripts/check_grouping_scores.py ~/tableau/files --labels labels.yaml

labels.yaml:

    subjects:
      Sales orders: ["Sample - Superstore", "Super Sample Superstore.twbx / Orders"]
      Store transactions: ["In-store", "Online"]
    helpers: ["Clipboard"]   # attached to a group, never migrated: left out of the pairs

A label names a datasource by its name or as "<file> / <name>". A datasource no label names is its own subject.
"""

from __future__ import annotations

import argparse
import json
import statistics
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

import yaml

from datasource_semantic_migration.semantic_groups import FEATURE_WEIGHTS, _jaccard, semantic_features
from datasource_semantic_migration.sources.tableau.discovery import discover_inputs
from datasource_semantic_migration.sources.tableau.metric_compiler import compile_metric_ir
from datasource_semantic_migration.sources.tableau.parser import write_asset_ir_result

CUTOFF = 0.10  # semantic_groups._similarity_edges: a pair at or above it goes to Genie Code
WRAPPER_OR_EXTRACT = {"federated", "hyper", "dataengine"}
Features = dict[str, set[str]]


def _weighted(weights: dict[str, float], values: dict[str, float]) -> float:
    total = sum(weights[name] for name in values)
    return sum(weights[name] * value for name, value in values.items()) / total if total else 0.0


def current(left: Features, right: Features) -> float:
    """The score Propose ships (semantic_groups.semantic_similarity)."""
    return sum(weight * _jaccard(left[name], right[name]) for name, weight in FEATURE_WEIGHTS.items())


def without_connections(left: Features, right: Features) -> float:
    """Fix A: no connection-types list; its weight shared out over the other lists in proportion to theirs."""
    weights = {name: weight for name, weight in FEATURE_WEIGHTS.items() if name != "connections"}
    return _weighted(weights, {name: _jaccard(left[name], right[name]) for name in weights})


def _skip_empty(left: Features, right: Features, names: list[str]) -> dict[str, float]:
    return {name: _jaccard(left[name], right[name]) for name in names if left[name] or right[name]}


def without_empty_lists(left: Features, right: Features) -> float:
    """Fix B: a list empty in both datasources is left out, and its weight shared out over the lists either has."""
    return _weighted(FEATURE_WEIGHTS, _skip_empty(left, right, list(FEATURE_WEIGHTS)))


def fixes_a_and_b(left: Features, right: Features) -> float:
    names = [name for name in FEATURE_WEIGHTS if name != "connections"]
    return _weighted(FEATURE_WEIGHTS, _skip_empty(left, right, names))


def tables_by_smaller_share(left: Features, right: Features) -> float:
    """Fixes A and B, and tables read compared by the share of the smaller datasource's tables that the other reads
    (a datasource reading 5 of another's 28 tables is not diluted by the other 23)."""
    names = [name for name in FEATURE_WEIGHTS if name != "connections"]
    values = _skip_empty(left, right, names)
    if "relations" in values:
        smaller = min(len(left["relations"]), len(right["relations"]))
        values["relations"] = len(left["relations"] & right["relations"]) / smaller if smaller else 0.0
    return _weighted(FEATURE_WEIGHTS, values)


SCORES: dict[str, Callable[[Features, Features], float]] = {
    "current": current,
    "A: no connection types": without_connections,
    "B: no empty-in-both lists": without_empty_lists,
    "A and B": fixes_a_and_b,
    "A, B, tables by smaller share": tables_by_smaller_share,
}


def fields_by_remote_name(datasource_ir: dict[str, Any]) -> set[str]:
    """Proposed (plan section 3.5): a physical field by its remote name and type, so Tableau's duplicate suffix
    ("OrderDate (Orders)") does not make one column look different in two datasources."""
    return {
        f"{str(item.get('remote_name') if item.get('kind') == 'physical' and item.get('remote_name') else item.get('name') or '').strip().casefold()}"
        f"|{str(item.get('datatype') or '').strip().casefold()}"
        for item in datasource_ir["fields"]
    }


def read_folder(folder: Path) -> list[dict[str, Any]]:
    """Each datasource as Propose reads it: its name, file, and the lists grouping compares (current and proposed)."""
    with tempfile.TemporaryDirectory() as work_folder:
        work = Path(work_folder)
        inventory = discover_inputs(
            datasources_path=folder, mappings_path=work / "no-mappings", extraction_root=work / "extracted",
            workflow_run_id="local-grouping-score-check",
        )
        datasources = []
        for index, asset in enumerate(inventory["assets"]):
            if asset.get("duplicate_of") is not None:  # an exact copy of another file is read once, as in Propose
                continue
            result = write_asset_ir_result(inventory=inventory, asset_index=index, ir_root=work / "ir")
            for item in result["datasources"]:
                ir = json.loads(Path(item["output_path"]).read_text(encoding="utf-8"))
                features = semantic_features(ir, compile_metric_ir(ir))
                datasources.append(
                    {
                        "name": str(ir.get("datasource_name") or ""),
                        "file": Path(str(ir.get("source_path") or "")).name,
                        "features": features,
                        "remote_fields": {**features, "fields": fields_by_remote_name(ir)},
                    }
                )
    return datasources


def subjects_of(datasources: list[dict[str, Any]], labels: dict[str, Any]) -> tuple[list[str | None], list[str]]:
    """Each datasource's subject (None: a helper), and the labels that name no datasource."""
    wanted: dict[str, str | None] = {}
    for subject, names in (labels.get("subjects") or {}).items():
        for name in names or []:
            wanted[str(name).strip().casefold()] = str(subject)
    for name in labels.get("helpers") or []:
        wanted[str(name).strip().casefold()] = None
    used: set[str] = set()
    subjects: list[str | None] = []
    for index, item in enumerate(datasources):
        keys = [f"{item['file']} / {item['name']}".casefold(), item["name"].casefold()]
        key = next((key for key in keys if key in wanted), None)
        if key is None:
            subjects.append(f"own:{index}")
            continue
        used.add(key)
        subjects.append(wanted[key])
    return subjects, sorted(name for name in wanted if name not in used)


def measure(datasources: list[dict[str, Any]], subjects: list[str | None], score: Callable, features_key: str) -> dict:
    same, different = [], []
    for left in range(len(datasources)):
        for right in range(left + 1, len(datasources)):
            if subjects[left] is None or subjects[right] is None:
                continue
            value = score(datasources[left][features_key], datasources[right][features_key])
            (same if subjects[left] == subjects[right] else different).append((value, left, right))
    same_values = sorted(value for value, _, _ in same)
    different_values = sorted(value for value, _, _ in different)
    lowest_same = same_values[0] if same_values else None
    return {
        "same_subject_pairs": len(same),
        "same_min": lowest_same,
        "same_median": statistics.median(same_values) if same_values else None,
        "different_subject_pairs": len(different),
        "different_max": different_values[-1] if different_values else None,
        "different_median": statistics.median(different_values) if different_values else None,
        "gap": (lowest_same - different_values[-1]) if same_values and different_values else None,
        f"pairs_at_cutoff_{CUTOFF}": sum(value >= CUTOFF for value in same_values + different_values),
        "different_at_cutoff": sum(value >= CUTOFF for value in different_values),
        "same_below_cutoff": sum(value < CUTOFF for value in same_values),
        # The cutoff that keeps every same-subject pair, and how many different-subject pairs it still sends.
        "different_at_lowest_same": sum(value >= lowest_same for value in different_values) if same_values else None,
        "_pairs": {"same": same, "different": different},
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("datasources", type=Path, help="Folder of .tds, .tdsx, .twb, or .twbx files")
    parser.add_argument("--labels", type=Path, help="YAML file with the subjects (see above)")
    parser.add_argument("--list", action="store_true", help="Print the datasources as a labels file to edit")
    parser.add_argument("--show-pairs", type=int, default=0, help="Also print the N worst pairs per score, with names")
    parser.add_argument("--json", action="store_true", help="Print the results as JSON")
    args = parser.parse_args()
    datasources = read_folder(args.datasources)
    if args.list or not args.labels:
        print("# Put datasources that share a business subject under one subject; list helpers apart.")
        print(yaml.safe_dump({"subjects": {"Subject name": [f"{item['file']} / {item['name']}" for item in datasources]},
                              "helpers": []}, sort_keys=False, allow_unicode=True))
        return
    labels = yaml.safe_load(args.labels.read_text(encoding="utf-8")) or {}
    subjects, unused = subjects_of(datasources, labels)
    results = {
        name: measure(datasources, subjects, score, "features") for name, score in SCORES.items()
    }
    results["A and B, fields by remote name"] = measure(datasources, subjects, fixes_a_and_b, "remote_fields")
    summary = {
        "datasources": len(datasources),
        "helpers": sum(subject is None for subject in subjects),
        "labelled_subjects": len({subject for subject in subjects if subject and not subject.startswith("own:")}),
        "labels_naming_no_datasource": len(unused),
    }
    if args.json:
        print(json.dumps({"summary": summary, "scores": {name: {key: value for key, value in result.items()
                                                                 if not key.startswith("_")}
                                                          for name, result in results.items()}}, indent=2))
        return
    print(" · ".join(f"{key.replace('_', ' ')}: {value}" for key, value in summary.items()))
    keys = [key for key in next(iter(results.values())) if not key.startswith("_")]
    width = max(len(name) for name in results)
    print(f"\n{'':{width}}  " + "  ".join(f"{key.replace('_', ' '):>12}" for key in keys))
    for name, result in results.items():
        cells = []
        for key in keys:
            value = result[key]
            cells.append(f"{'' if value is None else (f'{value:.3f}' if isinstance(value, float) else value):>12}")
        print(f"{name:{width}}  " + "  ".join(cells))
    if args.show_pairs:
        def label(index: int) -> str:
            return f"{datasources[index]['file']} / {datasources[index]['name']}"

        for name, result in results.items():
            print(f"\n{name}: lowest same-subject pairs, highest different-subject pairs")
            for value, left, right in sorted(result["_pairs"]["same"])[: args.show_pairs]:
                print(f"  same {value:.3f}  {label(left)}  ~  {label(right)}")
            for value, left, right in sorted(result["_pairs"]["different"], reverse=True)[: args.show_pairs]:
                print(f"  diff {value:.3f}  {label(left)}  ~  {label(right)}")


if __name__ == "__main__":
    main()
