# Codex review-orchestrator adapter

This companion adapter adds isolated Codex custom agents around the portable
Monolithic Code Review Toolkit skills. It is intentionally outside
`plugins/monolithic-code-review-toolkit/`: the portable payload contract ships
only `SKILL.md` files and cannot carry custom agents or deterministic helpers.
It requires Python 3.12+ for its installer and deterministic guard utility.

## Install

Install the plugin using the normal marketplace or release-payload method first.
Then install this adapter into the trusted Codex scope you chose:

```bash
python3.12 adapters/codex/install_codex_adapter.py --scope project --project /path/to/repository
python3.12 adapters/codex/install_codex_adapter.py --scope user
```

Use `--dry-run` to inspect the target without writing. The installer uses an
existing `hooks.json` or registers inline hooks in `config.toml`. A mixed scope
is repaired automatically when every inline hook belongs to this adapter
and the JSON file has no duplicate MCRT hooks. Resolve other mixed scopes
before installing. The installer also raises `agents.max_depth` to at least two.

Repeat the install command to adopt a matching registration or refresh the
receipt. Add `--verify` to check the recorded configuration and installed files,
`--repair` to recreate missing managed items, or `--uninstall` to remove verified
managed entries and restore the previous depth if the installer changed it.
Conflicts leave the configuration unchanged.

Project hooks require project trust. Review changed hook definitions with
`/hooks` in Codex. Installer verification checks files on disk, while Codex
decides whether the hooks are trusted and loaded.
[Codex hooks documentation](https://developers.openai.com/codex/hooks/)

Restart Codex after installation. The installer adds an `mcrt-review` entry
skill as well as the custom agents, so the root session has a stable invocation
surface rather than needing to remember the orchestrator name.

Tagged releases include `monolithic-code-review-toolkit-<version>-codex-review-orchestrator.tar.gz`.
After extracting it, run the same command from the extracted `adapters/codex/`
directory. The adapter archive is separate because portable plugin payloads
cannot include custom-agent TOML files or helper scripts.

## Review input

The root session delegates a JSON-equivalent input to `mcrt_review_orchestrator`:

```json
{
  "workspace": "/absolute/path/to/repository",
  "review_type": "story-postflight",
  "pull_request_id": "123",
  "lenses": ["all"],
  "decision": "hold",
  "quota_signal": {"kind": "remaining", "percent": 75},
  "review_scope": {
    "base_revision": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
    "reviewed_revision": "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
    "criteria": ["FR-1"]
  }
}
```

`review_type` is one of `task`, `story-preflight`, `story-postflight`,
`feature`, `pr-preparation`, or `pr-comment-triage`. `decision: "post"`
requires explicit `approved_finding_ids`; `hold` never invokes the posting
agent. Code fixes remain outside this adapter and require a separate explicit
workflow.

## Safety and routing

- The root session owns all user interaction and approval decisions.
- The orchestrator runs the [shared workflow](../../core/review_harness/workflow.md)
  and core lifecycle; Codex only supplies native dispatch and quota.
- On Codex 0.179.0, `followup_task` woke the existing idle worker and
  returned its exact receipt; `send_message` alone did not. Root uses the same
  mechanism to resume the orchestrator with genuine user answers.
- Agent model and reasoning settings are pinned in the actual definitions.
  Local custom agents inherit parent permissions and MCP tools; per-agent
  sandbox_mode is not an enforceable override. Supported restrictions narrow
  capabilities but do not establish independent per-role containment.
- The orchestrator sequences workers and checkpoints but never reviews source
  or writes external comments.
- The orchestrator is Terra/medium. Discovery is Luna/medium and runs only for unresolved setup or bounded diff
  inventory. Lifecycle validation is Terra/medium. One independent Sol/high
  challenge pass evaluates only verified candidates. Posting is Terra/medium.
- Every worker runs sequentially and returns a compact phase result. Runtime
  checkpoints live at `.monolithic-code-review/orchestrator/` in the reviewed
  workspace, never in this adapter checkout.
- An authoritative seven-day quota reading whose used percentage reaches the project owner’s configured threshold,
  or an ambiguous representation pauses the run. A cheaper model is never a
  bypass.
- The poster rechecks approval, evidence, SCM capability, and changed-line
  anchoring immediately before writing. It cannot approve PRs, resolve/reply to
  threads, edit source, commit, or create tracker writes.

Azure DevOps, GitHub, and other providers work only when `review-setup` has
recorded their real SCM and requirement capabilities in the typed
`.monolithic-code-review/sources.json` v2 contract. See
[`docs/review-harness-contracts.md`](../../docs/review-harness-contracts.md).

## Host action gate

The installer registers synchronous Codex `PreToolUse` and `PostToolUse` hook
entries. The pre-hook translates Codex's workspace, agent identity and tool
payload into the product-owned deterministic gate. An MCRT-marked write must
match a configured capability binding, the checkpoint's repository/PR/binding
digest, and an unused approved finding id; a denial exits with code `2`.
Unrelated manual comments remain outside this gate.

## Project quota choice

For a project install, select the percentage of the seven-day quota **used** at
which reviews pause. The native owner prompts interactively if absent, or
accepts an explicit noninteractive choice:

```sh
python3.12 adapters/codex/install_codex_adapter.py --scope project --project /path/to/repository --quota-used-threshold 95
```

The choice is recorded in `.monolithic-code-review/sources.json` as
`quota_used_threshold` (finite number, 0–100). A valid existing choice is
reused, including on repair and verification. Uninstall does not delete the
choice. Missing or invalid configuration blocks the quota guard; use
`--quota-status` for a read-only project check. User-scope installs defer this
project-specific decision to review setup.

## Deterministic utilities

`mcrt_review_guards.py` validates input and worker results, resolves the
lifecycle skill, tracks a single active checkpoint, reconciles approved finding
IDs, and evaluates only explicit quota signals. It never performs semantic code
review or contacts a provider.

An OpenAI Agents SDK service is intentionally not part of v1. If a later
centralized service needs API execution, traces, or dataset-based evaluations,
it may reuse this input/output/checkpoint contract rather than replacing the
portable review skills.
