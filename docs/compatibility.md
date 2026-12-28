# Compatibility and migration boundaries

Copilot clients and Claude Code evolve independently. These are conservative
starting points, not guarantees that a customization behaves the same way.
The CLI workflow has been exercised with isolated fixtures on Copilot CLI
1.0.111. VS Code installation and in-session behavior have not been tested
end to end.
The scanner inventories selected locations relative to the project root and
the current user's Claude configuration; it is not a complete filesystem,
organization-policy, or nested-monorepo inventory. Run it separately for
relevant project roots and inspect additional locations yourself.

| Source | Scanner treatment | What to verify |
| --- | --- | --- |
| Root `AGENTS.md`, `CLAUDE.md`, and `.claude/CLAUDE.md` | Reports reuse; does not copy. Copilot CLI documents all three locations. | IDE, cloud, nested-directory, and instruction precedence behavior. |
| Root `CLAUDE.local.md` | Reports manual review; never copies. | Keep project-local personal information out of commits. |
| Personal `CLAUDE.md` | Copies only if the destination does not exist and no `@` import is detected. | Conflicts, client scope, and imported files. |
| Project `.claude/skills/<name>/SKILL.md` | Reports Copilot CLI reuse; does not copy. | VS Code discovery depends on the selected harness; check frontmatter, referenced resources, tools, and runtime behavior. |
| Project `.github/skills/<name>/SKILL.md` | Reports reuse; does not copy. Copilot CLI and the VS Code Copilot harness support this location. | Frontmatter, referenced resources, tools, and runtime behavior. |
| Project `.agents/skills/<name>/SKILL.md` | Reports Copilot CLI reuse; does not copy. | Do not assume the VS Code Copilot harness discovers this location; confirm the selected harness and skill requirements. |
| Personal `.claude/skills/<name>` | Proposes a symlink to the original directory. | Name conflicts, filesystem support, access rights, and changes made later to the shared source. |
| Project or personal commands | Converts only top-level plain Markdown without frontmatter, imports, argument variables, or shell preprocessing. | Converted skill names begin with `migrated-`. They ask for explicit invocation but can be loaded automatically. Compare behavior manually. |
| Project or personal agents | Converts only top-level agents with simple `name` and `description` frontmatter. | Test agent selection and behavior. Agents with model, tool, permission, or other fields are skipped. |
| Project `.mcp.json` / `.github/mcp.json` | Reports CLI reuse; VS Code's Copilot harness also supports workspace-root `.mcp.json`. | Trust, transport, credentials, organization policy, and client-specific fields. |
| Personal MCP servers | Optional merge from `~/.claude.json` or `$CLAUDE_CONFIG_DIR/.claude.json`. | Skips unsupported/ambiguous fields, non-loopback HTTP, literal environment or header values, likely credential-bearing arguments, and collisions. Filtering is not exhaustive. |
| Project-scoped MCP stored in personal Claude configuration | Reports manual review; never promotes it to global Copilot configuration. | Preserve the intended project boundary. |
| Hooks and permission rules | Reports selected settings. Never copies or enables them. | Event payloads, duplication, approvals, managed policy, and actual enforcement. |
| Rules, output styles, workflows, agent memory, installed plugins | Reports selected locations for manual review; does not translate or execute them. | Client support, scope, safety, and whether the content may be shared. |
| Claude history and auto-memory | No import. | Manually transfer only approved, relevant context. |

Although Copilot CLI searches standard repository-relative locations, the
audit checks only root `AGENTS.md` and `CLAUDE.md` plus `.claude/CLAUDE.md`;
it does not enumerate nested instruction files.

Claude Code 2.1.353 made skills from MCP servers generally available
([release, December 18, 2026](https://github.com/anthropics/claude-code/releases/tag/v2.1.353)).
This scanner does not connect to MCP servers or enumerate their provided
skills, so those skills are outside its inventory.

Personal MCP conversion preserves existing entries and defaults newly copied
entries without a tool list to `tools: ["*"]`. That can expose all available
server tools to Copilot, subject to client controls and approval policies.
Explicitly review the server and its actions. The tool does not connect to it.

Converted command skills omit `disable-model-invocation` because a
[Copilot CLI issue](https://github.com/github/copilot-cli/issues/4438) can
make such skills unreachable even when explicitly requested. The generated
instructions ask for explicit user invocation, but that is not an enforced
permission. Use host-level permissions and approvals for actions.

The scanner supports macOS, Linux, and WSL with Python 3.9+. Native Windows
is deliberately rejected because link and backup permission behavior has not
been implemented for that environment. A WSL filesystem must enforce POSIX
permissions, especially for private backups. Project files created by the converter
use mode `0644`; personal outputs and backup files use mode `0600`.

The `verify` command checks whether applied instruction paths are listed and
not disabled by default, and whether applied skill paths and added personal MCP
names are listed and enabled by the installed Copilot CLI. It never prints the
MCP listing. Listing does not prove live-session enablement or behavior, policy
enforcement, hook execution, or server connectivity; custom agents require a
live session. `passed` means only that targeted discovery checks passed.

Primary references:

- [Copilot CLI custom instructions](https://docs.github.com/en/copilot/how-tos/copilot-cli/customize-copilot/add-custom-instructions)
- [Copilot CLI configuration](https://docs.github.com/en/copilot/reference/copilot-cli-reference/cli-config-dir-reference)
- [Copilot CLI agent skills](https://docs.github.com/en/copilot/how-tos/copilot-cli/customize-copilot/create-skills)
- [VS Code agent plugins](https://code.visualstudio.com/docs/agent-customization/agent-plugins)
- [Claude Code configuration locations](https://code.claude.com/docs/en/claude-directory)
- [Claude Code MCP scopes](https://code.claude.com/docs/en/mcp)
