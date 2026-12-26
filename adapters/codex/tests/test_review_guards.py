from __future__ import annotations

import importlib.util
import json
import tempfile
import unittest
from pathlib import Path


ADAPTER = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("mcrt_review_guards", ADAPTER / "mcrt_review_guards.py")
assert SPEC is not None and SPEC.loader is not None
GUARDS = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(GUARDS)


REVIEW_SCOPE = {"base_revision": "a" * 40, "reviewed_revision": "b" * 40, "criteria": ["FR-1"]}
CRITERION_VERDICTS = [{"id": "FR-1", "verdict": "satisfied", "evidence": "verified test receipt"}]


def review_input(workspace: Path, **overrides):
    return {
        "workspace": str(workspace),
        "review_type": "task",
        "decision": "hold",
        "review_scope": REVIEW_SCOPE,
        **overrides,
    }


def write_v2_sources(workspace: Path) -> None:
    directory = workspace / ".monolithic-code-review"
    directory.mkdir(parents=True, exist_ok=True)
    value = {
        "version": 2,
        "scm": {"owner": "Monolith-INC", "repo": "mcrt", "capabilities": {}, "unsupported": []},
        "tracker": {"capabilities": {}, "unsupported": []},
    }
    (directory / "sources.json").write_text(json.dumps(value), encoding="utf-8")


def phase_result(**overrides):
    return {
        "status": "complete",
        "model": "gpt-6.1-terra",
        "reasoning": "medium",
        "selected_skill": "review-task",
        "review_scope": REVIEW_SCOPE,
        "criterion_verdicts": CRITERION_VERDICTS,
        "findings": [{"id": "finding-1", "verdict": "VERIFIED"}],
        "local_uncertainty": [],
        "recommended_next_action": "await approval",
        **overrides,
    }


def adversarial_result(**overrides):
    return {
        "status": "complete",
        "model": "gpt-6.2-sol",
        "reasoning": "high",
        "decisions": [{"id": "finding-1", "disposition": "accepted"}],
        "review_scope": REVIEW_SCOPE,
        "recommended_next_action": "await approval",
        **overrides,
    }


class ReviewGuardTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.workspace = Path(self.temp.name) / "workspace"
        self.workspace.mkdir()

    def tearDown(self):
        self.temp.cleanup()

    def test_routes_all_declared_review_types(self):
        for review_type, skill in GUARDS.REVIEW_SKILLS.items():
            self.assertEqual(GUARDS.validate_input(review_input(self.workspace, review_type=review_type))["selected_skill"], skill)

    def test_post_requires_explicit_finding_ids(self):
        with self.assertRaisesRegex(GUARDS.GuardError, "requires at least one"):
            GUARDS.validate_input(review_input(self.workspace, decision="post"))

    def test_quota_stops_at_exactly_fifty_percent(self):
        self.assertEqual(GUARDS.evaluate_quota({"kind": "remaining", "percent": 50}, 50)["reason"], "PAUSED_7D_QUOTA_THRESHOLD")
        self.assertEqual(GUARDS.evaluate_quota({"kind": "used", "percent": 50}, 50)["reason"], "PAUSED_7D_QUOTA_THRESHOLD")

    def test_fractional_threshold_has_equivalent_used_and_remaining_boundary(self):
        self.assertEqual(GUARDS.evaluate_quota({"kind":"remaining","percent":99.9},0.1)["state"],"paused")
        self.assertEqual(GUARDS.evaluate_quota({"kind":"used","percent":0.1},0.1)["state"],"paused")
        self.assertEqual(GUARDS.evaluate_quota({"kind":"remaining","percent":99.91},0.1)["state"],"available")

    def test_explicit_project_choice_is_used_by_both_guard_paths(self):
        config = self.workspace / ".monolithic-code-review" / "sources.json"
        config.parent.mkdir()
        config.write_text(json.dumps({"quota_used_threshold": 95}))
        for kind, available, paused in (("used", 94.99, 95), ("remaining", 5.01, 5)):
            def evaluate(percent):
                return GUARDS.configured_quota({"workspace": str(self.workspace), "quota_signal": {"kind": kind, "percent": percent}})
            self.assertEqual(evaluate(available)["state"], "available")
            self.assertEqual(evaluate(paused)["reason"], "PAUSED_7D_QUOTA_THRESHOLD")
            self.assertEqual(evaluate(True)["reason"], "PAUSED_7D_QUOTA_SIGNAL_AMBIGUOUS")
        for value in (None, True, "95", -1, 101, float("nan"), float("inf")):
            config.write_text(json.dumps({"quota_used_threshold": value}))
            with self.assertRaises(GUARDS.GuardError):
                GUARDS.configured_quota({"workspace": str(self.workspace), "quota_signal": "unavailable"})
        config.write_text("{}")
        with self.assertRaises(GUARDS.GuardError):
            GUARDS.configured_quota({"workspace": str(self.workspace), "quota_signal": "unavailable"})

    def test_ambiguous_quota_signal_pauses(self):
        self.assertEqual(GUARDS.evaluate_quota({"percent": 55}, 50)["reason"], "PAUSED_7D_QUOTA_SIGNAL_AMBIGUOUS")

    def test_checkpoint_requires_one_active_run_and_reconciles_approval(self):
        payload = GUARDS.validate_input(review_input(self.workspace))
        checkpoint = GUARDS.create_checkpoint(self.workspace, payload, GUARDS.evaluate_quota("unavailable", 50))
        with self.assertRaisesRegex(GUARDS.GuardError, "active"):
            GUARDS.create_checkpoint(self.workspace, payload, GUARDS.evaluate_quota("unavailable", 50))
        GUARDS.append_worker_result(checkpoint, phase_result())
        GUARDS.append_adversarial_result(checkpoint, adversarial_result())
        completed = GUARDS.complete_checkpoint(checkpoint, ["finding-1"])
        self.assertEqual(completed["status"], "completed")
        self.assertEqual(completed["approved_finding_ids"], ["finding-1"])

    def test_incomplete_lifecycle_requires_recovery_before_sol(self):
        payload = GUARDS.validate_input(review_input(self.workspace))
        path = GUARDS.create_checkpoint(self.workspace, payload, GUARDS.evaluate_quota("unavailable", 50))
        incomplete = phase_result(status="incomplete", findings=[], local_uncertainty=["Missing requirement evidence"])
        first = GUARDS.append_worker_result(path, incomplete)
        self.assertEqual(first["status"], "running")
        with self.assertRaisesRegex(GUARDS.GuardError, "incomplete"):
            GUARDS.append_adversarial_result(path, adversarial_result(decisions=[]))
        self.assertEqual(json.loads(path.read_text())["worker_results"], [incomplete])
        with self.assertRaisesRegex(GUARDS.GuardError, "pending-approval"):
            GUARDS.complete_checkpoint(path, [])
        recovered = GUARDS.append_worker_result(path, phase_result())
        self.assertEqual(len(recovered["worker_results"]), 2)
        GUARDS.append_adversarial_result(path, adversarial_result())
        self.assertEqual(GUARDS.complete_checkpoint(path, [])["status"], "completed")

    def test_recovery_exhaustion_is_failed_not_approved_or_stalled(self):
        payload = GUARDS.validate_input(review_input(self.workspace))
        path = GUARDS.create_checkpoint(self.workspace, payload, GUARDS.evaluate_quota("unavailable", 50))
        incomplete = phase_result(status="incomplete", findings=[], local_uncertainty=["Missing required evidence"])
        GUARDS.append_worker_result(path, incomplete)
        failed = GUARDS.append_worker_result(path, incomplete)
        self.assertEqual(failed["status"], "failed")
        self.assertEqual(len(failed["worker_results"]), 2)
        self.assertIn("bounded recovery", failed["failure_reason"])
        self.assertIsNone(GUARDS.active_checkpoint(self.workspace))
        with self.assertRaises(GUARDS.GuardError):
            GUARDS.append_adversarial_result(path, adversarial_result(decisions=[]))
        with self.assertRaises(GUARDS.GuardError):
            GUARDS.complete_checkpoint(path, [])
        with self.assertRaises(GUARDS.GuardError):
            GUARDS.append_worker_result(path, phase_result())

    def test_v2_approval_binds_repository_identity_for_the_post_hook(self):
        write_v2_sources(self.workspace)
        payload = GUARDS.validate_input(review_input(
            self.workspace, review_type="story-postflight", pull_request_id="42",
        ))
        checkpoint = GUARDS.create_checkpoint(
            self.workspace, payload, GUARDS.evaluate_quota("unavailable", 50),
        )
        GUARDS.append_worker_result(checkpoint, phase_result(selected_skill="review-story-postflight"))
        GUARDS.append_adversarial_result(checkpoint, adversarial_result())
        completed = GUARDS.complete_checkpoint(checkpoint, ["finding-1"])
        self.assertEqual(completed["schema_version"], 2)
        self.assertTrue(completed["posting_enabled"])
        self.assertEqual(completed["status"], "approved")
        self.assertEqual(completed["identity"]["repository"], "Monolith-INC/mcrt")
        self.assertEqual(completed["identity"]["pull_request_id"], "42")

    def test_malformed_or_unverified_result_is_rejected(self):
        with self.assertRaisesRegex(GUARDS.GuardError, "missing fields"):
            GUARDS.validate_phase_result({}, "review-task")
        with self.assertRaisesRegex(GUARDS.GuardError, "must be VERIFIED"):
            GUARDS.validate_phase_result(phase_result(findings=[{"id": "finding-1", "verdict": "INCONCLUSIVE"}]), "review-task")

    def test_unknown_approval_is_rejected(self):
        with self.assertRaisesRegex(GUARDS.GuardError, "unknown"):
            GUARDS.reconcile_approval([{"id": "finding-1", "verdict": "VERIFIED"}], ["other"])

    def test_rejected_adversarial_finding_cannot_be_approved(self):
        payload = GUARDS.validate_input(review_input(self.workspace))
        checkpoint = GUARDS.create_checkpoint(self.workspace, payload, GUARDS.evaluate_quota("unavailable", 50))
        GUARDS.append_worker_result(checkpoint, phase_result())
        GUARDS.append_adversarial_result(checkpoint, adversarial_result(decisions=[{"id": "finding-1", "disposition": "rejected"}]))
        with self.assertRaisesRegex(GUARDS.GuardError, "not accepted"):
            GUARDS.complete_checkpoint(checkpoint, ["finding-1"])


class PostingEligibilityTest(unittest.TestCase):
    """A review that has no pull request must not be treated as postable."""

    NON_PR_TYPES = ("task", "story-preflight", "feature")

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.workspace = Path(self.temp.name) / "workspace"
        self.workspace.mkdir()
        write_v2_sources(self.workspace)

    def quota(self):
        return GUARDS.evaluate_quota("unavailable", 50)

    def run_to_approval(self, review_type: str, **overrides):
        payload = GUARDS.validate_input(review_input(self.workspace, review_type=review_type, **overrides))
        checkpoint = GUARDS.create_checkpoint(self.workspace, payload, self.quota())
        GUARDS.append_worker_result(checkpoint, phase_result(selected_skill=GUARDS.REVIEW_SKILLS[review_type]))
        GUARDS.append_adversarial_result(checkpoint, adversarial_result())
        return GUARDS.complete_checkpoint(checkpoint, ["finding-1"])

    def test_a_non_pr_review_needs_no_pull_request_id(self):
        for review_type in self.NON_PR_TYPES:
            with self.subTest(review_type=review_type):
                payload = GUARDS.validate_input(review_input(self.workspace, review_type=review_type, work_item_id="WI-1"))
                path = GUARDS.create_checkpoint(self.workspace, payload, self.quota())
                checkpoint = json.loads(path.read_text(encoding="utf-8"))
                self.assertFalse(checkpoint["posting_enabled"])
                self.assertNotIn("identity", checkpoint)
                # Close the run so the next review type gets a fresh workspace slot.
                path.write_text(json.dumps(dict(checkpoint, status="abandoned")), encoding="utf-8")

    def test_a_non_pr_review_completes_without_becoming_postable(self):
        for review_type in self.NON_PR_TYPES:
            with self.subTest(review_type=review_type):
                temp = tempfile.TemporaryDirectory()
                self.addCleanup(temp.cleanup)
                self.workspace = Path(temp.name) / "workspace"
                self.workspace.mkdir()
                write_v2_sources(self.workspace)
                checkpoint = self.run_to_approval(review_type, work_item_id="WI-1")
                self.assertEqual(checkpoint["status"], "completed")
                self.assertFalse(checkpoint["posting_enabled"])

    def test_a_non_pr_review_cannot_request_a_post(self):
        for review_type in self.NON_PR_TYPES:
            with self.subTest(review_type=review_type):
                with self.assertRaisesRegex(GUARDS.GuardError, "post"):
                    GUARDS.validate_input(review_input(
                        self.workspace, review_type=review_type, decision="post",
                        approved_finding_ids=["finding-1"],
                    ))

    def test_a_pr_scoped_review_binds_posting_identity(self):
        checkpoint = self.run_to_approval("story-postflight", pull_request_id="42")
        self.assertEqual(checkpoint["status"], "approved")
        self.assertTrue(checkpoint["posting_enabled"])
        self.assertEqual(checkpoint["identity"]["repository"], "Monolith-INC/mcrt")
        self.assertEqual(checkpoint["identity"]["pull_request_id"], "42")

    def test_a_pr_scoped_review_still_requires_its_pull_request_id(self):
        payload = GUARDS.validate_input(review_input(self.workspace, review_type="story-postflight"))
        with self.assertRaisesRegex(GUARDS.GuardError, "pull_request_id"):
            GUARDS.create_checkpoint(self.workspace, payload, self.quota())

    def test_an_attempting_checkpoint_is_not_active(self):
        payload = GUARDS.validate_input(review_input(self.workspace, review_type="task", work_item_id="WI-1"))
        path = GUARDS.create_checkpoint(self.workspace, payload, self.quota())
        checkpoint = json.loads(path.read_text(encoding="utf-8"))
        path.write_text(json.dumps(dict(checkpoint, status="attempting")), encoding="utf-8")
        self.assertIsNone(GUARDS.active_checkpoint(self.workspace))


if __name__ == "__main__":
    unittest.main()
