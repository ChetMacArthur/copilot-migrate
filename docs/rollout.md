# Team rollout

## 1. Establish a safe baseline

Identify the target clients, GitHub Copilot entitlements, supported models,
organization policies, and repository owners. Review Claude Code's permission
rules, hooks, network access, and MCP servers with security owners before
proposing replacements. A prompt or a successful discovery check is not an
enforced access control.

Decide what may be shared. Personal files, local project settings, session
history, MCP credentials, and backups should stay on their owners' machines.
Use `--scope project` for shared repository work; do not collect personal
audits centrally by default.

## 2. Pilot with volunteers

Choose a small set of representative repositories and participants. Run the
read-only audit, classify each finding as reuse, migrate, manual, or out of
scope, and assign an owner for manual security checks. Review project-level
changes in ordinary pull requests; do not add another hook until you have
checked whether the original already runs.

Each participant can separately review and approve their personal plan.
Keep the backup ID locally. Avoid copying project-scoped MCP servers into
global user configuration.

## 3. Compare representative work

Define a few real tasks and expected outcomes before testing: for example,
locate a component, implement a small change, run the correct test, and review
the diff. Confirm instructions and skills are discovered, exercise custom
agents, and test MCP authorization and hooks independently.

Record only approved, non-sensitive measures, such as task completion,
manual intervention, time to first useful result, and issues requiring
rollback. Discovery counts are not adoption or security-equivalence metrics.
Compare like-for-like tasks rather than assuming equal model availability,
latency, or cost.

## 4. Expand deliberately

Publish an approved team guide and reusable project customizations. Address
pilot blockers, assign owners for updating the plugin and the security
baseline, and expand by repository or team. Keep an escape hatch: users can
continue using Claude files, disable the plugin, or undo unchanged outputs.
Repeat verification after client, plugin, policy, or server changes.
