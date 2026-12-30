"""One review lifecycle for host-native orchestrators; semantic review stays in workers."""
from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from . import checkpoints
from .contracts import (
    ContractError, PR_SCOPED_REVIEW_TYPES, REVIEW_SKILLS, binding_digest, validate_sources,
)

GuardError = checkpoints.CheckpointError
PHASE_FIELDS = frozenset({
    "status", "selected_skill", "findings", "local_uncertainty", "recommended_next_action",
})
CHALLENGE_FIELDS = frozenset({"status", "decisions", "recommended_next_action"})
DISPOSITIONS = frozenset({"accepted", "rejected", "inconclusive"})
PHASE_STATUSES = frozenset({"complete", "incomplete", "blocked", "needs_input"})
REQUIREMENT_REVIEWS = frozenset({"task", "story-preflight", "story-postflight", "feature"})
REVISION = re.compile(r"(?:[0-9a-f]{40}|(?:sha256:)?[0-9a-f]{64})")
CRITERION_VERDICTS = frozenset({"satisfied", "partially_satisfied", "unmet", "not_applicable", "inconclusive"})


def _require(condition: bool, reason: str) -> None:
    match condition:
        case False:
            raise GuardError(reason)


def _ids(items: list[Any], kind: str) -> tuple[str, ...]:
    ids = tuple(item.get("id") for item in items if isinstance(item, dict))
    _require(len(ids) == len(items) and all(isinstance(i, str) and bool(i) for i in ids),
             f"each {kind} requires a non-empty id")
    _require(len(set(ids)) == len(ids), f"duplicate {kind} id")
    return ids


def _fields(result: dict[str, Any], required: frozenset[str], label: str) -> None:
    missing = required - result.keys()
    _require(not missing, f"{label} missing fields: {sorted(missing)}")


def validate_input(payload: dict[str, Any], extra_fields: frozenset[str] = frozenset()) -> dict[str, Any]:
    allowed = {
        "workspace", "review_type", "work_item_id", "pull_request_id", "lenses",
        "decision", "approved_finding_ids", "review_scope",
    } | extra_fields
    unknown = set(payload) - allowed
    _require(not unknown, f"unknown input fields: {sorted(unknown)}")
    workspace = payload.get("workspace")
    _require(isinstance(workspace, str) and Path(workspace).is_absolute(), "workspace must be an absolute path")
    review_type = payload.get("review_type")
    _require(isinstance(review_type, str) and review_type in REVIEW_SKILLS,
             f"review_type must be one of: {sorted(REVIEW_SKILLS)}")
    decision = payload.get("decision", "hold")
    _require(decision in ("hold", "post"), "decision must be 'hold' or 'post'")
    approved = payload.get("approved_finding_ids", [])
    _require(isinstance(approved, list) and all(isinstance(item, str) and item for item in approved),
             "approved_finding_ids must be a list of non-empty strings")
    _require(len(set(approved)) == len(approved), "duplicate approved finding id")
    _require(decision != "post" or bool(approved), "post requires at least one approved finding id")
    _require(decision != "post" or review_type in PR_SCOPED_REVIEW_TYPES,
             f"a {review_type} review has no pull request to post to")
    lenses = payload.get("lenses", [])
    _require(isinstance(lenses, list) and all(item in ("typescript", "maintainability", "all") for item in lenses),
             "lenses must contain only typescript, maintainability, or all")
    match payload.get("review_scope"):
        case None:
            pass  # Discovery/legacy input validation only; new checkpoint creation requires it.
        case scope:
            validate_scope(scope, review_type)
    return {**payload, "decision": decision, "approved_finding_ids": approved,
            "lenses": lenses, "selected_skill": REVIEW_SKILLS[review_type]}


def validate_scope(scope: Any, review_type: str) -> dict[str, Any]:
    _require(isinstance(scope, dict) and set(scope) == {"base_revision", "reviewed_revision", "criteria"},
             "review_scope requires base_revision, reviewed_revision and authoritative criteria references")
    _require(all(isinstance(scope[key], str) and REVISION.fullmatch(scope[key])
                 for key in ("base_revision", "reviewed_revision")), "review scope revisions must be exact hashes")
    criteria = scope["criteria"]
    _require(isinstance(criteria, list) and all(isinstance(i, str) and i.strip() for i in criteria),
             "review_scope criteria must be non-empty reference strings")
    _require(len(set(criteria)) == len(criteria), "duplicate criterion reference")
    _require(review_type not in REQUIREMENT_REVIEWS or bool(criteria),
             "the native review requires its authoritative requirements/DoD inventory")
    return scope


def validate_complete_scope(checkpoint: dict[str, Any], result: dict[str, Any], *, validator: bool) -> None:
    scope = checkpoint["input"].get("review_scope")
    match scope:
        case None:
            _require(not checkpoint.get("scope_required"), "new review must bind its authoritative scope before completion")
            return  # Historical checkpoints remain readable and closable without fabricated evidence.
        case _:
            _require(result.get("review_scope") == scope, "result review scope does not match the frozen scope")
    match validator:
        case True:
            verdicts = result.get("criterion_verdicts")
            _require(isinstance(verdicts, list), "complete validator result requires criterion verdicts")
            _require(set(_ids(verdicts, "criterion")) == set(scope["criteria"]),
                     "complete validator result must cover every authoritative criterion exactly once")
            _require(all(isinstance(v.get("verdict"), str) and v["verdict"] in CRITERION_VERDICTS and isinstance(v.get("evidence"), str)
                         and v["evidence"].strip() for v in verdicts),
                     "each criterion requires a valid verdict and decisive evidence or uncertainty reason")
        case False:
            return


def validate_input_request(result: dict[str, Any]) -> list[dict[str, Any]]:
    questions = result.get("questions")
    _require(result.get("status") == "needs_input" and isinstance(questions, list) and bool(questions),
             "a needs_input result requires a non-empty questions list")
    _ids(questions, "question")
    _require(all(isinstance(q.get("question"), str) and q["question"].strip() for q in questions),
             "question text must be a non-empty string")
    _require(all(isinstance(q.get("options", []), list) and
                 all(isinstance(o, str) and o for o in q.get("options", [])) for q in questions),
             "question options must be a list of non-empty strings")
    return questions


def reconcile_answers(questions: list[dict[str, Any]], answers: dict[str, Any]) -> dict[str, str]:
    asked = set(_ids(questions, "question"))
    _require(isinstance(answers, dict), "answers must be an object keyed by question id")
    _require(not set(answers) - asked, "answers name unknown question ids")
    _require(not asked - set(answers), "every question must be answered")
    _require(all(isinstance(value, str) and value.strip() for value in answers.values()),
             "answers must be non-empty strings")
    return dict(answers)


def validate_phase_result(result: dict[str, Any], expected_skill: str,
                          metadata_fields: frozenset[str]) -> dict[str, Any]:
    _fields(result, PHASE_FIELDS | metadata_fields, "phase result")
    _require(isinstance(result["status"], str) and result["status"] in PHASE_STATUSES, "phase result has invalid status")
    _require(result["selected_skill"] == expected_skill,
             "phase result selected_skill does not match the requested lifecycle review")
    _require(isinstance(result["findings"], list) and isinstance(result["local_uncertainty"], list),
             "findings and local_uncertainty must be lists")
    _ids(result["findings"], "finding")
    _require(all(finding.get("verdict") == "VERIFIED" for finding in result["findings"]),
             "candidate findings must be VERIFIED before adversarial review")
    match result["status"]:
        case "needs_input":
            validate_input_request(result)
    return result


def validate_adversarial_result(result: dict[str, Any], candidate_ids: set[str],
                                metadata_fields: frozenset[str]) -> dict[str, Any]:
    _fields(result, CHALLENGE_FIELDS | metadata_fields, "adversarial result")
    _require(result["status"] in ("complete", "blocked", "incomplete"), "adversarial result has invalid status")
    decisions = result["decisions"]
    _require(isinstance(decisions, list), "adversarial decisions must be a list")
    ids = set(_ids(decisions, "adversarial decision"))
    _require(ids <= candidate_ids, "adversarial decisions must identify each candidate exactly once")
    _require(all(isinstance(decision.get("disposition"), str) and decision["disposition"] in DISPOSITIONS for decision in decisions),
             "adversarial disposition is invalid")
    _require(result["status"] != "complete" or ids == candidate_ids,
             "a complete adversarial result must decide every candidate")
    return result


def reconcile_approval(findings: list[dict[str, Any]], approved_ids: list[str]) -> list[dict[str, Any]]:
    _require(isinstance(approved_ids, list) and all(isinstance(i, str) and i for i in approved_ids),
             "approved_ids must be a list of non-empty strings")
    _require(len(set(approved_ids)) == len(approved_ids), "duplicate approved finding id")
    indexed = {finding["id"]: finding for finding in findings}
    unknown = sorted(set(approved_ids) - set(indexed))
    _require(not unknown, f"approval names unknown finding ids: {unknown}")
    return [indexed[finding_id] for finding_id in approved_ids]


def _sources(workspace: Path) -> dict[str, Any] | None:
    path = workspace / ".monolithic-code-review" / "sources.json"
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, json.JSONDecodeError) as error:
        raise GuardError(f"invalid sources document: {path}: {error}") from error
    match raw:
        case {"version": 2}:
            try:
                return validate_sources(raw)
            except ContractError as error:
                raise GuardError(f"invalid v2 sources document: {path}: {error}") from error
        case dict():
            return None
        case _:
            raise GuardError(f"invalid sources document: {path}")


def _identity(workspace: Path, payload: dict[str, Any], sources: dict[str, Any] | None) -> dict[str, str] | None:
    match (sources, payload.get("review_type") in PR_SCOPED_REVIEW_TYPES):
        case (dict() as binding, True):
            repository = f"{binding['scm'].get('owner', '')}/{binding['scm'].get('repo', '')}".strip("/")
            pull_request_id = str(payload.get("pull_request_id", ""))
            _require(bool(repository and pull_request_id),
                     "a PR-scoped v2 review requires scm owner/repo and pull_request_id identity")
            return {"workspace": str(workspace), "repository": repository, "pull_request_id": pull_request_id,
                    "binding_digest": binding_digest(binding, prevalidated=True)}
        case _:
            return None


def create_checkpoint(workspace: Path, payload: dict[str, Any],
                      quota: dict[str, str] | None = None) -> Path:
    match payload.get("review_scope"):
        case None:
            pass  # Conditional discovery may bind it once through the same checkpoint.
        case scope:
            validate_scope(scope, payload["review_type"])
    sources = _sources(workspace)
    identity = _identity(workspace, payload, sources)
    run_id = uuid4().hex
    initial = {
        "schema_version": 2 if sources is not None else 1,
        "posting_enabled": identity is not None,
        "run_id": run_id, "created_at": datetime.now(UTC).isoformat(),
        "status": "paused" if (quota or {}).get("state") == "paused" else "running",
        "input": payload, "scope_required": True, "worker_results": [], "input_exchanges": [], "approved_finding_ids": [],
        **({"quota": quota} if quota is not None else {}),
        **({"identity": identity, "attempted_finding_ids": [], "pending_posts": {}, "post_outcomes": []}
           if identity is not None else {}),
    }
    return checkpoints.create_review(workspace, run_id, initial)


def _failed(checkpoint: dict[str, Any], reason: str, now: str) -> dict[str, Any]:
    return {**checkpoint, "status": "failed", "failure_reason": reason, "failed_at": now}


def worker_transition(checkpoint: dict[str, Any], result: dict[str, Any], now: str) -> dict[str, Any]:
    _require(checkpoint.get("status") == "running", "cannot append a worker result to a terminal or paused checkpoint")
    _require(result["status"] != "needs_input", "a needs_input result must be recorded with request-input, not append-result")
    previous = checkpoint["worker_results"]
    _require(not previous or previous[-1]["status"] == "incomplete",
             "the lifecycle result is already final; do not repeat it")
    _require(not previous or not previous[-1].get("worker_id") or
             previous[-1]["worker_id"] == result.get("worker_id"), "worker result does not match the retained worker")
    exchanges = checkpoint.get("input_exchanges", [])
    _require(not exchanges or exchanges[-1].get("phase") == "discovery" or not exchanges[-1].get("worker_id") or
             exchanges[-1]["worker_id"] == result.get("worker_id"), "result does not match the resumed question worker")
    match result["status"]:
        case "complete":
            validate_complete_scope(checkpoint, result, validator=True)
    updated = {**checkpoint, "worker_results": [*previous, result]}
    match (result["status"], len(previous)):
        case ("blocked", _):
            return _failed(updated, "Lifecycle validation blocked: " + str(result["recommended_next_action"]), now)
        case ("incomplete", n) if n >= 1:
            return _failed(updated, "Lifecycle validation remains incomplete after one bounded recovery.", now)
        case _:
            return updated


def adversarial_transition(checkpoint: dict[str, Any], result: dict[str, Any], now: str,
                           metadata_fields: frozenset[str]) -> dict[str, Any]:
    workers = checkpoint.get("worker_results", [])
    _require(checkpoint.get("status") == "running" and bool(workers),
             "an adversarial result requires one completed lifecycle result")
    lifecycle = workers[-1]
    _require(lifecycle["status"] == "complete",
             f"lifecycle validation is {lifecycle['status']}; complete it before adversarial review")
    _require(not checkpoint.get("adversarial_result"), "the independent adversarial pass cannot be repeated")
    result = validate_adversarial_result(result, {f["id"] for f in lifecycle["findings"]}, metadata_fields)
    match result["status"]:
        case "complete":
            validate_complete_scope(checkpoint, result, validator=False)
    updated = {**checkpoint, "adversarial_result": result}
    match result["status"]:
        case "complete":
            return {**updated, "status": "pending_approval"}
        case _:
            return _failed(updated, "Adversarial review did not complete: " + str(result["recommended_next_action"]), now)


def request_transition(checkpoint: dict[str, Any], result: dict[str, Any], now: str) -> dict[str, Any]:
    _require(checkpoint.get("status") == "running", "only a running checkpoint can request user input")
    questions = validate_input_request(result)
    phase = result.get("phase", "validator")
    _require(phase in ("discovery", "validator"), "user questions require a discovery or validator phase")
    answered = {q["id"] for entry in checkpoint.get("input_exchanges", [])
                if entry.get("phase", "validator") == phase and entry.get("worker_id") == result.get("worker_id")
                for q in entry["questions"]}
    _require(not set(_ids(questions, "question")) & answered, "question already answered; use recorded input")
    workers = checkpoint.get("worker_results", [])
    _require(not workers or workers[-1]["status"] == "incomplete", "the lifecycle result is already final")
    _require(not workers or not workers[-1].get("worker_id") or
             workers[-1]["worker_id"] == result.get("worker_id"), "question does not match retained worker")
    return {**checkpoint, "status": "pending_input",
            "pending_input": {"agent": result.get("agent"), "phase": phase, "worker_id": result.get("worker_id"),
                              "questions": questions, "requested_at": now}}


def resolve_transition(checkpoint: dict[str, Any], answers: dict[str, Any], now: str) -> dict[str, Any]:
    _require(checkpoint.get("status") == "pending_input", "no pending input request to resolve")
    pending = checkpoint["pending_input"]
    resolved = reconcile_answers(pending["questions"], answers)
    return {**{k: v for k, v in checkpoint.items() if k != "pending_input"},
            "status": "running",
            "input_exchanges": [*checkpoint.get("input_exchanges", []),
                                {**pending, "answers": resolved, "resolved_at": now}]}


def complete_transition(checkpoint: dict[str, Any], approved_ids: list[str], now: str) -> dict[str, Any]:
    _require(checkpoint.get("status") == "pending_approval", "only a pending-approval checkpoint can be completed")
    workers = checkpoint["worker_results"]
    challenge = checkpoint.get("adversarial_result", {})
    # Historical incomplete holds may close with no posting; they never become
    # postable. Preserve their evidence and let the next run review anew.
    _require(not approved_ids or (workers[-1]["status"] == "complete" and challenge.get("status") == "complete"),
             "posting approval requires completed validation and challenge")
    accepted = {d["id"] for d in challenge.get("decisions", []) if d["disposition"] == "accepted"}
    approved = reconcile_approval(workers[-1]["findings"], approved_ids)
    _require({f["id"] for f in approved} <= accepted, "approval includes findings not accepted by the adversarial pass")
    postable = bool(approved) and isinstance(checkpoint.get("identity"), dict) and checkpoint.get("posting_enabled", True)
    return {**checkpoint, "approved_finding_ids": [item["id"] for item in approved],
            "posting_enabled": postable, "status": "approved" if postable else "completed",
            "approved_at" if postable else "completed_at": now}


def bind_scope_transition(checkpoint: dict[str, Any], scope: dict[str, Any]) -> dict[str, Any]:
    _require(checkpoint.get("status") == "running" and not checkpoint.get("worker_results") and
             not checkpoint.get("adversarial_result"), "scope must be bound before lifecycle validation")
    previous = checkpoint["input"].get("review_scope")
    _require(previous is None or previous == scope, "review scope is already frozen; start a new review for a different scope")
    return {**checkpoint, "scope_required": True,
            "input": {**checkpoint["input"], "review_scope": validate_scope(scope, checkpoint["input"]["review_type"])}}


def bind_scope(path: Path, scope: dict[str, Any]) -> dict[str, Any]:
    return checkpoints.transition(path, lambda cp, _: bind_scope_transition(cp, scope))


def append_worker_result(path: Path, result: dict[str, Any], metadata_fields: frozenset[str]) -> dict[str, Any]:
    return checkpoints.transition(path, lambda cp, now: worker_transition(
        cp, validate_phase_result(result, cp["input"]["selected_skill"], metadata_fields), now))


def append_adversarial_result(path: Path, result: dict[str, Any], metadata_fields: frozenset[str]) -> dict[str, Any]:
    return checkpoints.transition(path, lambda cp, now: adversarial_transition(cp, result, now, metadata_fields))


def request_input(path: Path, result: dict[str, Any]) -> dict[str, Any]:
    return checkpoints.transition(path, lambda cp, now: request_transition(cp, result, now))


def resolve_input(path: Path, answers: dict[str, Any]) -> dict[str, Any]:
    return checkpoints.transition(path, lambda cp, now: resolve_transition(cp, answers, now))


def complete_checkpoint(path: Path, approved_ids: list[str]) -> dict[str, Any]:
    return checkpoints.transition(path, lambda cp, now: complete_transition(cp, approved_ids, now))
