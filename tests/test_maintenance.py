import copy
import datetime as dt
import importlib.util
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "maintenance", ROOT / ".github" / "scripts" / "maintenance.py",
)
maintenance = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(maintenance)

HEAD = "a" * 40
BASE = "b" * 40
REPO = {
    "full_name": "owner/repo", "owner": {"login": "owner"}, "default_branch": "main",
}
PR = {
    "number": 2, "node_id": "PR_node", "state": "open", "draft": True,
    "head": {"repo": {"full_name": "owner/repo"}, "ref": "copilot/task-123", "sha": HEAD},
    "base": {"ref": "main"}, "user": {"login": "Copilot"},
    "title": "Weekly maintenance: Update compatibility",
    "body": maintenance.MARKER + "\n" + maintenance.MERGE_MARKER
            + "\n## What changed\nA fix.\n## Why\nUpstream changed."
            "\n## Evidence\nhttps://example.com/docs",
    "changed_files": 1, "additions": 8, "deletions": 2, "commits": 1,
    "mergeable": True, "html_url": "https://github.com/owner/repo/pull/2",
    "updated_at": "2026-12-15T00:00:00Z", "merged_at": "2026-12-14T09:00:00Z",
    "merge_commit_sha": "c" * 40,
}


class FakeAPI:
    repository = "owner/repo"

    def __init__(self):
        self.calls = []
        self.responses = {
            ("GET", ""): REPO,
            ("GET", "/pulls/2"): PR,
            ("GET", "/branches/main"): {"commit": {"sha": BASE}},
            ("GET", "/compare/%s...%s" % (BASE, HEAD)): {"merge_base_commit": {"sha": BASE}},
            ("GET", "/commits/%s/status" % HEAD): {"state": "success"},
        }
        self.lists = {
            "/pulls?state=open&sort=created&direction=asc": [PR],
            "/pulls/2/files": [{"filename": "skills/claude-migrate/scripts/engine.py"}],
            "/pulls/2/commits": [{"author": {"login": "Copilot"}}],
            "/commits/%s/check-runs?filter=latest" % HEAD: [
                {"status": "completed", "conclusion": "success"},
            ],
            "/pulls/2/reviews": [],
            "/pulls?state=closed&sort=updated&direction=desc": [PR],
            "/issues?state=all": [],
        }
        self.threads = [{"isResolved": True}]

    def repo(self, method, path="", data=None):
        self.calls.append((method, path, data))
        if method == "GET":
            return copy.deepcopy(self.responses[(method, path)])
        if path.endswith("/merge"):
            return {"merged": True}
        return {"html_url": "https://github.com/owner/repo/issues/3"}

    def pages(self, path, key=None):
        return iter(copy.deepcopy(self.lists[path]))

    def request(self, method, path, data=None):
        self.calls.append((method, path, data))
        if "markPullRequestReadyForReview" in data["query"]:
            return {"data": {"markPullRequestReadyForReview": {"pullRequest": {"isDraft": False}}}}
        return {"data": {"repository": {"pullRequest": {"reviewThreads": {
            "nodes": self.threads,
            "pageInfo": {"hasNextPage": False, "endCursor": None},
        }}}}}


class MaintenanceTest(unittest.TestCase):
    def setUp(self):
        self.api = FakeAPI()
        self.environment = mock.patch.dict(os.environ, {
            "GITHUB_SERVER_URL": "https://github.com", "GITHUB_RUN_ID": "42",
        })
        self.environment.start()
        self.addCleanup(self.environment.stop)

    def publish(self, result="success"):
        maintenance.publish(self.api, 2, HEAD, BASE, result)

    def assert_no_merge(self):
        self.assertFalse(any(path.endswith("/merge") for _, path, _ in self.api.calls))

    def test_policy_rejects_forks_other_authors_workflows_and_renamed_policy_files(self):
        cases = [
            ("fork", {"head": {**PR["head"], "repo": {"full_name": "fork/repo"}}}, None),
            ("author", {"user": {"login": "other"}}, None),
            ("branch", {"head": {**PR["head"], "ref": "maintenance/custom"}}, None),
            ("evidence", {"body": maintenance.MARKER}, None),
            ("workflow", {}, {"filename": ".github/workflows/test.yml"}),
            ("rename", {}, {"filename": "README.md", "previous_filename": ".github/scripts/policy.py"}),
            ("large", {"additions": 401}, None),
        ]
        for label, changes, file in cases:
            with self.subTest(label=label):
                api = FakeAPI()
                if file:
                    api.lists["/pulls/2/files"] = [file]
                self.assertIsNotNone(maintenance.eligibility(api, REPO, {**PR, **changes}))
        self.assertIsNone(maintenance.eligibility(self.api, REPO, PR))

    def test_unverified_or_human_modified_commits_are_left_for_review(self):
        for author in (None, {"login": "other"}):
            with self.subTest(author=author):
                self.api.lists["/pulls/2/commits"] = [{"author": author}]
                self.publish()
                self.assertEqual(self.api.calls, [("GET", "", None), ("GET", "/pulls/2", None)])
                self.api.calls.clear()

    def test_prepare_outputs_exact_head_and_updates_stale_branch_before_validation(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "output"
            with mock.patch.dict(os.environ, {"GITHUB_OUTPUT": str(output)}):
                maintenance.prepare(self.api)
                self.assertIn("head=" + HEAD, output.read_text())
                output.unlink()
                self.api.responses[("GET", "/compare/%s...%s" % (BASE, HEAD))] = {
                    "merge_base_commit": {"sha": "old"},
                }
                maintenance.prepare(self.api)
                self.assertFalse(output.exists())
                self.assertIn(("PUT", "/pulls/2/update-branch", {"expected_head_sha": HEAD}),
                              self.api.calls)

    def test_failed_validation_posts_failure_and_never_merges(self):
        with self.assertRaisesRegex(RuntimeError, "validation failed"):
            self.publish("failure")
        status = next(data for _, path, data in self.api.calls if path == "/statuses/" + HEAD)
        self.assertEqual(status["state"], "failure")
        self.assert_no_merge()

    def test_success_marks_ready_and_merges_with_tested_head_guard(self):
        self.publish()
        self.assertIn(("PUT", "/pulls/2/merge", {"sha": HEAD, "merge_method": "squash"}),
                      self.api.calls)
        self.assertTrue(any("markPullRequestReadyForReview" in (data or {}).get("query", "")
                            for _, _, data in self.api.calls))

    def test_stale_head_or_base_never_gets_a_passing_status(self):
        for changed in ("head", "base"):
            with self.subTest(changed=changed):
                self.api = FakeAPI()
                if changed == "head":
                    self.api.responses[("GET", "/pulls/2")] = {
                        **PR, "head": {**PR["head"], "sha": "new"},
                    }
                else:
                    self.api.responses[("GET", "/branches/main")] = {"commit": {"sha": "new"}}
                self.publish()
                self.assertFalse(any(method != "GET" for method, _, _ in self.api.calls))

    def test_checks_requests_for_changes_and_unresolved_threads_block_merging(self):
        blockers = ("failed-check", "pending-status", "review", "thread")
        for blocker in blockers:
            with self.subTest(blocker=blocker):
                self.api = FakeAPI()
                if blocker == "failed-check":
                    self.api.lists["/commits/%s/check-runs?filter=latest" % HEAD] = [
                        {"status": "completed", "conclusion": "failure"},
                    ]
                elif blocker == "pending-status":
                    self.api.responses[("GET", "/commits/%s/status" % HEAD)] = {"state": "pending"}
                elif blocker == "review":
                    self.api.lists["/pulls/2/reviews"] = [
                        {"state": "CHANGES_REQUESTED", "user": {"login": "reviewer"}},
                    ]
                else:
                    self.api.threads = [{"isResolved": False}]
                self.publish()
                self.assert_no_merge()

    def test_head_changed_after_validation_never_merges(self):
        original = self.api.repo
        reads = 0

        def changed_head(method, path="", data=None):
            nonlocal reads
            response = original(method, path, data)
            if method == "GET" and path == "/pulls/2":
                reads += 1
                if reads == 2:
                    response["head"]["sha"] = "new"
            return response

        with mock.patch.object(self.api, "repo", side_effect=changed_head):
            self.publish()
        self.assert_no_merge()

    def test_report_completed_week_boundaries_and_no_change_weeks(self):
        now = dt.datetime(2026, 12, 21, 10, tzinfo=maintenance.UTC)
        start, end = maintenance.week_window(now)
        self.assertEqual(str(start.date()), "2026-12-14")
        self.assertEqual(str(end.date()), "2026-12-21")
        for week in ("2026-12-15", "2026-12-21"):
            with self.assertRaises(ValueError):
                maintenance.week_window(now, week)
        self.api.lists["/pulls?state=closed&sort=updated&direction=desc"] = [
            {**PR, "merged_at": "2026-12-21T00:00:00Z", "updated_at": "2026-12-21T00:00:00Z"},
            {**PR, "merged_at": None},
            {**PR, "base": {"ref": "other"}},
        ]
        maintenance.report(self.api, now)
        self.assertFalse(any(method != "GET" for method, _, _ in self.api.calls))

    def test_report_quotes_rationale_and_is_idempotent_including_closed_issues(self):
        now = dt.datetime(2026, 12, 21, 10, tzinfo=maintenance.UTC)
        maintenance.report(self.api, now)
        created = next(data for method, path, data in self.api.calls
                       if method == "POST" and path == "/issues")
        self.assertIn("> Upstream changed.", created["body"])
        self.assertIn(PR["html_url"], created["body"])
        self.api.lists["/issues?state=all"] = [{
            "number": 3, "user": {"login": "github-actions[bot]"}, "state": "closed",
            "body": created["body"], "html_url": "https://github.com/owner/repo/issues/3",
        }]
        self.api.calls.clear()
        maintenance.report(self.api, now)
        self.assertFalse(any(method != "GET" for method, _, _ in self.api.calls))
        self.api.lists["/issues?state=all"][0]["body"] += "\nOutdated"
        maintenance.report(self.api, now)
        self.assertIn(("PATCH", "/issues/3", {"body": created["body"]}), self.api.calls)

    def test_missing_rationale_is_not_invented_and_human_issues_are_not_overwritten(self):
        now = dt.datetime(2026, 12, 21, 10, tzinfo=maintenance.UTC)
        self.api.lists["/pulls?state=closed&sort=updated&direction=desc"] = [{**PR, "body": None}]
        maintenance.report(self.api, now)
        created = next(data for method, path, data in self.api.calls
                       if method == "POST" and path == "/issues")
        self.assertIn("No explicit rationale was supplied", created["body"])
        self.api.lists["/issues?state=all"] = [{
            "number": 3, "user": {"login": "owner"}, "body": created["body"],
        }]
        self.api.calls.clear()
        with self.assertRaisesRegex(RuntimeError, "not owned by GitHub Actions"):
            maintenance.report(self.api, now)
        self.assertFalse(any(method != "GET" for method, _, _ in self.api.calls))


if __name__ == "__main__":
    unittest.main()
