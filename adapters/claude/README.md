# Claude review-orchestrator adapter

This companion adapter adds isolated Claude Code subagents around the portable
Monolithic Code Review Toolkit skills. Like the Codex adapter, it lives outside
`plugins/monolithic-code-review-toolkit/`: the portable payload contract ships
only `SKILL.md` files and cannot carry custom agents, hooks, or deterministic
helpers. It requires Python 3.12+ for its installer, guard, and hook.

## Shared orchestration and native host binding

The main-session `mcrt-review` entry delegates to the isolated
`mcrt-review-orchestrator` agent. The same [review workflow](../../core/review_harness/workflow.md)
and Python lifecycle guard serve both hosts. A genuine user question is recorded
by the core guard, routed to root, and answered through the same orchestrator
and worker; root never reimplements the review. Claude's SendMessage may resume
a completed worker asynchronously: a successful send is not completion. The
root can relay the exact correlated worker notification to the existing
orchestrator when necessary. Do not silently replace agents, repeat reviews,
or advance without the actual receipt.

Claude Code 2.1.345 was observed to support named nested dispatch, same-worker
resumption and root relay to the same orchestrator. Host capabilities and tool
effects must still be verified in the installed project. No separate
`max_depth` configuration is needed for the proven path.

The Codex seven-day quota gate is omitted on Claude because Claude exposes
no equivalent authoritative signal. The posting gate remains enforced through
the existing hooks; agents never self-authorize remote writes.

## Install

`scripts/install-claude.sh` stages this adapter under `~/.claude/mcrt/adapters/claude`,
with the shared `core/` runtime beside it at `~/.claude/mcrt/core`, and records
it in `~/.claude/mcrt/install.json`. When it does, `review-setup` offers to run
the installer below for the repository you are in, with the provider flags
derived from the SCM mapping it just recorded — which is the error-prone part of
this install and the reason the offer lives there.

Everything below still applies, and is the path to use from a checkout, from an
extracted release archive, or when installing at user scope.

Install the plugin using the normal marketplace or release-payload method first.
Then install this adapter into the Claude scope you want:

```bash
python3.12 adapters/claude/install_claude_adapter.py --scope project --project /path/to/repository
python3.12 adapters/claude/install_claude_adapter.py --scope user
```

Use `--dry-run` to inspect the target without writing. The installer manages one
command handler each for `PreToolUse`, `PostToolUse`, and `PostToolUseFailure`.
It preserves neighboring handlers, including ones in the same matcher group.

Repeat the install command to adopt exact entries or refresh its receipt. Add
`--verify` to check the recorded files and handlers, `--repair` to recreate
missing managed items, or `--uninstall` to remove verified managed entries.
The installer reports modified managed files or handlers and leaves them intact.

Restart Claude Code or run `/reload-skills` after installing. Inspect registered
hooks with `/hooks` and handle workspace trust in Claude Code.
[Claude Code hooks reference](https://code.claude.com/docs/en/hooks)

### Provider tools for the poster

`--scm-tool` and `--scm-read-tool` are retained only for existing installs.
New project overlays must take their capability bindings from validated
`sources.json` v2; the schema and migration rules live in
[`docs/review-harness-contracts.md`](../../docs/review-harness-contracts.md).

The poster needs whatever tool actually writes a pull-request comment for your
provider. For CLI-based providers (GitHub through `gh`) that is `Bash`, which it
already has, and no flag is needed. For MCP-based providers, name the tools:

```bash
python3.12 adapters/claude/install_claude_adapter.py --scope project \
  --project /path/to/repository \
  --scm-tool mcp__azure-devops__repo_pull_request_thread_write \
  --scm-tool mcp__azure-devops__repo_pull_request_thread
```

`--scm-tool` is repeatable and appends to the poster's `tools:` line. Without
it the poster ships with no MCP tools at all, which is the correct default: a
worker that cannot reach a provider fails visibly instead of silently reaching
the wrong one.

`--scm-read-tool` does the same for the **read-only** workers — `discovery`,
`validator` and `adversarial` — and is kept separate on purpose — a write tool must never reach a
worker whose job is to look. Without it those two can verify only capabilities
reachable through the shell, and will report MCP-based ones as unverified:

```bash
  --scm-read-tool mcp__azure-devops__repo_pull_request \
  --scm-read-tool mcp__azure-devops__wit_work_item
```

This matters more than it looks. `discovery` is asked which SCM capabilities
resolve; given no provider tools it cannot exercise an MCP mapping at all, and
the honest answer is "unverified", not a guess based on something adjacent that
happened to work. `adversarial` needs them for the same reason in reverse: it
fact-checks findings whose premises are tracker criteria and pull-request scope
statements, and a fact-checker that cannot open the source it is checking is
reduced to inference.

## Review input

The main session builds a JSON-equivalent input and validates it through the
guard:

```json
{
  "workspace": "/absolute/path/to/repository",
  "review_type": "story-postflight",
  "pull_request_id": "123",
  "lenses": ["all"],
  "decision": "hold",
  "review_scope": {
    "base_revision": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
    "reviewed_revision": "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
    "criteria": ["FR-1"]
  }
}
```

`review_type` is one of `task`, `story-preflight`, `story-postflight`,
`feature`, `pr-preparation`, or `pr-comment-triage`. `decision: "post"` requires
explicit `approved_finding_ids`; `hold` never invokes the posting agent. Code
fixes remain outside this adapter and require a separate explicit workflow.

## Agents and routing

| Agent | Model | Runs when |
| --- | --- | --- |
| `mcrt-review-orchestrator` | sonnet | Owns the shared isolated workflow, not review judgement |
| `mcrt-review-discovery` | haiku | Only when setup, an SCM capability, or the diff boundary is unresolved |
| `mcrt-review-validator` | sonnet | Executes the selected lifecycle skill; returns only `VERIFIED` candidates |
| `mcrt-review-adversarial` | opus | Once, over the frozen candidate packet |
| `mcrt-review-poster` | sonnet | Only after the user approves, and only for approved ids |

Model tiers mirror the Codex routing: Luna→haiku for bounded mechanical
discovery, Terra→sonnet for review and posting, Sol→opus for the single
independent challenge.

Workers run sequentially. Leaf definitions deny Agent and Edit; the poster
also denies Write. These are tool restrictions, not a separate filesystem
sandbox: Bash can still modify files and inherited capabilities may have
effects. The root's permissions and existing posting guard remain authoritative.
On both hosts, contextual isolation must not be advertised as per-role security
containment.

## Provider-call discipline

Every worker that can reach a provider carries the same rules, because an OAuth-backed MCP server
is shared, stateful infrastructure and a review worker is the wrong place to discover that:

- Targeted reads only — never enumerate an organization or project as a health check.
- One attempt. A hang, an error, or a closed transport is the answer: record the capability as
  unverified and name the tool. Retrying an OAuth-backed server strands another process waiting on
  a callback nobody will complete, turning one failure into a wedged workstation.
- Never re-authenticate. No `az login`, no `gh auth login`, no PAT fallback. A worker cannot
  complete a browser round trip, and auth policy is not a worker's decision.
- A missing tool is a finding. If a recorded capability names a tool the worker was not granted,
  it says so rather than reaching for another route and reporting success.

On Claude Code a subagent granted `mcp__*` tools inherits the parent session's authenticated
connection: no separate OAuth, no extra server process. The process-local OAuth cache binds per
server process, and a subagent does not get one. A **cold start** is the untested case — a
background worker as the first caller has no human watching its browser redirect, so warm the
connection from the main session before dispatching one.

## The poster guard

`mcrt_poster_guard_hook.py` is a `PreToolUse` hook that converts the
poster's approval rule from an instruction into an enforced boundary. The Codex
adapter can only ask a worker not to post an unapproved finding.

The poster marks every comment `[mcrt:<finding-id>]`. The hook then:

- refuses any marked write whose ids are not all in a completed checkpoint's
  `approved_finding_ids`;
- refuses any unmarked write while a checkpoint is `running`, `pending_input`
  or `pending_approval`;
- stays inert when there is no checkpoint directory or no run in flight, so
  ordinary manual pull-request comments are unaffected.

It covers both posting routes — MCP tools whose name looks like a pull-request
comment write, and shell commands that post through a provider CLI. A guard
that only knew MCP tool names would be blind on every `gh`-based provider.

The default matcher is `Bash|.*pull_request.*|.*pr_comment.*|.*issue_comment.*`
and can be overridden with `--matcher`. The hook self-filters, so a broader
matcher is safe but costs a process spawn per matched call.

## Deterministic utilities

`mcrt_review_guards.py` validates input and worker results, resolves the
lifecycle skill, tracks a single active checkpoint, manages the user-input round
trip, and reconciles approved finding IDs. It never performs semantic code
review or contacts a provider. Every command exits `2` with
`{"status": "blocked", "reason": "..."}` on stderr when a contract is violated.

```bash
python3.12 -m unittest discover -s adapters/claude/tests -t .
```

Azure DevOps, GitHub, and other providers work only when `review-setup` has
recorded their real SCM and requirement capabilities in
`.monolithic-code-review/sources.json`.
