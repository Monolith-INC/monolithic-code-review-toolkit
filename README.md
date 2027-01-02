# Monolithic Code Review Toolkit

[![CI](https://github.com/Monolith-INC/monolithic-code-review-toolkit/actions/workflows/ci.yml/badge.svg)](https://github.com/Monolith-INC/monolithic-code-review-toolkit/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/Monolith-INC/monolithic-code-review-toolkit?sort=semver)](https://github.com/Monolith-INC/monolithic-code-review-toolkit/releases)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![Agent Plugins](https://img.shields.io/badge/Agent%20Plugins-v1.0.0-8A2BE2)](https://github.com/Monolith-INC/agent-plugins-toolkit)
[![Node](https://img.shields.io/badge/node-%E2%89%A522-brightgreen)](https://nodejs.org)
[![Hosts](https://img.shields.io/badge/hosts-claude%20%7C%20cursor%20%7C%20codex-informational)](#install)

Code review skills for every stage of the work lifecycle — reviewing changes against **what the work
was actually asked to do**, not against generic code quality.

Most review tooling answers "is this code good?". This answers "does this diff agree with its
requirements, its description, and its definition of done?" — and treats off-scope work, unmet
acceptance criteria, and silently dropped scope as findings in their own right.

Since 0.5.0 it also answers the second question a reviewer asks: **"and does it agree with how this
project is built?"** — against a recorded project knowledge store, never against a standard the
review invented.

## Skills

| Lifecycle stage                 | Skill                     | What it does                                                                            |
| ------------------------------- | ------------------------- | ---------------------------------------------------------------------------------------- |
| Configure (once per repo)       | `review-setup`            | Records where requirements and pull requests live, and where project knowledge is stored   |
| Configure (once, then refresh)  | `discover-project-knowledge` | Indexes the repository itself — identity, structure, mechanics, rules, evolution        |
| Task done                       | `review-task`             | Diff vs task requirements; reports, changes nothing                                        |
| Story done — before the PR      | `review-story-preflight`  | Whole branch vs story DoD; ends with a ready/blocked verdict                                |
| Story done — after the PR       | `review-story-postflight` | Adversarial review of the remote diff; posts fact-checked comments                          |
| Feature done                    | `review-feature`          | Agreement with goal, DoD and out-of-scope first; code quality second                        |
| Reviewers commented             | `triage-pr-comments`       | Fact-checks every comment; presents a canvas for your decision                             |
| Answering reviewers             | `respond-pr-comments`     | Posts replies and applies fixes — only on your explicit instruction                         |
| PR preparation                  | `prepare-pr-for-review`   | Read-only reviewer map, evidence inventory, and gated cleanup proposals                    |
| Quality lens (TypeScript)       | `review-typescript`       | Auto in lifecycle reviews for TS repos or `.ts`/`.tsx` diffs; standalone or `--lenses`      |
| Quality lens (maintainability)  | `review-maintainability`  | Structural review via `--lenses maintainability`, `--lenses all`, or standalone invocation   |

Skills are namespaced by plugin, so `review-task` is invoked as
`/monolithic-code-review-toolkit:review-task`.

## Quality lenses and review flags

Lifecycle reviews stay requirements-first. Two optional lenses extend them when triggered:

| Lens | When it runs |
| --- | --- |
| **TypeScript** | Automatically when `review-setup` marks the repo as TypeScript (`quality_lenses.typescript: mandatory`), when the diff includes `.ts`/`.tsx`, or when you pass `--lenses typescript` or `--lenses all`. |
| **Maintainability** | Only when you pass `--lenses maintainability` or `--lenses all`, or invoke `review-maintainability` directly. Never runs silently. |

Pass flags on user-invoked lifecycle skills (`review-task`, story pre/post-flight, `review-feature`):

```text
/monolithic-code-review-toolkit:review-task --lenses maintainability
/monolithic-code-review-toolkit:review-story-preflight --lenses maintainability
/monolithic-code-review-toolkit:review-story-postflight --lenses all
/monolithic-code-review-toolkit:review-feature --lenses all
```

Run `review-setup` once per repository so `quality_lenses` is written to `.monolithic-code-review/sources.json`. The agent parses flags from your message, runs the matching lens procedures on the same changed scope, and merges only `VERIFIED` lens findings into a labeled subsection of the report.

## How findings are reported

Every finding, in every skill, in every medium, follows one contract:

> **Found** — what is there, with `file:line`
> **Consequence** — what it costs or breaks, concretely
> **Suggested** — the specific action to take

Findings are classified `error`, `gap`, `improvement`, or `off-scope`, at severity `critical`,
`high`, `medium`, or `low`. `improvement` is admitted only when tied to the work item's own goal —
never as general code polish.

Three rules keep the output honest:

- **No invented requirements.** When the requirement source is unreachable, the skill says so and
  asks. It never substitutes its own idea of what the work should have done.
- **No manufactured findings.** A clean diff produces a one-line clean report.
- **Nothing is written without permission.** No skill posts a comment or edits code without an
  explicit instruction for that specific action.

Material review claims use an evidence verdict: `VERIFIED` claims may be reported, `NOT VERIFIED`
claims are dropped, and `INCONCLUSIVE` claims remain local uncertainty rather than softened into a
finding. Detailed findings remain ordered by severity; larger changes may first include a concise
map of core behavior, wiring, and mechanical/generated work.

## Install

Each host gets its own compiled payload. Download the archive for your host from the
[latest release](https://github.com/Monolith-INC/monolithic-code-review-toolkit/releases).

### Claude Code

One command installs the **latest release** payload into Claude Code's skills directory, and stages
the companion adapters beside it:

```bash
curl -fsSL https://raw.githubusercontent.com/Monolith-INC/monolithic-code-review-toolkit/main/scripts/install-claude.sh | bash
```

Restart Claude Code, or run `/reload-plugins`. The plugin loads as
`monolithic-code-review-toolkit@skills-dir`.

Staging is not wiring. The installer downloads the adapters and records a manifest at
`~/.claude/mcrt/install.json`; it touches no repository and installs no Python dependencies. The
per-repository half happens in `review-setup`, which is where the adapters' arguments actually come
from — see [First run](#first-run).

| Variable | Default | Purpose |
| --- | --- | --- |
| `MCRT_VERSION` | latest release | Pin a release |
| `MCRT_CLAUDE_SKILLS_DIR` | `~/.claude/skills/monolithic-code-review-toolkit` | Plugin location. Point it at `<repo>/.claude/skills/…` to share the plugin with collaborators through version control |
| `MCRT_CLAUDE_ADAPTER_DIR` | `~/.claude/mcrt` | Adapter staging root |
| `MCRT_ADAPTERS` | `orchestrator,knowledge` | Which adapters to stage, or `none` |

To install the payload by hand instead, extract it yourself — Claude Code discovers any folder in a
skills directory containing `.claude-plugin/plugin.json`, with no marketplace and no install step:

```bash
mkdir -p ~/.claude/skills/monolithic-code-review-toolkit
tar -xzf monolithic-code-review-toolkit-0.6.1-claude.tar.gz \
  --strip-components=1 -C ~/.claude/skills/monolithic-code-review-toolkit payload
```

### Cursor

One command installs the **latest release** payload (all skills, manifest, and capabilities the
plugin ships) into Cursor's local plugin directory:

```bash
curl -fsSL https://raw.githubusercontent.com/Monolith-INC/monolithic-code-review-toolkit/main/scripts/install-cursor.sh | bash
```

Reload Cursor (**Developer → Reload Window**), then confirm **monolithic-code-review-toolkit** is
enabled under **Customize**. On Teams/Enterprise, ensure **Allow Local Plugin Imports** is on if
local plugins are blocked.

Pin a specific release: `MCRT_VERSION=0.6.0 curl -fsSL ... | bash`. Manual install, marketplace
`/add-plugin`, and contributor checkout paths are documented in
[docs/architecture.md](docs/architecture.md).

### Codex

Install the repository as a marketplace, then install the plugin from it:

```bash
codex plugin marketplace add Monolith-INC/monolithic-code-review-toolkit
codex plugin add monolithic-code-review-toolkit@monolithic-code-review-toolkit
```

For a local checkout, replace the GitHub repository in the first command with its local path.
`codex plugin list` reports Git marketplace installs as version `local`; that is expected for a
repository-backed install, even when the checkout matches a tagged release.

Alternatively, install from the compiled release payload:

```bash
tar -xzf monolithic-code-review-toolkit-0.6.1-codex.tar.gz
```

The extracted `payload/` contains `.codex-plugin/plugin.json` and `skills/`. Codex also reads the
portable Agent Plugins v1.0.0 manifest directly, so `plugins/monolithic-code-review-toolkit/` from
this repository loads as-is. Use the release payload when you want an immutable tagged artifact
rather than a Git checkout.

### Codex review orchestrator

The portable skills remain the review source of truth. For sequential
multi-agent orchestration, install the companion adapter after installing the
plugin:

```bash
python3.12 adapters/codex/install_codex_adapter.py --scope project --project /path/to/repository
```

It installs isolated discovery, lifecycle-review, adversarial, and approved-only
posting agents and safely sets `agents.max_depth = 2`. The root session retains
approval ownership, so no PR comment is posted without an explicit approved
finding list. See [the adapter guide](adapters/codex/README.md) for input,
quota-pause, resume, uninstall, and provider-capability contracts.

The installer uses an existing `hooks.json` for the scope. Codex's
`[hooks.state]` tables can remain alongside it in `config.toml`. An update
keeps the existing handler positions. If an uninstall shifts another handler,
the installer asks you to re-review the remaining hooks with `/hooks`.
Codex manages project and hook trust.
Before installing or repairing inline hooks in `config.toml`, the installer
checks that it can later remove them while preserving other handlers. Use
separate `[[hooks.<event>.hooks]]` tables for handlers in a shared matcher group.
If a recorded hook is missing and an unfamiliar handler appears in the same
event, the review adapter asks you to resolve the ambiguity before reinstall,
repair, or uninstall.

Tagged releases also ship `monolithic-code-review-toolkit-<version>-codex-review-orchestrator.tar.gz`.
Extract it beside a trusted checkout and run the same installer from the
extracted `adapters/codex/` directory.

### Claude review orchestrator

The same four-worker pipeline for Claude Code:

```bash
python3.12 adapters/claude/install_claude_adapter.py --scope project --project /path/to/repository
```

Two things differ, both because the host allows it. The orchestrator is a
**skill in the main session** rather than an agent, so a worker that needs a
human decision has its question routed to the user and the answer sent straight
back to it — the run does not have to stop. And the approval gate is a
`PreToolUse` hook rather than a prompt rule, so posting an unapproved finding is
refused rather than discouraged.

Add `--scm-tool <name>` for MCP-based providers; CLI-based providers such as
GitHub through `gh` need no flag. See
[the adapter guide](adapters/claude/README.md) for the input contract, the
user-input round trip, the poster guard, and uninstall.

**You do not have to derive those flags yourself.** If the curl installer staged
this adapter, `review-setup` offers to run it for the repository you are in, and
derives `--scm-tool` and `--scm-read-tool` from the SCM capability mapping it
just recorded — which is where the flags come from in the first place.

Tagged releases also ship `monolithic-code-review-toolkit-<version>-claude-review-orchestrator.tar.gz`.
Extract it beside a trusted checkout and run the same installer from the
extracted `adapters/claude/` directory.

### Knowledge MCP adapter

Optional. Serves the project knowledge store through a bounded tool surface — four read tools and
three write tools, with ranking, backlinks, bounded output, and version-checked writes:

```bash
python3.12 -m pip install -e adapters/knowledge
python3.12 adapters/knowledge/install_knowledge_adapter.py --project /path/to/repository
# Codex project configuration
python3.12 adapters/knowledge/install_knowledge_adapter.py --project /path/to/repository --host codex
```

The store works without it. Its layout is deterministic, so `catalog.tsv` plus `grep` reaches the
same facts on any host — lexical addressing first is the design, not a fallback. This adapter is the
only component with third-party Python dependencies; everything else runs from a checkout with
nothing installed. That is why the curl installer stages it but never installs its dependencies:
`review-setup` asks before running `pip`, because the environment it lands in is your choice.
The selected host can check, repair, or remove the registration with `--verify`,
`--repair`, or `--uninstall`. Keep the archive's directory structure when
extracting it so the installer can load the shared helpers.

Use one knowledge registration per project. The two host installers share the
project's `.monolithic-code-review/.mcrt-knowledge-registration.lock` file for
registration changes. Keep this local lock file in place while an installer
could be running. A renamed server that still invokes the knowledge script
must be resolved before uninstall can complete.

For Codex, use a standalone `[mcp_servers.mcrt-knowledge]` table if supplying a
registration for adoption. Its fields can include an inline `env` table. A
server defined solely with dotted assignments or as an inline table cannot
be adopted because the installer cannot remove it safely.

Tagged releases ship `monolithic-code-review-toolkit-<version>-knowledge-adapter.tar.gz`. See
[the adapter guide](adapters/knowledge/README.md).

### First run

Run `review-setup` once per repository before anything else. It asks where your requirements live,
detects your pull-request host, asks where project knowledge should be stored, and writes
`.monolithic-code-review/sources.json`. It then runs `discover-project-knowledge`, which derives
your repository's structure, mechanics and history signals from the tree and **asks** about the
things only you know — what the project is for, who owns it, and which rules a change must respect.

Finally it offers to wire any adapter a host installer staged, one at a time and only on an explicit
confirmation for each. This is the natural place for it: the review orchestrator needs the provider
tools just detected, and the knowledge MCP server needs the store root just chosen. Nothing is
downloaded here — only installers already on disk are run, and the result is recorded under
`adapters` in `sources.json`.

If a repository already has `sources.json` from an older setup run, rerun `review-setup` after
upgrading so `quality_lenses` reflects the current TypeScript detection rules and the new
`knowledge` and `conventions` keys are recorded.

## Project knowledge

Requirements say what a piece of work should do. They say nothing about what the repository already
requires of any change — its layering rules, its mandated patterns, its real test command, which
paths are generated. `discover-project-knowledge` records that once, in a form built for retrieval:

| Tier | Holds | Established by |
| ---- | ----- | -------------- |
| 1 — Identity | Purpose, consumers, ownership, escalation | **Asked** — never inferred |
| 2 — Structure | Topology, directory conventions, domain model, architecture | Derived from the tree |
| 3 — Mechanics | Stack, dependencies, build, testing, data, contracts, runtime ops | Derived from manifests and CI |
| 4 — Rules | Coding standards, workflow gates, security, non-functional budgets | **Asked**, or quoted from an authored doc |
| 5 — Evolution | Churn and complexity hotspots, debt, health, risks | Derived from `git log` |

Every unit records how its facts were established, and that decides how far a review may lean on it:

- **`derived`** — read out of the tree, naming the files it came from. Citable.
- **`stated`** — a human authored it, or it is quoted from an authored document. Citable.
- **`assumed`** — inferred with no decisive evidence. `INCONCLUSIVE` by construction, never citable.

Reviews treat the store as evidence, not as a finding generator: a unit raises a finding only when
its provenance permits **and** the changed lines contradict it, and the finding cites the unit id so
a reader can check it. When the store and the code disagree and the code is right, that is store
drift — reported so the store gets fixed, never held against the diff.

Refresh is incremental. Units name the paths they were derived from, so re-running discovery
rewrites only what actually moved, and never overwrites a human-authored unit without asking.

## Requirement sources

The toolkit names no tracker vendor. `review-setup` maps whatever your repository already uses onto
three capabilities:

| Capability                  | Returns                                                     |
| --------------------------- | ------------------------------------------------------------ |
| `fetch_work_item(id)`       | title, description, requirements, acceptance criteria / DoD   |
| `fetch_parent(id)`          | parent item — task → story, story → feature                   |
| `list_linked_artifacts(id)` | specs, design documents, attachments, linked URLs             |

Worked recipes ship for Linear, Jira, Azure DevOps, YouTrack, GitHub issues, and plain files in a
repository — as examples, not dependencies. An unlisted tracker works as long as those three
capabilities resolve to something. Capabilities a source cannot answer are recorded as `unsupported`
so dependent skills degrade honestly rather than guessing.

**Pull requests** are provider-configured per repository. `review-setup` maps the detected host onto
SCM capabilities in `sources.json`; later skills use those mappings instead of assuming GitHub.
GitHub and Azure DevOps are documented recipes, and other providers can be used when their tooling
satisfies the same capability contract.

## Architecture

The plugin is a portable **Agent Plugins v1.0.0** root that conforms to
[Monolith-INC/agent-plugins-toolkit](https://github.com/Monolith-INC/agent-plugins-toolkit). That
template is the governing architectural decision and is not deviated from.

```text
plugins/monolithic-code-review-toolkit/   portable source — the only hand-authored plugin content
        ↓  toolkit adapter compile
payloads/{claude,cursor,codex}/           generated, verified in CI, never hand-edited
```

No vendor manifest is hand-written. Every `.claude-plugin/`, `.cursor-plugin/`, and `.codex-plugin/`
file in this repository is build output.

Two consequences worth knowing before contributing, both documented in
[ADR-0001](AI_Codex/Architecture/ADR/ADR-0001-skill-runtime-under-payload-allowlist.md):

- **Skills are self-contained.** Adapters ship `SKILL.md` and nothing else, so there are no bundled
  `references/`, `scripts/`, or `assets/`.
- **There are no slash commands.** No adapter emits a `commands/` directory. Skills are the
  invocation surface on all three hosts.

See [docs/architecture.md](docs/architecture.md) for the full picture and
[docs/specs/product-requirements.md](docs/specs/product-requirements.md) for the specification.

## Development

Requires git, Node.js ≥ 22, and Python 3.12+. The first toolkit-backed command clones and builds the
pinned toolkit into `.toolkit/` and takes about a minute; later runs reuse it.

```bash
pnpm validate         # portable spec conformance
pnpm inspect          # deterministic component listing
pnpm payloads:build   # regenerate vendor payloads
pnpm payloads:verify  # fail if payloads drift from source
pnpm lint:plugin      # version lockstep, frontmatter, unshippable-content guard
pnpm test             # unit tests
```

See [docs/quality-gates.md](docs/quality-gates.md) for what each gate proves, and
[CONTRIBUTING.md](CONTRIBUTING.md) before making changes.

## License

MIT — see [LICENSE](LICENSE).

### Complete project-local installation

A verified runtime staged inside a project can install its native adapters, review
provider mappings, and knowledge MCP registrations in one command:

```sh
python3.12 -B <staged-runtime>/scripts/install.py --hosts codex,claude --tracker local \
  --knowledge-root AI_Codex/Project_Knowledge --quota-used-threshold 90 \
  --mention-author no --share-config no
```

Run from the project root. The installer records mappings in
`.monolithic-code-review/sources.json`, configures the selected hosts' local
settings and adapter receipts, and uses the selected Python or a project-local
`.monolithic-code-review/python` environment for the MCP service. Its pinned dependencies use binary wheels and project-local caches. Both hosts can
read the same knowledge store. Re-run the same command to complete missing
setup. It does not start an AI agent, acquire semantic knowledge or change
user-level settings.
