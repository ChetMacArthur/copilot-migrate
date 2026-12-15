"""Trusted Actions controller. Never import or execute a candidate PR's code here."""

import datetime as dt
import html
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request


MARKER = "<!-- copilot-migrate-weekly-maintenance -->"
MERGE_MARKER = "<!-- copilot-migrate-auto-merge:eligible -->"
TITLE_PREFIX = "Weekly maintenance:"
CHECK_CONTEXT = "test"
BOT_LOGINS = {"copilot", "copilot-swe-agent[bot]", "github-actions[bot]"}
ALLOWED_PATHS = re.compile(
    r"(?:README\.md|docs/(?:cheatsheet|compatibility|rollout)\.md|"
    r"skills/claude-migrate/(?:SKILL\.md|scripts/(?:engine|migrate)\.py)|"
    r"com\.github\.copilot/agents/migration-auditor\.agent\.md|tests/test_migration\.py)"
)
UTC = dt.timezone.utc


class API:
    def __init__(self):
        self.root = os.environ.get("GITHUB_API_URL", "https://api.github.com")
        self.repository = os.environ["GITHUB_REPOSITORY"]
        self.token = os.environ["GH_TOKEN"]

    def request(self, method, path, data=None):
        payload = None if data is None else json.dumps(data).encode("utf-8")
        request = urllib.request.Request(
            self.root + path, data=payload, method=method,
            headers={
                "Authorization": "Bearer " + self.token,
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
                "Content-Type": "application/json",
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                body = response.read()
                return json.loads(body) if body else None
        except urllib.error.HTTPError as error:
            # Do not echo response bodies, which may contain untrusted PR text.
            raise RuntimeError(
                "%s %s failed: HTTP %s" % (method, path, error.code)
            ) from error

    def repo(self, method, path="", data=None):
        return self.request(method, "/repos/" + self.repository + path, data)

    def pages(self, path, key=None):
        page = 1
        while True:
            separator = "&" if "?" in path else "?"
            response = self.repo("GET", path + separator + "per_page=100&page=%d" % page)
            items = response[key] if key else response
            yield from items
            if len(items) < 100:
                return
            page += 1


def notice(message):
    print(message)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as output:
            output.write(message + "\n\n")


def section(body, heading):
    match = re.search(
        r"^## " + re.escape(heading) + r"\s*\n(.*?)(?=^## |\Z)",
        body, re.MULTILINE | re.DOTALL,
    )
    return match.group(1).strip() if match else ""


def eligibility(api, repo, pr):
    if pr["state"] != "open" or pr["base"]["ref"] != repo["default_branch"]:
        return "not an open default-branch PR"
    if pr["head"]["repo"] is None or pr["head"]["repo"]["full_name"] != repo["full_name"]:
        return "fork PR"
    allowed_authors = BOT_LOGINS | {repo["owner"]["login"].lower()}
    if pr["user"]["login"].lower() not in allowed_authors:
        return "untrusted PR author"
    if not pr["head"]["ref"].startswith("copilot/"):
        return "not an assigned copilot/ branch"
    body = pr.get("body") or ""
    if not pr["title"].startswith(TITLE_PREFIX) or MARKER not in body:
        return "missing maintenance title or marker"
    if MERGE_MARKER not in body:
        return "not explicitly opted into automatic merging"
    if not all(section(body, name) for name in ("What changed", "Why", "Evidence")):
        return "missing change rationale or evidence"
    files = list(api.pages("/pulls/%d/files" % pr["number"]))
    if len(files) != pr["changed_files"] or not files:
        return "incomplete changed-file inventory"
    if len(files) > 10 or pr["additions"] + pr["deletions"] > 400:
        return "exceeds automatic merge size limits"
    for file in files:
        paths = [file["filename"]]
        if file.get("previous_filename"):
            paths.append(file["previous_filename"])
        if not all(ALLOWED_PATHS.fullmatch(path) for path in paths):
            return "contains workflow, policy, or non-allowlisted paths"
    commits = list(api.pages("/pulls/%d/commits" % pr["number"]))
    if len(commits) != pr["commits"] or not commits:
        return "incomplete commit inventory"
    if any((commit.get("author") or {}).get("login", "").lower() not in allowed_authors
           for commit in commits):
        return "human-modified or unverifiable commit authorship"
    return None


def base_sha(api, repo):
    branch = urllib.parse.quote(repo["default_branch"], safe="")
    return api.repo("GET", "/branches/" + branch)["commit"]["sha"]


def prepare(api):
    repo = api.repo("GET")
    for item in api.pages("/pulls?state=open&sort=created&direction=asc"):
        pr = api.repo("GET", "/pulls/%d" % item["number"])
        reason = eligibility(api, repo, pr)
        if reason:
            notice("PR #%d left for manual handling: %s." % (pr["number"], reason))
            continue
        head = pr["head"]["sha"]
        base = base_sha(api, repo)
        comparison = api.repo("GET", "/compare/%s...%s" % (base, head))
        if comparison["merge_base_commit"]["sha"] != base:
            api.repo("PUT", "/pulls/%d/update-branch" % pr["number"],
                     {"expected_head_sha": head})
            notice("Updated PR #%d with the current base; validation will run next time."
                   % pr["number"])
            return
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as output:
            output.write("number=%d\nhead=%s\nbase=%s\n" % (pr["number"], head, base))
        notice("Selected PR #%d at `%s` against `%s`." % (pr["number"], head, base))
        return
    notice("No eligible maintenance PRs.")


def checks_clear(api, number, head):
    runs = list(api.pages("/commits/%s/check-runs?filter=latest" % head, "check_runs"))
    if any(run["status"] != "completed" or run["conclusion"] != "success" for run in runs):
        return False
    statuses = api.repo("GET", "/commits/%s/status" % head)
    if statuses["state"] != "success":
        return False
    # GitHub enforces required reviews too; this also honors optional change requests.
    reviews = list(api.pages("/pulls/%d/reviews" % number))
    latest = {}
    for review in reviews:
        if review["state"] not in ("COMMENTED", "PENDING"):
            latest[review["user"]["login"]] = review["state"]
    if "CHANGES_REQUESTED" in latest.values() or any(
            review["state"] == "PENDING" for review in reviews):
        return False
    owner, name = api.repository.split("/")
    cursor = None
    while True:
        result = api.request("POST", "/graphql", {
            "query": """query($owner: String!, $name: String!, $number: Int!, $after: String) {
              repository(owner: $owner, name: $name) {
                pullRequest(number: $number) {
                  reviewThreads(first: 100, after: $after) {
                    nodes { isResolved }
                    pageInfo { hasNextPage endCursor }
                  }
                }
              }
            }""",
            "variables": {"owner": owner, "name": name, "number": number, "after": cursor},
        })
        if result.get("errors"):
            raise RuntimeError("Cannot verify review threads: GraphQL returned errors")
        threads = result["data"]["repository"]["pullRequest"]["reviewThreads"]
        if any(not thread["isResolved"] for thread in threads["nodes"]):
            return False
        if not threads["pageInfo"]["hasNextPage"]:
            return True
        cursor = threads["pageInfo"]["endCursor"]


def publish(api, number, head, base, result):
    repo = api.repo("GET")
    pr = api.repo("GET", "/pulls/%d" % number)
    reason = eligibility(api, repo, pr)
    if reason or pr["head"]["sha"] != head or base_sha(api, repo) != base:
        notice("PR #%d changed or is no longer eligible; not publishing a status or merging."
               % number)
        return
    succeeded = result == "success"
    api.repo("POST", "/statuses/" + head, {
        "state": "success" if succeeded else "failure",
        "context": CHECK_CONTEXT,
        "description": "Independent maintenance validation " + ("passed" if succeeded else "failed"),
        "target_url": "%s/%s/actions/runs/%s" % (
            os.environ["GITHUB_SERVER_URL"], api.repository, os.environ["GITHUB_RUN_ID"]),
    })
    if not succeeded:
        raise RuntimeError("Independent validation failed; PR left unmerged")
    if not checks_clear(api, number, head):
        notice("PR #%d is waiting for checks or review blockers; will retry next run." % number)
        return
    if pr["draft"]:
        response = api.request("POST", "/graphql", {
            "query": """mutation($id: ID!) {
              markPullRequestReadyForReview(input: {pullRequestId: $id}) {
                pullRequest { isDraft }
              }
            }""",
            "variables": {"id": pr["node_id"]},
        })
        if response.get("errors") or response["data"]["markPullRequestReadyForReview"]["pullRequest"]["isDraft"]:
            raise RuntimeError("Unable to mark the validated PR ready for review")
    live = api.repo("GET", "/pulls/%d" % number)
    if (eligibility(api, repo, live) or live["head"]["sha"] != head
            or base_sha(api, repo) != base or live["mergeable"] is not True
            or not checks_clear(api, number, head)):
        notice("PR #%d has changed or is not mergeable; left unmerged." % number)
        return
    merged = api.repo("PUT", "/pulls/%d/merge" % number, {
        "sha": head, "merge_method": "squash",
    })
    if not merged.get("merged"):
        raise RuntimeError("GitHub did not confirm the PR was merged")
    notice("Merged PR #%d: %s" % (number, live["html_url"]))


def week_window(now, week_of=""):
    today = now.astimezone(UTC).date()
    current_monday = today - dt.timedelta(days=today.weekday())
    start_date = dt.date.fromisoformat(week_of) if week_of else current_monday - dt.timedelta(days=7)
    if start_date.weekday() != 0:
        raise ValueError("week_of must be a Monday in YYYY-MM-DD format")
    start = dt.datetime.combine(start_date, dt.time(), UTC)
    end = start + dt.timedelta(days=7)
    if end > now:
        raise ValueError("Only completed UTC weeks can be reported")
    return start, end


def quote(text):
    return "\n".join("> " + html.escape(line, quote=False).replace("@", "&#64;")
                     for line in text[:1600].splitlines())


def report(api, now, week_of=""):
    start, end = week_window(now, week_of)
    repo = api.repo("GET")
    entries = []
    for pr in api.pages("/pulls?state=closed&sort=updated&direction=desc"):
        updated = dt.datetime.fromisoformat(pr["updated_at"].replace("Z", "+00:00"))
        if updated < start:
            break
        if pr["merged_at"] is None or pr["base"]["ref"] != repo["default_branch"]:
            continue
        merged_at = dt.datetime.fromisoformat(pr["merged_at"].replace("Z", "+00:00"))
        if start <= merged_at < end:
            entries.append(pr)
    if not entries:
        notice("No PRs merged to the default branch that week; no issue created.")
        return
    entries.sort(key=lambda pr: (pr["merged_at"], pr["number"]))
    marker = "<!-- copilot-migrate-weekly-report:%s -->" % start.date()
    title = "Published changes: week of %s" % start.date()
    lines = [
        marker, "# Published changes", "",
        "%s through %s (UTC), merged to `%s`." % (
            start.date(), (end - dt.timedelta(days=1)).date(), repo["default_branch"]),
        "", "This report covers merged PRs, not deployments, tags, or direct pushes.",
        "The excerpts below are PR-author explanations, not independently verified conclusions.",
    ]
    for pr in entries:
        body = pr.get("body") or ""
        changed = section(body, "What changed")
        if not changed:
            changed = "No structured change summary was supplied; see the linked PR."
        why = section(body, "Why") or "No explicit rationale was supplied; see the linked PR."
        lines += [
            "", "## [#%d](%s): %s" % (
                pr["number"], pr["html_url"], html.escape(pr["title"]).replace("@", "&#64;")),
            "", "**What changed**", "", quote(changed), "", "**Why**", "", quote(why),
            "", "Merged %s; commit `%s`." % (pr["merged_at"], pr["merge_commit_sha"]),
        ]
    body = "\n".join(lines) + "\n"
    if len(body) > 60000:
        raise RuntimeError("Weekly report exceeds the issue size budget; no partial report published")
    matches = [
        issue for issue in api.pages("/issues?state=all")
        if "pull_request" not in issue and marker in (issue.get("body") or "")
    ]
    if len(matches) > 1:
        raise RuntimeError("Multiple issues match this week; resolve duplicates before retrying")
    if matches:
        issue = matches[0]
        if issue["user"]["login"] != "github-actions[bot]":
            raise RuntimeError("Refusing to overwrite a report issue not owned by GitHub Actions")
        if issue["body"] == body:
            notice("Weekly report already current: " + issue["html_url"])
            return
        issue = api.repo("PATCH", "/issues/%d" % issue["number"], {"body": body})
    else:
        issue = api.repo("POST", "/issues", {"title": title, "body": body})
    notice("Weekly report: " + issue["html_url"])


def main():
    api = API()
    command = sys.argv[1]
    if command == "prepare":
        prepare(api)
    elif command == "publish":
        publish(api, int(os.environ["PR_NUMBER"]), os.environ["HEAD_SHA"],
                os.environ["BASE_SHA"], os.environ["VALIDATION_RESULT"])
    elif command == "report":
        report(api, dt.datetime.now(UTC), os.environ.get("WEEK_OF", ""))
    else:
        raise ValueError("Unknown maintenance command")


if __name__ == "__main__":
    main()
