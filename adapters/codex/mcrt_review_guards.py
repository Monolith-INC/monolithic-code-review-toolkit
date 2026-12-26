#!/usr/bin/env python3.12
"""Deterministic guards for the Codex review-orchestrator adapter.

Semantic review judgement stays in isolated Codex workers. This module owns
only mechanical input validation, checkpoint state, approval reconciliation,
and authoritative quota interpretation.
"""

from __future__ import annotations

import argparse
import json
import sys
from decimal import Decimal
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.review_harness import checkpoints, lifecycle
from core.review_harness.contracts import REVIEW_SKILLS
from core.review_harness.lifecycle import GuardError, bind_scope, reconcile_approval, request_input, resolve_input
from core.review_harness.contracts import quota_percent, validate_quota_used_threshold
from adapters.codex.quota_policy import quota_threshold


METADATA_FIELDS = frozenset({"model", "reasoning"})
checkpoint_dir = checkpoints.directory
active_checkpoint = checkpoints.find_active_checkpoint
create_checkpoint = lifecycle.create_checkpoint
complete_checkpoint = lifecycle.complete_checkpoint


def _read_json(path: Path) -> dict[str, Any]:
    return checkpoints.inspect(path)


def validate_input(payload: dict[str, Any]) -> dict[str, Any]:
    return lifecycle.validate_input(payload, frozenset({"quota_signal"}))


def evaluate_quota(signal: Any, threshold: float) -> dict[str, str]:
    selected = Decimal(str(validate_quota_used_threshold(threshold)))
    if signal is None or signal == "unavailable":
        return {"state": "unavailable", "reason": "no authoritative seven-day quota signal"}
    if not isinstance(signal, dict) or set(signal) != {"kind", "percent"}:
        return {"state": "paused", "reason": "PAUSED_7D_QUOTA_SIGNAL_AMBIGUOUS"}
    kind, percent = signal["kind"], signal["percent"]
    if kind not in {"remaining", "used"} or not quota_percent(percent):
        return {"state": "paused", "reason": "PAUSED_7D_QUOTA_SIGNAL_AMBIGUOUS"}
    percent_decimal = Decimal(str(percent))
    used = percent_decimal if kind == "used" else Decimal(100) - percent_decimal
    if used >= selected:
        return {"state": "paused", "reason": "PAUSED_7D_QUOTA_THRESHOLD"}
    return {"state": "available", "reason": f"authoritative {kind} signal permits work"}


def configured_quota(payload: dict[str, Any]) -> dict[str, str]:
    try:
        return evaluate_quota(payload.get("quota_signal"), quota_threshold(payload.get("workspace")))
    except (OSError, ValueError, TypeError) as error:
        raise GuardError(str(error)) from error


def validate_phase_result(result: dict[str, Any], expected_skill: str) -> dict[str, Any]:
    return lifecycle.validate_phase_result(result, expected_skill, METADATA_FIELDS)


def validate_adversarial_result(result: dict[str, Any], candidate_ids: set[str]) -> dict[str, Any]:
    return lifecycle.validate_adversarial_result(result, candidate_ids, METADATA_FIELDS)


def append_worker_result(path: Path, result: dict[str, Any]) -> dict[str, Any]:
    return lifecycle.append_worker_result(path, result, METADATA_FIELDS)


def append_adversarial_result(path: Path, result: dict[str, Any]) -> dict[str, Any]:
    return lifecycle.append_adversarial_result(path, result, METADATA_FIELDS)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("validate-input", "quota", "create-checkpoint"):
        item = commands.add_parser(name)
        item.add_argument("input", type=Path)
    active = commands.add_parser("active")
    active.add_argument("workspace", type=Path)
    question = commands.add_parser("request-input")
    question.add_argument("checkpoint", type=Path)
    question.add_argument("result", type=Path)
    resolve = commands.add_parser("resolve-input")
    resolve.add_argument("checkpoint", type=Path)
    resolve.add_argument("answers", type=Path)
    append = commands.add_parser("append-result")
    append.add_argument("checkpoint", type=Path)
    append.add_argument("result", type=Path)
    adversarial = commands.add_parser("append-adversarial")
    adversarial.add_argument("checkpoint", type=Path)
    adversarial.add_argument("result", type=Path)
    bind = commands.add_parser("bind-scope")
    bind.add_argument("checkpoint", type=Path)
    bind.add_argument("scope", type=Path)
    complete = commands.add_parser("complete")
    complete.add_argument("checkpoint", type=Path)
    complete.add_argument("approved_ids", type=Path)
    args = parser.parse_args()
    try:
        if args.command == "validate-input":
            output = validate_input(_read_json(args.input))
        elif args.command == "quota":
            output = configured_quota(_read_json(args.input))
        elif args.command == "create-checkpoint":
            payload = validate_input(_read_json(args.input))
            quota = configured_quota(payload)
            output = {"checkpoint": str(create_checkpoint(Path(payload["workspace"]), payload, quota)), "quota": quota}
        elif args.command == "active":
            found = active_checkpoint(args.workspace.resolve())
            output = {"checkpoint": str(found) if found else None}
        elif args.command == "request-input":
            output = request_input(args.checkpoint, _read_json(args.result))
        elif args.command == "resolve-input":
            output = resolve_input(args.checkpoint, _read_json(args.answers).get("answers"))
        elif args.command == "bind-scope":
            output = bind_scope(args.checkpoint, _read_json(args.scope))
        elif args.command == "append-result":
            output = append_worker_result(args.checkpoint, _read_json(args.result))
        elif args.command == "append-adversarial":
            output = append_adversarial_result(args.checkpoint, _read_json(args.result))
        else:
            approved = _read_json(args.approved_ids).get("approved_finding_ids")
            if not isinstance(approved, list) or not all(isinstance(item, str) for item in approved):
                raise GuardError("approved_ids JSON requires approved_finding_ids: string[]")
            output = complete_checkpoint(args.checkpoint, approved)
    except GuardError as error:
        print(json.dumps({"status": "blocked", "reason": str(error)}), file=sys.stderr)
        return 2
    print(json.dumps(output, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
