# Claude Code to Copilot cheat sheet

These are workflow equivalents, not guarantees of identical commands, model
behavior, access, or permissions. Availability can vary by version and policy.

| Task | Copilot starting point |
| --- | --- |
| Start a terminal coding session | Run `copilot` in the project directory. |
| Use an IDE | Open a Copilot session in VS Code and select the intended workspace and harness. |
| Ask for a change | Describe the goal and constraints; review the proposed edits and tool approvals. |
| Inspect instructions | In the CLI, use `/instructions` or run `copilot instruction list` outside a session. |
| Discover skills | Run `copilot skill list`; invoke a supported skill by name in a session. |
| Choose a custom agent | Open `/agent` in the CLI or use the agent controls in the selected IDE session. |
| Connect external tools | Review the server and configure it with the target client's MCP controls; test authentication separately. |
| Change the model | Open `/model` in the CLI; available choices depend on your entitlement and policy. |
| Inspect changes | Review the diff and run the project's own checks before accepting changes. |

Common migration commands, from the project directory:

```sh
python3 "$MIGRATE" audit --scope project
python3 "$MIGRATE" plan --scope all --include instructions,skills
python3 "$MIGRATE" apply --scope all --include instructions,skills --plan-id "$PLAN_ID"
python3 "$MIGRATE" verify --scope all --backup "$BACKUP_ID"
python3 "$MIGRATE" undo --scope all --backup "$BACKUP_ID"
```

Set `MIGRATE` as shown in the [README tutorial](../README.md#run-the-scanner-directly),
and replace the IDs with values printed by the tool. Avoid displaying raw MCP
JSON in shared terminals or chat: it can contain credentials.
