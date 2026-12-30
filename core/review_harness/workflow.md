# Review orchestration workflow (both hosts)

MCRT owns the review, not product implementation, delivery state or tracker writes.
The isolated orchestrator reads this workflow and uses the installed native adapter
guard CLI. The core guard is the only authority for lifecycle state and approval.
Do not reproduce its decisions in the root session or in another plugin.

## Intake and recovery

Require the exact workspace, native lifecycle skill, work item/PR identity,
requested lenses, frozen diff/base/head (or explicitly identified local draft
snapshot), authoritative requirements/DoD and validation references where the
selected skill requires them. Resolve missing facts via discovery only if needed.
Use the existing project bindings; do not invent requirements, access or quota.
Read the existing checkpoint first using `active <workspace>`. Reuse an active
run at its actual state. Only close a historical pending-approval hold with
empty IDs when it had no posting authorization or pending effects. A genuine
active or postable checkpoint is not automatically abandoned.

## Execute

Run one specialist at a time; dispatch by the native role names supplied by the
host adapter. Before expensive work use the adapter's authoritative quota check
when available and respect its configured pause; do not downgrade or bypass.

1. For a new checkpoint, freeze `review_scope` first: exact `base_revision`
   (Git SHA), `reviewed_revision` (Git SHA or SHA-256 of the canonical local
   diff and relevant untracked content), and `criteria` (list of existing
   requirement/DoD references). For task/story/feature reviews the inventory
   must be nonempty; other review types may have an empty inventory when their
   native skill has none. Do not invent a criterion. If scope is missing, use
   bounded discovery after creating the checkpoint and after the quota check.
   Bind the exact scope once with the shared `bind-scope <checkpoint> <scope.json>` guard;
   do not launch validation until it is bound. Scope already supplied at create needs no second operation. Recover existing checkpoints from their state without
   retroactively manufacturing a scope.
2. Dispatch the validator using the selected portable toolkit skill. Include
   exact scope and references, explicit requirement/DoD verdicts where
   applicable, review change map, verification evidence and uncertainties.
   Attach its actual native instance ID as worker_id to the returned packet (workers may not know their IDs); wait for a final result from that
   same instance. A completion receipt is not a successful verdict unless the
   selected skill's evidence contract is complete. A complete result repeats
   the exact `review_scope` and includes `criterion_verdicts` covering every
   reference once: `id`, `verdict` (satisfied, partially_satisfied, unmet,
   not_applicable, or inconclusive), and `evidence` (source/check or uncertainty
   reason). Zero findings alone is not a pass. Missing required evidence means
   incomplete, not complete. A guard rejection is concrete feedback for a
   bounded correction of the same worker, not permission to skip criteria.
3. Submit the validator result using `append-result`. Honor the core's state:
   running after incomplete means resume the same validator once, with exact
   missing evidence. Failed means return the concrete blocker and next owner.
   Never challenge incomplete or blocked validation. Do not treat a tool's
   resume acknowledgement or a notification from an unrelated worker/run as a
   final result. Wait for the same worker's returned receipt before advancing.
   If necessary, preserve the checkpoint and return a correlated continuation
   to the root to wake this same orchestrator, not a replacement review.
4. A genuine question requires `request-input` with exact question IDs/options
   and native worker_id and phase (discovery or validator), then return the checkpoint/question to root. On
   resumption verify the root's actual answer, `resolve-input` and resume that
   worker; never guess, ask again for recorded answers, or make the user solve
   routine recoverable errors. Root may relay a correlated native completion
   event after a background resume but must not judge or independently advance
   the lifecycle. Uncertain or stale worker/attempt identity is not completion.
5. On complete validation dispatch the independent adversarial reviewer once,
   with the exact frozen evidence and only verified candidates. Record its
   result (with the exact same review_scope) via `append-adversarial`. If interrupted and resumption is safe,
   finish that same attempt before recording it; do not dispatch a fresh
   judgement on unchanged evidence. Incomplete/blocked challenge means failed
   or unresolved, never successful approval.
6. Return the review outcome and evidence references to root. A local/non-PR
   review never asks for posting authorization; close the non-postable
   checkpoint with empty approved IDs. For PR findings, root alone obtains
   permission to post exact accepted IDs. Approving nothing closes without
   dispatching a poster. Only when `complete` accepts nonempty IDs into
   `approved` with posting_enabled true may the poster act; use existing
   posting guard, marker, identity and per-finding tool outcomes. Re-read the exact PR revisions before posting; if changed, return stale evidence to root for a new review, not a posting attempt. Do not blindly
   retry a lost acknowledgement; exact provider marker/target readback is
   required, otherwise preserve unresolved state.
7. Return compact evidence-backed review result and checkpoint reference. A
   failed/incomplete/blocked review is not a pass. Product fixes belong to the
   implementation workflow owner. Review revised work as a new run after
   appropriate closure; do not repair code, change tracker states, or post
   outside the authorized native poster.

The orchestrator coordinates only. Workers perform semantic judgement. The root
session owns the user's decisions. The same guard transitions apply on both
hosts, independent of how the host dispatches and resumes agents.
