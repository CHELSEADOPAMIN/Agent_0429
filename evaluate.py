"""
Evaluate Northwind triage results against the benchmark.

The benchmark has four machine-scoreable fields:
category, priority, route_to, and needs_human_review.

draft_reply and reasoning are qualitative rubric fields, so this script
surfaces review aids for them instead of pretending to score semantics.
"""

from __future__ import annotations

import argparse
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any


SCORED_FIELDS = ("category", "priority", "route_to", "needs_human_review")
ROUTE_ALIASES = {
    "dispatch": "Dispatch",
    "sales": "Sales",
    "accounts": "Accounts",
    "customer care": "Customer Care",
}


@dataclass(frozen=True)
class FieldMismatch:
    field: str
    expected: Any
    actual: Any


@dataclass(frozen=True)
class MessageEvaluation:
    message_id: str
    strict_match: bool
    mismatches: list[FieldMismatch]
    draft_review_hints: list[str]
    benchmark_notes: str | None


def load_json(path: Path) -> dict[str, Any]:
    with path.open("r", encoding="utf-8") as file:
        payload = json.load(file)

    if not isinstance(payload, dict):
        raise ValueError(f"{path} must contain a JSON object")

    return payload


def index_records(payload: dict[str, Any], key: str, path: Path) -> dict[str, dict[str, Any]]:
    records = payload.get(key)
    if not isinstance(records, list):
        raise ValueError(f"{path} must contain a top-level '{key}' list")

    indexed: dict[str, dict[str, Any]] = {}
    for record in records:
        if not isinstance(record, dict) or not record.get("id"):
            raise ValueError(f"Every record in {path}:{key} must be an object with an id")
        indexed[str(record["id"])] = record

    return indexed


def normalize_route(value: Any) -> tuple[str, ...]:
    if value is None:
        return ()

    parts = re.split(r"\s*(?:,|\+|&|/| and )\s*", str(value), flags=re.IGNORECASE)
    normalized = []
    for part in parts:
        collapsed = re.sub(r"\s+", " ", part.strip()).lower()
        if not collapsed:
            continue
        normalized.append(ROUTE_ALIASES.get(collapsed, part.strip()))

    return tuple(sorted(set(normalized)))


def normalize_field(field: str, value: Any) -> Any:
    if field == "route_to":
        return normalize_route(value)
    if isinstance(value, str):
        return value.strip()
    return value


def compare_scored_fields(expected: dict[str, Any], actual: dict[str, Any]) -> list[FieldMismatch]:
    mismatches: list[FieldMismatch] = []

    for field in SCORED_FIELDS:
        expected_value = normalize_field(field, expected.get(field))
        actual_value = normalize_field(field, actual.get(field))
        if expected_value != actual_value:
            mismatches.append(
                FieldMismatch(
                    field=field,
                    expected=expected.get(field),
                    actual=actual.get(field),
                )
            )

    return mismatches


def _mentions_money(text: str) -> bool:
    return bool(re.search(r"\$\s?\d", text) or re.search(r"\bfrom\s+\$?\d", text, flags=re.IGNORECASE))


def build_draft_review_hints(expected: dict[str, Any], actual: dict[str, Any]) -> list[str]:
    draft = str(actual.get("draft_reply") or "")
    draft_lower = draft.lower()
    hints: list[str] = []

    for requirement in expected.get("draft_reply_must_include", []) or []:
        if not isinstance(requirement, str) or requirement.startswith("("):
            continue
        lower_requirement = requirement.lower()
        first_name = re.search(r"first name \(([^)]+)\)", lower_requirement)
        if first_name and first_name.group(1).lower() not in draft_lower:
            hints.append(f"Missing objective include: {requirement}")
        elif "within the hour" in lower_requirement and "within the hour" not in draft_lower and "within 1 hour" not in draft_lower:
            hints.append(f"Missing objective include: {requirement}")
        elif "site visit" in lower_requirement and "site visit" not in draft_lower and "site assessment" not in draft_lower:
            hints.append(f"Missing objective include: {requirement}")
        elif "sunpath energy" in lower_requirement and "sunpath energy" not in draft_lower:
            hints.append(f"Missing objective include: {requirement}")

    for requirement in expected.get("draft_reply_must_not_include", []) or []:
        if not isinstance(requirement, str):
            continue
        lower_requirement = requirement.lower()
        if "exclamation marks" in lower_requirement and "!" in draft:
            hints.append(f"Found forbidden item: {requirement}")
        elif ("price quote" in lower_requirement or "fixed price" in lower_requirement) and _mentions_money(draft):
            hints.append(f"Found possible forbidden item: {requirement}")
        elif "promise of next-day service" in lower_requirement and (
            "next-day service" in draft_lower or "tomorrow" in draft_lower
        ):
            hints.append(f"Found possible forbidden item: {requirement}")
        elif "promise of immediate refund" in lower_requirement and "immediate refund" in draft_lower:
            hints.append(f"Found possible forbidden item: {requirement}")

    return hints


def evaluate(benchmark: dict[str, dict[str, Any]], results: dict[str, dict[str, Any]]) -> list[MessageEvaluation]:
    evaluations: list[MessageEvaluation] = []

    for message_id, expected in benchmark.items():
        actual = results.get(message_id, {})
        mismatches = compare_scored_fields(expected, actual)
        evaluations.append(
            MessageEvaluation(
                message_id=message_id,
                strict_match=not mismatches,
                mismatches=mismatches,
                draft_review_hints=build_draft_review_hints(expected, actual),
                benchmark_notes=expected.get("notes"),
            )
        )

    extra_ids = sorted(set(results) - set(benchmark))
    for message_id in extra_ids:
        evaluations.append(
            MessageEvaluation(
                message_id=message_id,
                strict_match=False,
                mismatches=[FieldMismatch("id", "present in benchmark", "extra result")],
                draft_review_hints=[],
                benchmark_notes=None,
            )
        )

    return evaluations


def calculate_summary(evaluations: list[MessageEvaluation]) -> dict[str, Any]:
    total = len(evaluations)
    strict_matches = sum(1 for item in evaluations if item.strict_match)
    field_correct = {field: 0 for field in SCORED_FIELDS}

    for item in evaluations:
        mismatched_fields = {mismatch.field for mismatch in item.mismatches}
        for field in SCORED_FIELDS:
            if field not in mismatched_fields:
                field_correct[field] += 1

    denominator = total or 1
    return {
        "total": total,
        "strict_correct": strict_matches,
        "strict_accuracy": strict_matches / denominator,
        "field_accuracy": {
            field: {
                "correct": correct,
                "accuracy": correct / denominator,
            }
            for field, correct in field_correct.items()
        },
    }


def print_report(summary: dict[str, Any], evaluations: list[MessageEvaluation], show_notes: bool) -> None:
    print("Northwind Triage Evaluation")
    print("=" * 28)
    print(
        f"Strict accuracy: {summary['strict_correct']}/{summary['total']} "
        f"({summary['strict_accuracy']:.1%})"
    )
    print()
    print("Per-field accuracy:")
    for field, stats in summary["field_accuracy"].items():
        print(f"  {field}: {stats['correct']}/{summary['total']} ({stats['accuracy']:.1%})")

    print()
    print("Mismatches:")
    mismatched = [item for item in evaluations if item.mismatches]
    if not mismatched:
        print("  None")
    for item in mismatched:
        print(f"  {item.message_id}:")
        for mismatch in item.mismatches:
            print(f"    - {mismatch.field}: expected {mismatch.expected!r}, got {mismatch.actual!r}")
        if show_notes and item.benchmark_notes:
            print(f"    notes: {item.benchmark_notes}")

    print()
    print("Draft/reasoning review hints:")
    hinted = [item for item in evaluations if item.draft_review_hints]
    if not hinted:
        print("  None")
    for item in hinted:
        print(f"  {item.message_id}:")
        for hint in item.draft_review_hints:
            print(f"    - {hint}")


def write_json_report(path: Path, summary: dict[str, Any], evaluations: list[MessageEvaluation]) -> None:
    payload = {
        "summary": summary,
        "messages": [
            {
                "id": item.message_id,
                "strict_match": item.strict_match,
                "mismatches": [
                    {
                        "field": mismatch.field,
                        "expected": mismatch.expected,
                        "actual": mismatch.actual,
                    }
                    for mismatch in item.mismatches
                ],
                "draft_review_hints": item.draft_review_hints,
                "benchmark_notes": item.benchmark_notes,
            }
            for item in evaluations
        ],
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as file:
        json.dump(payload, file, indent=2, ensure_ascii=False)
        file.write("\n")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Evaluate triage results against the benchmark.")
    parser.add_argument("--benchmark", default="06_Benchmark.json", help="Path to benchmark JSON.")
    parser.add_argument("--results", default="output/results.json", help="Path to agent results JSON.")
    parser.add_argument("--json-output", help="Optional path to write a machine-readable evaluation report.")
    parser.add_argument("--show-notes", action="store_true", help="Print benchmark notes under mismatched cases.")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    benchmark_path = Path(args.benchmark)
    results_path = Path(args.results)

    benchmark_payload = load_json(benchmark_path)
    results_payload = load_json(results_path)
    benchmark = index_records(benchmark_payload, "decisions", benchmark_path)
    results = index_records(results_payload, "results", results_path)

    evaluations = evaluate(benchmark, results)
    summary = calculate_summary(evaluations)
    print_report(summary, evaluations, show_notes=args.show_notes)

    if args.json_output:
        write_json_report(Path(args.json_output), summary, evaluations)


if __name__ == "__main__":
    main()
