"""
Northwind Home Services triage agent.

Reads inbound messages, calls a single LLM with the segmented system prompt,
validates the structured triage output, and writes results to JSON.
"""

from __future__ import annotations

import argparse
import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from litellm import completion
from pydantic import BaseModel, Field

from evaluate import calculate_summary, evaluate, index_records, load_json, print_report, write_json_report
from prompts import build_system_prompt


Category = Literal["BOOKING", "QUOTE", "COMPLAINT", "EMERGENCY", "BILLING", "OUT_OF_SCOPE"]
Priority = Literal["P1", "P2", "P3"]


class TriageDecision(BaseModel):
    category: Category
    priority: Priority
    route_to: str = Field(min_length=1)
    draft_reply: str = Field(min_length=1)
    needs_human_review: bool
    reasoning: str = Field(min_length=1)

    model_config = {"extra": "forbid"}


def _strict_json_schema(schema: dict[str, Any]) -> dict[str, Any]:
    """Make Pydantic's schema acceptable for OpenAI strict structured outputs."""
    if schema.get("type") == "object":
        schema["additionalProperties"] = False

    for value in schema.values():
        if isinstance(value, dict):
            _strict_json_schema(value)
        elif isinstance(value, list):
            for item in value:
                if isinstance(item, dict):
                    _strict_json_schema(item)

    return schema


def _model_json_schema(model: type[BaseModel]) -> dict[str, Any]:
    """Return a Pydantic JSON schema across v1/v2."""
    if hasattr(model, "model_json_schema"):
        return _strict_json_schema(model.model_json_schema())
    return _strict_json_schema(model.schema())


def _validate_decision(payload: dict[str, Any]) -> TriageDecision:
    """Validate response payload across Pydantic v1/v2."""
    if hasattr(TriageDecision, "model_validate"):
        return TriageDecision.model_validate(payload)
    return TriageDecision.parse_obj(payload)


def load_messages(path: Path) -> list[dict[str, Any]]:
    with path.open("r", encoding="utf-8") as file:
        payload = json.load(file)

    messages = payload.get("messages")
    if not isinstance(messages, list):
        raise ValueError(f"{path} must contain a top-level 'messages' list")

    return messages


def build_user_prompt(message: dict[str, Any]) -> str:
    """Format one inbound message for the triage prompt."""
    return "\n".join(
        [
            "Triage this inbound customer message.",
            "",
            f"Message ID: {message.get('id')}",
            f"Channel: {message.get('channel')}",
            f"Received at: {message.get('received_at')}",
            f"Sender name: {message.get('sender_name') or 'Unknown'}",
            f"Sender address: {message.get('sender_address') or 'Unknown'}",
            f"Subject: {message.get('subject') or '(none)'}",
            "",
            "Body:",
            str(message.get("body") or ""),
        ]
    )


def extract_json(content: str) -> dict[str, Any]:
    """
    Parse a model response as JSON.

    The prompt and response_format should produce raw JSON, but this fallback
    tolerates accidental fenced blocks without accepting arbitrary prose.
    """
    content = content.strip()
    if content.startswith("```"):
        content = re.sub(r"^```(?:json)?\s*", "", content)
        content = re.sub(r"\s*```$", "", content)
    return json.loads(content)


def call_agent(message: dict[str, Any], model: str, temperature: float | None) -> TriageDecision:
    schema = _model_json_schema(TriageDecision)
    completion_kwargs: dict[str, Any] = {
        "model": model,
        "messages": [
            {"role": "system", "content": build_system_prompt()},
            {"role": "user", "content": build_user_prompt(message)},
        ],
        "response_format": {
            "type": "json_schema",
            "json_schema": {
                "name": "triage_decision",
                "schema": schema,
                "strict": True,
            },
        },
    }
    if temperature is not None:
        completion_kwargs["temperature"] = temperature

    response = completion(**completion_kwargs)

    content = response.choices[0].message.content
    if not content:
        raise ValueError("LLM returned an empty response")

    return _validate_decision(extract_json(content))


def run(input_path: Path, output_path: Path, model: str, temperature: float | None) -> list[dict[str, Any]]:
    messages = load_messages(input_path)
    results: list[dict[str, Any]] = []

    for index, message in enumerate(messages, start=1):
        message_id = message.get("id", f"message-{index}")
        print(f"[{index}/{len(messages)}] Triaging {message_id}...")

        try:
            decision = call_agent(message, model=model, temperature=temperature)
            if hasattr(decision, "model_dump"):
                decision_payload = decision.model_dump()
            else:
                decision_payload = decision.dict()
            results.append({"id": message_id, **decision_payload})
        except Exception as exc:
            results.append(
                {
                    "id": message_id,
                    "error": str(exc),
                    "category": None,
                    "priority": None,
                    "route_to": None,
                    "draft_reply": None,
                    "needs_human_review": True,
                    "reasoning": "Agent response could not be parsed or validated.",
                }
            )

    output_path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "_meta": {
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "model": model,
            "input_file": str(input_path),
            "count": len(results),
        },
        "results": results,
    }
    with output_path.open("w", encoding="utf-8") as file:
        json.dump(payload, file, indent=2, ensure_ascii=False)
        file.write("\n")

    return results


def run_evaluation(results_path: Path, benchmark_path: Path, evaluation_output_path: Path) -> None:
    benchmark_payload = load_json(benchmark_path)
    results_payload = load_json(results_path)
    benchmark = index_records(benchmark_payload, "decisions", benchmark_path)
    results = index_records(results_payload, "results", results_path)

    evaluations = evaluate(benchmark, results)
    summary = calculate_summary(evaluations)
    write_json_report(evaluation_output_path, summary, evaluations)

    print()
    print_report(summary, evaluations, show_notes=False)
    print(f"Wrote evaluation report to {evaluation_output_path}")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run the Northwind triage agent.")
    parser.add_argument("--input", default="05_Inbound_Messages.json", help="Path to inbound messages JSON.")
    parser.add_argument("--output", default="output/results.json", help="Path to write results JSON.")
    parser.add_argument("--benchmark", default="06_Benchmark.json", help="Path to benchmark JSON for evaluation.")
    parser.add_argument(
        "--evaluation-output",
        default="output/evaluation.json",
        help="Path to write evaluation JSON after results are generated.",
    )
    parser.add_argument(
        "--skip-evaluate",
        action="store_true",
        help="Only write results.json; do not generate an evaluation report.",
    )
    parser.add_argument(
        "--model",
        default=os.getenv("TRIAGE_MODEL", "openai/gpt-5.4-mini"),
        help="LiteLLM model name. Can also be set with TRIAGE_MODEL.",
    )
    parser.add_argument(
        "--temperature",
        type=float,
        default=None,
        help="Optional LLM sampling temperature. Omit for model default; GPT-5 models only support 1.",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    results = run(
        input_path=Path(args.input),
        output_path=Path(args.output),
        model=args.model,
        temperature=args.temperature,
    )
    print(f"Wrote {len(results)} result(s) to {args.output}")

    if not args.skip_evaluate:
        run_evaluation(
            results_path=Path(args.output),
            benchmark_path=Path(args.benchmark),
            evaluation_output_path=Path(args.evaluation_output),
        )


if __name__ == "__main__":
    main()
