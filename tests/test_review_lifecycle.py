"""The two public adapter entry points must implement the same lifecycle."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from adapters.claude import mcrt_review_guards as claude
from adapters.codex import mcrt_review_guards as codex
from core.review_harness import checkpoints


SCOPE = {"base_revision": "a" * 40, "reviewed_revision": "b" * 40, "criteria": ["FR-1"]}


class ReviewLifecycleParityTest(unittest.TestCase):
    def run_checkpoint(self, host, workspace: Path):
        folder = workspace / ".monolithic-code-review"
        folder.mkdir()
        (folder / "sources.json").write_text(json.dumps({
            "version": 2, "scm": {"owner": "example", "repo": "review", "capabilities": {}, "unsupported": []},
            "tracker": {"capabilities": {}, "unsupported": []},
        }))
        payload = host.validate_input({
            "workspace": str(workspace), "review_type": "story-postflight", "pull_request_id": "42", "review_scope": SCOPE,
        })
        return host.create_checkpoint(workspace, payload)

    def phase(self, status: str = "complete", **fields):
        return {
            "status": status, "model": "canary", "reasoning": "medium", "agent": "validator",
            "worker_id": "worker-1", "selected_skill": "review-story-postflight", "review_scope": SCOPE,
            "criterion_verdicts": [{"id": "FR-1", "verdict": "satisfied", "evidence": "verified test"}],
            "findings": [{"id": "f1", "verdict": "VERIFIED"}], "local_uncertainty": [],
            "recommended_next_action": "next exact step", **fields,
        }

    def challenge(self, status: str = "complete", **fields):
        return {"status": status, "model": "canary", "reasoning": "high", "agent": "adversarial",
                "decisions": [{"id": "f1", "disposition": "accepted"}], "review_scope": SCOPE,
                "recommended_next_action": "next exact step", **fields}

    def test_blocked_result_is_terminal_not_challengeable(self):
        for host in (codex, claude):
            with self.subTest(host=host.__name__), tempfile.TemporaryDirectory() as tmp:
                path = self.run_checkpoint(host, Path(tmp))
                state = host.append_worker_result(path, self.phase("blocked"))
                self.assertEqual(state["status"], "failed")
                self.assertIn("next exact step", state["failure_reason"])
                with self.assertRaises(host.GuardError):
                    host.append_adversarial_result(path, self.challenge())
                self.assertEqual(checkpoints.inspect(path), state)

    def test_resume_same_worker_and_reject_unrelated_result(self):
        for host in (codex, claude):
            with self.subTest(host=host.__name__), tempfile.TemporaryDirectory() as tmp:
                path = self.run_checkpoint(host, Path(tmp))
                initial = host.append_worker_result(path, self.phase("incomplete"))
                self.assertEqual(initial["status"], "running")
                with self.assertRaisesRegex(host.GuardError, "incomplete"):
                    host.append_adversarial_result(path, self.challenge())
                with self.assertRaisesRegex(host.GuardError, "retained worker"):
                    host.append_worker_result(path, self.phase(worker_id="other"))
                self.assertEqual(checkpoints.inspect(path), initial)
                host.append_worker_result(path, self.phase())
                self.assertEqual(host.append_adversarial_result(path, self.challenge())["status"], "pending_approval")

    def test_retry_exhaustion_is_terminal(self):
        for host in (codex, claude):
            with self.subTest(host=host.__name__), tempfile.TemporaryDirectory() as tmp:
                path = self.run_checkpoint(host, Path(tmp))
                host.append_worker_result(path, self.phase("incomplete"))
                self.assertEqual(host.append_worker_result(path, self.phase("incomplete"))["status"], "failed")
                self.assertIsNone(host.active_checkpoint(Path(tmp)))

    def test_questions_round_trip_shared(self):
        for host in (codex, claude):
            with self.subTest(host=host.__name__), tempfile.TemporaryDirectory() as tmp:
                path = self.run_checkpoint(host, Path(tmp))
                response = self.phase("needs_input", questions=[{"id": "q1", "question": "Which source?"}])
                self.assertEqual(host.request_input(path, response)["status"], "pending_input")
                with self.assertRaises(host.GuardError):
                    host.append_worker_result(path, self.phase())
                with self.assertRaises(host.GuardError):
                    host.resolve_input(path, {"other": "answer"})
                resolved = host.resolve_input(path, {"q1": "answer"})
                self.assertEqual(resolved["status"], "running")
                self.assertEqual(resolved["input_exchanges"][0]["worker_id"], "worker-1")
                with self.assertRaises(host.GuardError):
                    host.resolve_input(path, {"q1": "answer"})
                with self.assertRaisesRegex(host.GuardError, "already answered"):
                    host.request_input(path, response)

    def test_empty_approval_closes_even_when_postable_identity_exists(self):
        for host in (codex, claude):
            with self.subTest(host=host.__name__), tempfile.TemporaryDirectory() as tmp:
                workspace = Path(tmp)
                path = self.run_checkpoint(host, workspace)
                host.append_worker_result(path, self.phase())
                host.append_adversarial_result(path, self.challenge())
                state = host.complete_checkpoint(path, [])
                self.assertEqual(state["status"], "completed")
                self.assertEqual(state["approved_finding_ids"], [])
                self.assertFalse(state["posting_enabled"])
                self.assertIsNone(host.active_checkpoint(workspace))

    def test_historical_incomplete_hold_may_close_but_never_post(self):
        for host in (codex, claude):
            with self.subTest(host=host.__name__), tempfile.TemporaryDirectory() as tmp:
                path = self.run_checkpoint(host, Path(tmp))
                state = {**checkpoints.inspect(path), "status": "pending_approval",
                         "worker_results": [self.phase("incomplete")], "adversarial_result": self.challenge()}
                path.write_text(json.dumps(state))
                with self.assertRaisesRegex(host.GuardError, "completed validation"):
                    host.complete_checkpoint(path, ["f1"])
                closed = host.complete_checkpoint(path, [])
                self.assertEqual(closed["status"], "completed")
                self.assertEqual(closed["worker_results"], state["worker_results"])

    def test_incomplete_challenge_does_not_permit_posting_or_repeat(self):
        for host in (codex, claude):
            with self.subTest(host=host.__name__), tempfile.TemporaryDirectory() as tmp:
                path = self.run_checkpoint(host, Path(tmp))
                host.append_worker_result(path, self.phase())
                state = host.append_adversarial_result(path, self.challenge("incomplete"))
                self.assertEqual(state["status"], "failed")
                with self.assertRaises(host.GuardError):
                    host.append_adversarial_result(path, self.challenge())
                with self.assertRaises(host.GuardError):
                    host.complete_checkpoint(path, ["f1"])

    def test_inflight_approved_post_is_not_closed_as_old_hold(self):
        for host in (codex, claude):
            with self.subTest(host=host.__name__), tempfile.TemporaryDirectory() as tmp:
                path = self.run_checkpoint(host, Path(tmp))
                host.append_worker_result(path, self.phase())
                host.append_adversarial_result(path, self.challenge())
                host.complete_checkpoint(path, ["f1"])
                state = checkpoints.inspect(path)
                with self.assertRaises(host.GuardError):
                    host.complete_checkpoint(path, [])
                self.assertEqual(checkpoints.inspect(path), state)


    def test_new_review_cannot_complete_without_frozen_scope(self):
        for host in (codex, claude):
            with self.subTest(host=host.__name__), tempfile.TemporaryDirectory() as tmp:
                payload = host.validate_input({"workspace": tmp, "review_type": "story-preflight"})
                path = host.create_checkpoint(Path(tmp), payload)
                result = self.phase(selected_skill="review-story-preflight")
                with self.assertRaisesRegex(host.GuardError, "bind"):
                    host.append_worker_result(path, result)
                host.bind_scope(path, SCOPE)
                with self.assertRaisesRegex(host.GuardError, "already frozen"):
                    host.bind_scope(path, {**SCOPE, "reviewed_revision": "c" * 40})
                self.assertEqual(host.append_worker_result(path, result)["status"], "running")

    def test_false_complete_or_wrong_revision_cannot_advance(self):
        for host in (codex, claude):
            with self.subTest(host=host.__name__), tempfile.TemporaryDirectory() as tmp:
                path = self.run_checkpoint(host, Path(tmp))
                before = checkpoints.inspect(path)
                for bad in (self.phase(criterion_verdicts=[]),
                            self.phase(review_scope={**SCOPE, "reviewed_revision": "c" * 40})):
                    with self.assertRaises(host.GuardError):
                        host.append_worker_result(path, bad)
                    self.assertEqual(checkpoints.inspect(path), before)
                host.append_worker_result(path, self.phase())
                with self.assertRaisesRegex(host.GuardError, "frozen scope"):
                    host.append_adversarial_result(path, self.challenge(review_scope={**SCOPE, "reviewed_revision": "d" * 40}))
                self.assertEqual(checkpoints.inspect(path)["status"], "running")


    def test_discovery_question_does_not_bind_later_validator_identity(self):
        for host in (codex, claude):
            with self.subTest(host=host.__name__), tempfile.TemporaryDirectory() as tmp:
                payload = host.validate_input({"workspace": tmp, "review_type": "story-preflight"})
                path = host.create_checkpoint(Path(tmp), payload)
                host.request_input(path, self.phase("needs_input", phase="discovery", worker_id="discovery-1",
                                                   questions=[{"id": "q1", "question": "Which source?"}]))
                host.resolve_input(path, {"q1": "reference"})
                host.bind_scope(path, SCOPE)
                self.assertEqual(host.append_worker_result(path, self.phase(selected_skill="review-story-preflight"))["status"], "running")
