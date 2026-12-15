# Weekly maintenance and published-change reports

The cloud automation researches upstream changes on Mondays at 09:00 UTC and
edits only its GitHub-assigned `copilot/` branch. It opens a PR instead of trying
to merge or creating a different branch. No real user configuration is migrated.

## Publishing

`Publish maintenance` runs every 30 minutes or from **Actions > Publish
maintenance > Run workflow** on the default branch. It processes one eligible PR
per run. GitHub may delay scheduled runs.

The Actions controller requires a same-repository default-branch PR with:

- An author and commit authors belonging to the repository owner, Copilot, or
  GitHub Actions; other or unverifiable authors require manual handling.
- A `copilot/` head branch, the title prefix `Weekly maintenance:`, and body
  marker `<!-- copilot-migrate-weekly-maintenance -->`.
- The explicit opt-in `<!-- copilot-migrate-auto-merge:eligible -->`. The cloud
  automation must omit this marker for breaking, uncertain, or safety-sensitive
  changes, leaving those PRs for review.
- Nonempty `## What changed`, `## Why`, and `## Evidence` body sections.
- At most 10 changed files and 400 added/deleted lines, limited to the migration
  engine, CLI, skill, auditor, migration tests, README, and existing user guides.

These are scope controls, not proof of AI correctness. A repository writer can
deliberately opt a matching PR into this policy. Workflow files, the controller,
its tests, this policy document, permissions, and plugin manifests are excluded.
Changes outside the allowlist remain open for human review.

The controller updates a stale branch using an expected-head guard, then waits
until the next run to validate that new head. A separate read-only job executes
the standard-library tests, parses manifests, and checks whitespace on the exact
candidate commit. It receives no repository secrets, write token, persisted
checkout credentials, or shared cache. The privileged jobs use only controller
code from the default branch; they never execute candidate PR code or consume
candidate artifacts.

After validation, Actions posts a `test` status on the tested SHA. This supplies
the required status even when a cloud-agent PR's usual CI is waiting for manual
workflow approval. Any existing checks must also finish successfully; failing,
pending, cancelled, skipped, or unknown checks block automatic merging. No cloud
workflow approval policy is disabled.

Before squash-merging, the controller rechecks the head, current base,
eligibility, mergeability, reviews, and unresolved threads. It marks a validated
draft ready using the Actions identity, then merges with an expected-head guard.
Changes requested by reviewers block merging even if reviews are not required.
It never approves its own PR or uses an administrator bypass.

Configure `main` to require a PR, the GitHub Actions `test` check with the branch
up to date, and resolved conversations. Reject force pushes and deletions.
Automatic merge of these small maintenance PRs intentionally does not require
a human approval. Keep the workflow token's default permissions read-only;
individual jobs request only what they need. The repository's **Allow auto-merge**
setting can be enabled for other PRs, but this controller uses a guarded merge
after validation rather than enabling auto-merge on unrelated PRs.

Failures appear in Actions logs; decisions and links appear in the run summary.
To stop publishing, disable **Publish maintenance** in Actions. Disable the
separate cloud automation to stop research/PR creation too.

## Weekly issue

`Weekly published changes` runs Mondays at 10:00 UTC. It reports the previous
completed Monday-Sunday UTC week, so this Monday's new merges appear in next
Monday's report. It includes all PRs merged to the default branch during that
window, not only maintenance PRs. It does not claim that a merge is a deployment,
tagged release, or published package, and it does not inventory direct pushes.

The issue links every PR and merge commit SHA and quotes its `What changed` and
`Why` sections. Missing rationale is explicitly marked as missing, not inferred.
The quoted explanations are PR-author claims, not independently verified facts.
No external model or extra secret is needed.

No issue is created for a week without merged PRs. A stable hidden week marker
allows reruns to update the same Actions-owned issue, even if it is closed,
instead of creating duplicates. The report body is automation-managed; put
discussion in comments. Oversize reports fail explicitly rather than publishing
a partial inventory.

Use **Actions > Weekly published changes > Run workflow** to rerun a report.
The optional `week_of` input must be a Monday (`YYYY-MM-DD`) from a completed
UTC week. Omitting it selects the previous completed week.
