# Copilot Migrate

A GitHub Copilot plugin and local migration assistant for people moving from
Claude Code to Copilot CLI or a Copilot session in VS Code. It inventories
existing customizations, proposes conservative changes, and helps you verify
and undo them. **It does not promise equivalent behavior or security policy.**

The plugin contains the `claude-migrate` skill, a read-only audit agent, and a
Python command-line tool. The audit agent is instructed not to write; it is
not a security sandbox.

## What it can migrate

| Customization | Treatment |
| --- | --- |
| Existing project `AGENTS.md` | Reports reuse as Copilot CLI instructions; does not copy. |
| Project `CLAUDE.md` and `.claude/skills/` | Reuse where supported; no duplicate is created. |
| Project `.github/skills/` and `.agents/skills/` | Reports existing skills as reusable for Copilot CLI; does not copy. Verify the selected IDE harness. |
| Personal `~/.claude/CLAUDE.md` | Propose a new `~/.copilot/copilot-instructions.md`, unless one exists or the source uses imports. |
| Personal `~/.claude/skills/` | Propose links under `~/.copilot/skills/`; both clients then use the same source files. |
| Simple commands and agents | Optionally propose Copilot skills and agents. Complex syntax and agent restrictions require manual migration. Converted skills can be loaded automatically. |
| Personal MCP servers | Opt-in only. Propose a conservative merge, skipping unsupported settings, possible credentials, and existing names. |
| Hooks, permissions, rules, plugins, memory, and settings | Inventory selected items and explain the manual review; do not assume they carry over. |

See [compatibility and limits](docs/compatibility.md) for precise scope and
[rollout guidance](docs/rollout.md) for teams.
Repository updates use [guarded maintenance publishing and weekly change issues](docs/maintenance.md).

## Prerequisites

- macOS or Linux, including WSL; **native Windows is not supported**. Run the
  scanner in the same environment as the files you intend to migrate.
- Python 3.9 or later and Git. The scanner uses only the Python standard
  library. Symbolic links must be supported for personal-skill migration.
- A current [GitHub Copilot CLI](https://docs.github.com/en/copilot/how-tos/copilot-cli/install-copilot-cli)
  and access to GitHub Copilot for plugin use and discovery verification.
- For the VS Code route, a version with agent-plugin support and a Copilot
  harness session. Organization policy can restrict plugins and models.

Review the repository before installing. The plugin does not bundle an MCP
server or hook. Installing a plugin, using an agent, and running Copilot can
still be subject to your environment's normal permissions and policies.

## Step-by-step tutorial

### 1. Install the plugin

For **Copilot CLI**, register this marketplace and install the plugin:

```sh
copilot plugin marketplace add ChetMacArthur/copilot-migrate
copilot plugin install copilot-migrate@copilot-migrate-marketplace
copilot plugin list
```

For **VS Code**, select a Copilot session and run **Chat: Open
Customizations**. Under **Plugins**, select `+` next to **User** or
**Workspace**, then enter:

```text
https://github.com/ChetMacArthur/copilot-migrate
```

Review the trust prompt and confirm the plugin is enabled for the intended
session. VS Code can also discover plugins installed through Copilot CLI.
Start a fresh session after installing. See the [VS Code plugin guide](https://code.visualstudio.com/docs/agent-customization/agent-plugins)
if the controls differ in your version.

### 2. Open the project and run a read-only audit

In the terminal, change to the project you used with Claude Code, then start
Copilot:

```sh
cd /path/to/your/project
copilot
```

In Copilot CLI or a VS Code Copilot chat opened on that project, ask:

```text
Use the claude-migrate skill to audit this project's Claude Code setup.
Include my personal Claude settings. Do not make changes.
```

For an audit-focused CLI session instead, run
`copilot --agent copilot-migrate:migration-auditor` from the project directory.
The agent only provides an assessment; use the skill for an approved migration.

The skill defaults to a project-only audit unless you request personal
settings. The scanner examines selected project-root locations and, when
included, your personal Claude configuration. It does not execute hooks or MCP
servers. The report omits
file contents and configuration values but includes paths, names, and counts;
review it before sharing.

### 3. Review the findings and request a plan

Look for **reuse**, **migrate**, **review**, and **manual** findings. Pay
particular attention to permission rules, hooks, MCP connections, and anything
with secrets. Project `CLAUDE.md`, project skills, and compatible project
`.mcp.json` files may already be discoverable: copying them again can create
conflicts or duplicate behavior.

Ask for a plan without applying it:

```text
Plan the recommended instructions and skills migration. Show the proposed
destinations and warnings, and wait for my approval.
```

The default plan covers personal instructions and personal skills. Ask
explicitly to include `commands`, `agents`, or `mcp` if you want to review
those candidates. Plans show destinations, not contents. Inspect each source
and its proposed conversion locally, without pasting secrets into chat.

### 4. Approve and apply

If the plan is acceptable, tell Copilot to apply **that exact plan**. The tool
recalculates the plan and refuses a stale or incorrect plan ID. Existing
destinations are not overwritten, except that an explicitly selected MCP
merge can update the existing user MCP file after making a backup.

Save the **backup ID** reported by the tool. A plan ID is a change-detection
guard, not proof that a human reviewed the source contents.

### 5. Verify behavior

Ask Copilot to run verification with the backup ID. The tool compares the
applied instructions, skills, and user MCP entries against Copilot CLI's
discovery listings without printing server configurations. Custom agents
require an interactive check: start a fresh CLI session, open `/agent`, and
exercise the migrated agent. In VS Code, confirm the relevant customization in
**Chat: Open Customizations** for the selected Copilot session.

Then run a representative, low-risk task and compare the result with your
expectations. Separately test approved hook behavior, MCP authentication,
tool permissions, and IDE or cloud behavior. Discovery is **not** proof of
equivalence, connectivity, or policy enforcement.

Converted command skills ask for explicit invocation in their instructions,
but a client can still load them automatically; that guidance is not an
enforced access control. See [compatibility](docs/compatibility.md) for a
current CLI limitation affecting manual-only skills.

### 6. Undo if needed

Ask Copilot to undo using the backup ID, or use the manual commands below.
Undo refuses to overwrite or delete outputs that changed after migration.
Your original Claude files are not removed. Backups are retained, and newly
created empty directories may remain.

## Run the scanner directly

This route does not require the plugin to be installed. Clone this public
repository to a convenient location and run the tool from your project:

```sh
git clone https://github.com/ChetMacArthur/copilot-migrate.git "$HOME/copilot-migrate"
MIGRATE="$HOME/copilot-migrate/skills/claude-migrate/scripts/migrate.py"
cd /path/to/your/project

python3 "$MIGRATE" audit --scope all
python3 "$MIGRATE" plan --scope all --include instructions,skills
```

Review the plan, then replace the placeholder with its actual ID:

```sh
PLAN_ID="paste-the-plan-id"
python3 "$MIGRATE" apply --scope all --include instructions,skills --plan-id "$PLAN_ID"
```

Replace the next placeholder with the backup ID printed by `apply`:

```sh
BACKUP_ID="paste-the-backup-id"
python3 "$MIGRATE" verify --scope all --backup "$BACKUP_ID"

# Only if you want to revert unchanged migration outputs:
python3 "$MIGRATE" undo --scope all --backup "$BACKUP_ID"
```

Use the same project, scope, categories, and home/configuration environment
for `plan` and `apply`. The project and Copilot configuration directory must
also match for `verify` and `undo`. A changed plan requires a new review.
Use `--scope project` to avoid reading personal Claude configuration, or
`--scope personal` for personal settings only.

Additional categories are opt-in:

```sh
# Preview simple command and agent conversions, along with the defaults.
python3 "$MIGRATE" plan --scope all --include instructions,skills,commands,agents

# Preview a personal MCP merge separately; inspect local source values first.
python3 "$MIGRATE" plan --scope personal --include mcp
```

To apply either plan, repeat its exact `--scope` and `--include` options with
`apply --plan-id "$PLAN_ID"`. See the [command cheat sheet](docs/cheatsheet.md)
for common Claude Code and Copilot workflows.

## Privacy and safety

- `audit` and `plan` are read-only. The Python scanner does not intentionally
  transmit configuration data; `verify` runs local Copilot CLI listing commands.
  Copilot chats and CLI operations remain subject to GitHub and organization
  policies.
- Reports do not print instruction contents, MCP values, or hook commands.
  Paths, names, counts, and warnings may still be sensitive. Inspect source
  files locally and do not share unreviewed output.
- `apply` can create files and links or merge user MCP configuration. Its
  backup under `$COPILOT_HOME/claude-migrate/backups/` (default
  `~/.copilot/claude-migrate/backups/`) may contain the **entire original MCP
  file, including secrets**. Backup directories are created with mode `0700`
  and files with mode `0600`; keep them private and out of version control.
  Use a filesystem that enforces POSIX permissions; avoid concurrent edits
  during apply and undo.
- The scanner refuses a Copilot configuration directory inside the project,
  unsafe destination symlinks, overlapping targets, and stale plans. Symlinked
  command, agent, instruction, skill, and MCP sources are skipped for manual
  review. It does not remove Claude files or translate deny rules, managed
  policy, or hooks.
- MCP filtering is conservative, not a secret detector. Credentials may
  appear in commands, arguments, or URL paths even when they pass the filter.
  Review every proposed server locally and confirm its tool access and
  organization policy before enabling or connecting it.

## Troubleshooting

| Symptom | Action |
| --- | --- |
| Plugin or skill missing | Check `copilot plugin list`, the selected VS Code harness, organization policy, and a fresh session. |
| Nothing proposed | Project customizations may already be reusable, the selected categories may be empty, or existing destinations may have been skipped. Read the warnings. |
| Plan ID rejected | A source, destination, selection, or warning changed. Run `plan` again and review the new result. |
| Verification incomplete | Pass `--backup` from `apply`; custom agents and live behavior require manual checks. `verify` exits with status 2 when incomplete or failed. |
| Undo refuses | A migrated destination changed. Preserve the backup and reconcile that file manually rather than overwriting newer work. |
| Config is inside the project | Move or select a Copilot configuration directory outside the project before planning; backups can contain private information. |
| Windows paths or links fail | Run in WSL with the project and relevant configuration accessible there; native Windows is not supported. |

`audit` exits with status 2 for scan errors; `plan` can succeed with warnings
for intentionally skipped items. `--format json` is available for local
automation. Do not upload reports or backups without reviewing their contents.

## Development

```sh
python3 -m unittest discover -s tests
```

See the [GitHub Copilot CLI plugin documentation](https://docs.github.com/en/copilot/how-tos/copilot-cli/customize-copilot/plugins-finding-installing),
[CLI configuration reference](https://docs.github.com/en/copilot/reference/copilot-cli-reference/cli-config-dir-reference),
and [Claude Code directory reference](https://code.claude.com/docs/en/claude-directory)
for current product behavior. This project is not affiliated with Anthropic or
GitHub.
