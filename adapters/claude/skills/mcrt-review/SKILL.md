---
name: mcrt-review
description: Start a contract-bound Monolithic Code Review Toolkit run through isolated native agents.
---

# MCRT review entry

The project must have a validated `.monolithic-code-review/sources.json`.
If setup is missing, use the native review-setup skill. Supply the structured
review request (workspace, review type, exact work item/PR and evidence) to
the named `mcrt-review-orchestrator` subagent. It follows the shared workflow
at `__MCRT_ADAPTER_ROOT__/../../core/review_harness/workflow.md` and uses the
native guard. Root does not implement or duplicate its review lifecycle.

Receive the compact result. For genuine human questions or posting decisions,
use AskUserQuestion only when needed, then SendMessage to resume the same
orchestrator by its native agent ID with the actual answer. A completion
notification from a resumed worker must match the expected checkpoint/worker
before relaying it to that same orchestrator. Do not treat a SendMessage
acknowledgement as a completed review.

Posting is separate, via an explicit root authorization and only the
`approved` checkpoint state. Approving nothing closes the run; no poster is dispatched. Root never posts or judges findings itself. A failed or incomplete
review is not a successful review. Native product fixes remain outside MCRT.
