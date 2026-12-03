from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import textwrap
import unittest


SKILL_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = SKILL_ROOT / "scripts" / "pr_loop.py"


def run(*args: str, cwd: Path) -> str:
    completed = subprocess.run(
        args,
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
    )
    return completed.stdout.strip()


def make_repository(root: Path) -> tuple[Path, str, str]:
    repository = root / "repository"
    repository.mkdir()
    run("git", "init", "-b", "feature", cwd=repository)
    run("git", "config", "user.name", "Test", cwd=repository)
    run("git", "config", "user.email", "test@example.com", cwd=repository)
    (repository / "example.py").write_text("value = 1\n", encoding="utf-8")
    run("git", "add", "example.py", cwd=repository)
    run("git", "commit", "-m", "base", cwd=repository)
    base_oid = run("git", "rev-parse", "HEAD", cwd=repository)
    (repository / "example.py").write_text("value = 2\n", encoding="utf-8")
    run("git", "commit", "-am", "head", cwd=repository)
    head_oid = run("git", "rev-parse", "HEAD", cwd=repository)
    return repository, base_oid, head_oid


def pr_payload(base_oid: str, head_oid: str, threads: list[dict]) -> dict:
    return {
        "data": {
            "viewer": {"login": "almog"},
            "repository": {
                "pullRequest": {
                    "number": 7,
                    "url": "https://github.com/octo/repo/pull/7",
                    "title": "Example",
                    "state": "OPEN",
                    "baseRefName": "main",
                    "baseRefOid": base_oid,
                    "headRefName": "feature",
                    "headRefOid": head_oid,
                    "headRepository": {"nameWithOwner": "octo/repo"},
                    "reviewThreads": {
                        "pageInfo": {"hasNextPage": False, "endCursor": None},
                        "nodes": threads,
                    },
                }
            },
        }
    }


def thread_header(
    thread_id: str,
    *,
    resolved: bool,
    last_comment_id: str,
    last_body: str,
    last_author: str,
) -> dict:
    return {
        "id": thread_id,
        "isResolved": resolved,
        "isOutdated": False,
        "path": "example.py",
        "line": 1,
        "diffSide": "RIGHT",
        "startLine": None,
        "startDiffSide": None,
        "originalLine": 1,
        "originalStartLine": None,
        "comments": {
            "nodes": [
                {
                    "id": last_comment_id,
                    "body": last_body,
                    "createdAt": "2026-08-05T10:00:00Z",
                    "updatedAt": "2026-08-05T10:00:00Z",
                    "author": {"login": last_author},
                }
            ]
        },
    }


def comments_payload(comments: list[dict]) -> dict:
    return {
        "data": {
            "node": {
                "comments": {
                    "pageInfo": {"hasNextPage": False, "endCursor": None},
                    "nodes": comments,
                }
            }
        }
    }


def thread_state_payload(comments: list[dict]) -> dict:
    return {
        "data": {
            "node": {
                "history": {
                    "pageInfo": {"hasNextPage": False, "endCursor": None},
                    "nodes": [
                        {"id": comment["id"], "updatedAt": comment["updatedAt"]}
                        for comment in comments
                    ],
                },
                "latest": {
                    "nodes": [comments[-1]] if comments else [],
                },
            }
        }
    }


class PrLoopCliTest(unittest.TestCase):
    def invoke(
        self,
        repository: Path,
        responses: list[dict],
        *arguments: str,
    ) -> subprocess.CompletedProcess[str]:
        fake_root = Path(tempfile.mkdtemp(prefix="fake-gh-", dir=repository.parent))
        queue_path = fake_root / "queue.json"
        log_path = fake_root / "log.json"
        queue_path.write_text(json.dumps(responses), encoding="utf-8")
        log_path.write_text("[]", encoding="utf-8")
        gh = fake_root / "gh"
        gh.write_text(
            textwrap.dedent(
                """\
                #!/usr/bin/env python3
                import json
                import os
                from pathlib import Path
                import sys

                queue_path = Path(os.environ["GH_FAKE_QUEUE"])
                log_path = Path(os.environ["GH_FAKE_LOG"])
                queue = json.loads(queue_path.read_text(encoding="utf-8"))
                if not queue:
                    print("fake gh response queue exhausted", file=sys.stderr)
                    raise SystemExit(97)
                response = queue.pop(0)
                queue_path.write_text(json.dumps(queue), encoding="utf-8")
                log = json.loads(log_path.read_text(encoding="utf-8"))
                log.append({"argv": sys.argv[1:], "stdin": sys.stdin.read()})
                log_path.write_text(json.dumps(log), encoding="utf-8")
                if response.get("stderr"):
                    print(response["stderr"], file=sys.stderr)
                if "json" in response:
                    print(json.dumps(response["json"]))
                elif response.get("stdout"):
                    print(response["stdout"])
                raise SystemExit(response.get("exit_code", 0))
                """
            ),
            encoding="utf-8",
        )
        gh.chmod(0o755)
        environment = os.environ.copy()
        environment["PATH"] = f"{fake_root}{os.pathsep}{environment['PATH']}"
        environment["GH_FAKE_QUEUE"] = str(queue_path)
        environment["GH_FAKE_LOG"] = str(log_path)
        completed = subprocess.run(
            [sys.executable, str(SCRIPT), *arguments],
            cwd=repository,
            env=environment,
            capture_output=True,
            text=True,
        )
        completed.gh_log = json.loads(log_path.read_text(encoding="utf-8"))
        return completed

    def test_snapshot_returns_full_unresolved_review_threads(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            repository, base_oid, head_oid = make_repository(Path(temporary))
            unresolved = thread_header(
                "THREAD_1",
                resolved=False,
                last_comment_id="COMMENT_2",
                last_body="Please fix the null path.",
                last_author="almog",
            )
            resolved = thread_header(
                "THREAD_2",
                resolved=True,
                last_comment_id="COMMENT_3",
                last_body="Already done.",
                last_author="reviewer",
            )
            comments = [
                {
                    "id": "COMMENT_1",
                    "body": "Could this return null?",
                    "createdAt": "2026-08-05T09:00:00Z",
                    "updatedAt": "2026-08-05T09:00:00Z",
                    "author": {"login": "reviewer"},
                },
                {
                    "id": "COMMENT_2",
                    "body": "Please fix the null path.",
                    "createdAt": "2026-08-05T10:00:00Z",
                    "updatedAt": "2026-08-05T10:00:00Z",
                    "author": {"login": "almog"},
                },
            ]

            completed = self.invoke(
                repository,
                [
                    {"json": pr_payload(base_oid, head_oid, [unresolved, resolved])},
                    {"json": comments_payload(comments)},
                ],
                "snapshot",
                "--repo",
                "octo/repo",
                "--pr",
                "7",
            )

            self.assertEqual(completed.returncode, 0, completed.stderr)
            payload = json.loads(completed.stdout)
            self.assertEqual(payload["schema_version"], 1)
            self.assertEqual(payload["summary"], {"pending": 1, "waiting": 0, "unresolved": 1})
            self.assertEqual([thread["id"] for thread in payload["threads"]], ["THREAD_1"])
            self.assertEqual(
                [comment["body"] for comment in payload["threads"][0]["comments"]],
                ["Could this return null?", "Please fix the null path."],
            )
            self.assertTrue(payload["threads"][0]["comments"][1]["is_user"])
            self.assertNotIn("diff_hunk", payload["threads"][0]["comments"][0])
            self.assertNotIn("comments(last: 1)", completed.gh_log[0]["stdin"])

    def test_snapshot_fails_instead_of_truncating_an_oversized_thread(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            repository, base_oid, head_oid = make_repository(Path(temporary))
            header = thread_header(
                "THREAD_1",
                resolved=False,
                last_comment_id="COMMENT_1",
                last_body="A deliberately long review comment.",
                last_author="reviewer",
            )
            comments = [
                {
                    "id": "COMMENT_1",
                    "body": "A deliberately long review comment.",
                    "createdAt": "2026-08-05T09:00:00Z",
                    "updatedAt": "2026-08-05T09:00:00Z",
                    "author": {"login": "reviewer"},
                }
            ]

            completed = self.invoke(
                repository,
                [
                    {"json": pr_payload(base_oid, head_oid, [header])},
                    {"json": comments_payload(comments)},
                ],
                "snapshot",
                "--repo",
                "octo/repo",
                "--pr",
                "7",
                "--max-thread-bytes",
                "10",
            )

            self.assertEqual(completed.returncode, 1)
            payload = json.loads(completed.stdout)
            self.assertEqual(payload["code"], "content_limit_exceeded")
            self.assertEqual(payload["data"]["thread_id"], "THREAD_1")
            self.assertGreater(payload["data"]["observed_bytes"], 10)

    def test_snapshot_caps_the_serialized_thread_not_only_comment_bodies(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            repository, base_oid, head_oid = make_repository(Path(temporary))
            header = thread_header(
                "THREAD_1",
                resolved=False,
                last_comment_id="COMMENT_1",
                last_body="",
                last_author="reviewer",
            )
            comments = [header["comments"]["nodes"][0]]

            completed = self.invoke(
                repository,
                [
                    {"json": pr_payload(base_oid, head_oid, [header])},
                    {"json": comments_payload(comments)},
                ],
                "snapshot",
                "--repo",
                "octo/repo",
                "--pr",
                "7",
                "--max-thread-bytes",
                "100",
            )

            self.assertEqual(completed.returncode, 1)
            payload = json.loads(completed.stdout)
            self.assertEqual(payload["code"], "content_limit_exceeded")
            self.assertGreater(payload["data"]["observed_bytes"], 100)

    def test_snapshot_resolves_the_current_branch_pull_request(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            repository, base_oid, head_oid = make_repository(Path(temporary))
            header = thread_header(
                "THREAD_1",
                resolved=False,
                last_comment_id="COMMENT_1",
                last_body="Please explain this branch.",
                last_author="reviewer",
            )
            comments = [
                {
                    "id": "COMMENT_1",
                    "body": "Please explain this branch.",
                    "createdAt": "2026-08-05T09:00:00Z",
                    "updatedAt": "2026-08-05T09:00:00Z",
                    "author": {"login": "reviewer"},
                }
            ]

            completed = self.invoke(
                repository,
                [
                    {
                        "json": {
                            "number": 7,
                            "url": "https://github.com/octo/repo/pull/7",
                        }
                    },
                    {"json": pr_payload(base_oid, head_oid, [header])},
                    {"json": comments_payload(comments)},
                ],
                "snapshot",
            )

            self.assertEqual(completed.returncode, 0, completed.stderr)
            payload = json.loads(completed.stdout)
            self.assertEqual(payload["pull_request"]["owner"], "octo")
            self.assertEqual(payload["pull_request"]["repo"], "repo")
            self.assertEqual(payload["pull_request"]["number"], 7)

    def test_apply_replies_and_resolves_existing_threads(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            repository, base_oid, head_oid = make_repository(root)
            reply_header = thread_header(
                "THREAD_REPLY",
                resolved=False,
                last_comment_id="COMMENT_REPLY",
                last_body="Why keep this branch?",
                last_author="reviewer",
            )
            resolve_header = thread_header(
                "THREAD_RESOLVE",
                resolved=False,
                last_comment_id="COMMENT_RESOLVE",
                last_body="Handle the null path.",
                last_author="reviewer",
            )
            reply_comments = [
                {
                    "id": "COMMENT_REPLY",
                    "body": "Why keep this branch?",
                    "createdAt": "2026-08-05T10:00:00Z",
                    "updatedAt": "2026-08-05T10:00:00Z",
                    "author": {"login": "reviewer"},
                }
            ]
            resolve_comments = [
                {
                    "id": "COMMENT_RESOLVE",
                    "body": "Handle the null path.",
                    "createdAt": "2026-08-05T10:00:00Z",
                    "updatedAt": "2026-08-05T10:00:00Z",
                    "author": {"login": "reviewer"},
                }
            ]
            snapshot_result = self.invoke(
                repository,
                [
                    {"json": pr_payload(base_oid, head_oid, [reply_header, resolve_header])},
                    {"json": comments_payload(reply_comments)},
                    {"json": comments_payload(resolve_comments)},
                ],
                "snapshot",
                "--repo",
                "octo/repo",
                "--pr",
                "7",
            )
            self.assertEqual(snapshot_result.returncode, 0, snapshot_result.stderr)
            snapshot_payload = json.loads(snapshot_result.stdout)
            plan_path = root / "plan.json"
            plan_path.write_text(
                json.dumps(
                    {
                        "schema_version": 1,
                        "snapshot_id": snapshot_payload["snapshot_id"],
                        "actions": [
                            {
                                "action": "reply",
                                "thread_id": "THREAD_REPLY",
                                "expected_last_comment_id": "COMMENT_REPLY",
                                "body": "[agent]: [agent]: Explanation:\n\n    tenant isolation\n",
                            },
                            {
                                "action": "resolve",
                                "thread_id": "THREAD_RESOLVE",
                                "expected_last_comment_id": "COMMENT_RESOLVE",
                            },
                        ],
                    }
                ),
                encoding="utf-8",
            )

            completed = self.invoke(
                repository,
                [
                    {"json": pr_payload(base_oid, head_oid, [reply_header, resolve_header])},
                    {"json": thread_state_payload([reply_header["comments"]["nodes"][0]])},
                    {"json": thread_state_payload([resolve_header["comments"]["nodes"][0]])},
                    {
                        "json": {
                            "data": {
                                "addPullRequestReviewThreadReply": {
                                    "comment": {
                                        "id": "AGENT_COMMENT",
                                        "body": "[agent]: Explanation:\n\n    tenant isolation\n",
                                        "url": "https://github.com/octo/repo/pull/7#discussion_r1",
                                    }
                                }
                            }
                        }
                    },
                    {
                        "json": {
                            "data": {
                                "resolveReviewThread": {
                                    "thread": {"id": "THREAD_RESOLVE", "isResolved": True}
                                }
                            }
                        }
                    },
                ],
                "apply",
                "--repo",
                "octo/repo",
                "--pr",
                "7",
                "--plan",
                str(plan_path),
            )

            self.assertEqual(completed.returncode, 0, completed.stderr)
            payload = json.loads(completed.stdout)
            self.assertEqual(
                [(result["thread_id"], result["action"]) for result in payload["results"]],
                [("THREAD_REPLY", "reply"), ("THREAD_RESOLVE", "resolve")],
            )
            reply_call = completed.gh_log[3]
            self.assertIn("body=[agent]: Explanation:\n\n    tenant isolation\n", reply_call["argv"])

    def test_status_is_compact_and_uses_pending_as_its_exit_condition(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            repository, base_oid, head_oid = make_repository(Path(temporary))
            pending = thread_header(
                "THREAD_PENDING",
                resolved=False,
                last_comment_id="COMMENT_1",
                last_body="Please fix this.",
                last_author="reviewer",
            )
            pending_result = self.invoke(
                repository,
                [
                    {"json": pr_payload(base_oid, head_oid, [pending])},
                    {"json": thread_state_payload([pending["comments"]["nodes"][0]])},
                ],
                "status",
                "--repo",
                "octo/repo",
                "--pr",
                "7",
            )

            self.assertEqual(pending_result.returncode, 2, pending_result.stderr)
            pending_payload = json.loads(pending_result.stdout)
            self.assertEqual(
                set(pending_payload),
                {"schema_version", "command", "summary", "pending_threads", "waiting_threads"},
            )
            self.assertEqual(pending_payload["pending_threads"], ["THREAD_PENDING"])
            self.assertNotIn("Please fix this.", pending_result.stdout)

            waiting = thread_header(
                "THREAD_WAITING",
                resolved=False,
                last_comment_id="COMMENT_2",
                last_body="[agent]: The current approach preserves isolation.",
                last_author="almog",
            )
            waiting_result = self.invoke(
                repository,
                [
                    {"json": pr_payload(base_oid, head_oid, [waiting])},
                    {"json": thread_state_payload([waiting["comments"]["nodes"][0]])},
                ],
                "status",
                "--repo",
                "octo/repo",
                "--pr",
                "7",
            )

            self.assertEqual(waiting_result.returncode, 0, waiting_result.stderr)
            waiting_payload = json.loads(waiting_result.stdout)
            self.assertEqual(waiting_payload["waiting_threads"], ["THREAD_WAITING"])
            self.assertEqual(waiting_payload["summary"]["pending"], 0)

    def test_apply_resolves_the_current_branch_target(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            repository, base_oid, head_oid = make_repository(root)
            header = thread_header(
                "THREAD_1",
                resolved=False,
                last_comment_id="COMMENT_1",
                last_body="Please fix this.",
                last_author="reviewer",
            )
            snapshot_result = self.invoke(
                repository,
                [
                    {"json": pr_payload(base_oid, head_oid, [header])},
                    {
                        "json": comments_payload(
                            [
                                {
                                    "id": "COMMENT_1",
                                    "body": "Please fix this.",
                                    "createdAt": "2026-08-05T10:00:00Z",
                                    "updatedAt": "2026-08-05T10:00:00Z",
                                    "author": {"login": "reviewer"},
                                }
                            ]
                        )
                    },
                ],
                "snapshot",
                "--repo",
                "octo/repo",
                "--pr",
                "7",
            )
            snapshot_payload = json.loads(snapshot_result.stdout)
            plan_path = root / "plan.json"
            plan_path.write_text(
                json.dumps(
                    {
                        "schema_version": 1,
                        "snapshot_id": snapshot_payload["snapshot_id"],
                        "actions": [
                            {
                                "action": "resolve",
                                "thread_id": "THREAD_1",
                                "expected_last_comment_id": "COMMENT_1",
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )

            completed = self.invoke(
                repository,
                [
                    {"json": {"number": 7, "url": "https://github.com/octo/repo/pull/7"}},
                    {"json": pr_payload(base_oid, head_oid, [header])},
                    {"json": thread_state_payload([header["comments"]["nodes"][0]])},
                    {
                        "json": {
                            "data": {
                                "resolveReviewThread": {
                                    "thread": {"id": "THREAD_1", "isResolved": True}
                                }
                            }
                        }
                    },
                ],
                "apply",
                "--plan",
                str(plan_path),
            )

            self.assertEqual(completed.returncode, 0, completed.stderr)
            self.assertEqual(json.loads(completed.stdout)["results"][0]["action"], "resolve")

    def test_apply_rejects_an_edited_comment_before_any_mutation(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            repository, base_oid, head_oid = make_repository(root)
            original_header = thread_header(
                "THREAD_1",
                resolved=False,
                last_comment_id="COMMENT_1",
                last_body="Use the old approach.",
                last_author="reviewer",
            )
            original_comments = [
                {
                    "id": "COMMENT_1",
                    "body": "Use the old approach.",
                    "createdAt": "2026-08-05T09:00:00Z",
                    "updatedAt": "2026-08-05T09:00:00Z",
                    "author": {"login": "reviewer"},
                }
            ]
            snapshot_result = self.invoke(
                repository,
                [
                    {"json": pr_payload(base_oid, head_oid, [original_header])},
                    {"json": comments_payload(original_comments)},
                ],
                "snapshot",
                "--repo",
                "octo/repo",
                "--pr",
                "7",
            )
            snapshot_payload = json.loads(snapshot_result.stdout)
            plan_path = root / "plan.json"
            plan_path.write_text(
                json.dumps(
                    {
                        "schema_version": 1,
                        "snapshot_id": snapshot_payload["snapshot_id"],
                        "actions": [
                            {
                                "action": "resolve",
                                "thread_id": "THREAD_1",
                                "expected_last_comment_id": "COMMENT_1",
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )
            edited_header = thread_header(
                "THREAD_1",
                resolved=False,
                last_comment_id="COMMENT_1",
                last_body="Use the new approach instead.",
                last_author="reviewer",
            )
            edited_header["comments"]["nodes"][0]["updatedAt"] = "2026-08-05T11:00:00Z"

            completed = self.invoke(
                repository,
                [
                    {"json": pr_payload(base_oid, head_oid, [edited_header])},
                    {"json": thread_state_payload([edited_header["comments"]["nodes"][0]])},
                ],
                "apply",
                "--repo",
                "octo/repo",
                "--pr",
                "7",
                "--plan",
                str(plan_path),
            )

            self.assertEqual(completed.returncode, 1)
            self.assertEqual(json.loads(completed.stdout)["code"], "stale_plan")
            self.assertEqual(len(completed.gh_log), 2)

    def test_apply_rejects_an_earlier_edited_comment_when_latest_is_unchanged(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            repository, base_oid, head_oid = make_repository(root)
            header = thread_header(
                "THREAD_1",
                resolved=False,
                last_comment_id="COMMENT_2",
                last_body="Latest comment remains unchanged.",
                last_author="reviewer",
            )
            comments = [
                {
                    "id": "COMMENT_1",
                    "body": "Original earlier comment.",
                    "createdAt": "2026-08-05T09:00:00Z",
                    "updatedAt": "2026-08-05T09:00:00Z",
                    "author": {"login": "reviewer"},
                },
                header["comments"]["nodes"][0],
            ]
            snapshot_result = self.invoke(
                repository,
                [
                    {"json": pr_payload(base_oid, head_oid, [header])},
                    {"json": comments_payload(comments)},
                ],
                "snapshot",
                "--repo",
                "octo/repo",
                "--pr",
                "7",
            )
            snapshot_payload = json.loads(snapshot_result.stdout)
            plan_path = root / "plan.json"
            plan_path.write_text(
                json.dumps(
                    {
                        "schema_version": 1,
                        "snapshot_id": snapshot_payload["snapshot_id"],
                        "actions": [
                            {
                                "action": "resolve",
                                "thread_id": "THREAD_1",
                                "expected_last_comment_id": "COMMENT_2",
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )
            edited_comments = [comments[0] | {"updatedAt": "2026-08-05T11:00:00Z"}, comments[1]]

            completed = self.invoke(
                repository,
                [
                    {"json": pr_payload(base_oid, head_oid, [header])},
                    {"json": thread_state_payload(edited_comments)},
                ],
                "apply",
                "--repo",
                "octo/repo",
                "--pr",
                "7",
                "--plan",
                str(plan_path),
            )

            self.assertEqual(completed.returncode, 1)
            self.assertEqual(json.loads(completed.stdout)["code"], "stale_plan")
            self.assertEqual(len(completed.gh_log), 2)

    def test_snapshot_classifies_waiting_and_includes_only_needed_diff_hunks(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            repository, base_oid, head_oid = make_repository(Path(temporary))
            waiting = thread_header(
                "THREAD_WAITING",
                resolved=False,
                last_comment_id="COMMENT_WAITING",
                last_body="[agent]: Keeping this for tenant isolation.",
                last_author="almog",
            )
            outdated = thread_header(
                "THREAD_OUTDATED",
                resolved=False,
                last_comment_id="COMMENT_OUTDATED",
                last_body="This old line still looks unsafe.",
                last_author="reviewer",
            )
            outdated["isOutdated"] = True
            outdated["line"] = None
            waiting_comments = [waiting["comments"]["nodes"][0]]
            outdated_comment = outdated["comments"]["nodes"][0] | {
                "diffHunk": "@@ -1 +1 @@\n-value = 1\n+value = 2"
            }

            completed = self.invoke(
                repository,
                [
                    {"json": pr_payload(base_oid, head_oid, [waiting, outdated])},
                    {"json": comments_payload(waiting_comments)},
                    {"json": comments_payload([outdated_comment])},
                ],
                "snapshot",
                "--repo",
                "octo/repo",
                "--pr",
                "7",
            )

            self.assertEqual(completed.returncode, 0, completed.stderr)
            payload = json.loads(completed.stdout)
            threads = {thread["id"]: thread for thread in payload["threads"]}
            self.assertEqual(threads["THREAD_WAITING"]["state"], "waiting")
            self.assertEqual(threads["THREAD_OUTDATED"]["state"], "pending")
            self.assertNotIn("diff_hunk", threads["THREAD_WAITING"]["comments"][0])
            self.assertIn("diff_hunk", threads["THREAD_OUTDATED"]["comments"][0])
            self.assertIn("includeDiff=false", completed.gh_log[1]["argv"])
            self.assertIn("includeDiff=true", completed.gh_log[2]["argv"])

    def test_snapshot_paginates_thread_headers_and_full_comment_history(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            repository, base_oid, head_oid = make_repository(Path(temporary))
            resolved = thread_header(
                "THREAD_RESOLVED",
                resolved=True,
                last_comment_id="COMMENT_0",
                last_body="Done.",
                last_author="reviewer",
            )
            unresolved = thread_header(
                "THREAD_1",
                resolved=False,
                last_comment_id="COMMENT_2",
                last_body="Second comment.",
                last_author="reviewer",
            )
            headers_page_one = pr_payload(base_oid, head_oid, [resolved])
            headers_page_one["data"]["repository"]["pullRequest"]["reviewThreads"]["pageInfo"] = {
                "hasNextPage": True,
                "endCursor": "THREAD_CURSOR",
            }
            headers_page_two = pr_payload(base_oid, head_oid, [unresolved])
            comments_page_one = comments_payload(
                [
                    {
                        "id": "COMMENT_1",
                        "body": "First comment.",
                        "createdAt": "2026-08-05T09:00:00Z",
                        "updatedAt": "2026-08-05T09:00:00Z",
                        "author": {"login": "reviewer"},
                    }
                ]
            )
            comments_page_one["data"]["node"]["comments"]["pageInfo"] = {
                "hasNextPage": True,
                "endCursor": "COMMENT_CURSOR",
            }
            comments_page_two = comments_payload(
                [
                    {
                        "id": "COMMENT_2",
                        "body": "Second comment.",
                        "createdAt": "2026-08-05T10:00:00Z",
                        "updatedAt": "2026-08-05T10:00:00Z",
                        "author": {"login": "reviewer"},
                    }
                ]
            )

            completed = self.invoke(
                repository,
                [
                    {"json": headers_page_one},
                    {"json": headers_page_two},
                    {"json": comments_page_one},
                    {"json": comments_page_two},
                ],
                "snapshot",
                "--repo",
                "octo/repo",
                "--pr",
                "7",
            )

            self.assertEqual(completed.returncode, 0, completed.stderr)
            payload = json.loads(completed.stdout)
            self.assertEqual(
                [comment["id"] for comment in payload["threads"][0]["comments"]],
                ["COMMENT_1", "COMMENT_2"],
            )
            self.assertIn("cursor=THREAD_CURSOR", completed.gh_log[1]["argv"])
            self.assertIn("cursor=COMMENT_CURSOR", completed.gh_log[3]["argv"])

    def test_snapshot_fails_when_local_head_does_not_match_the_pr(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            repository, base_oid, head_oid = make_repository(Path(temporary))
            (repository / "example.py").write_text("value = 3\n", encoding="utf-8")
            run("git", "commit", "-am", "local-only", cwd=repository)

            completed = self.invoke(
                repository,
                [{"json": pr_payload(base_oid, head_oid, [])}],
                "snapshot",
                "--repo",
                "octo/repo",
                "--pr",
                "7",
            )

            self.assertEqual(completed.returncode, 1)
            payload = json.loads(completed.stdout)
            self.assertEqual(payload["code"], "head_mismatch")
            self.assertEqual(payload["data"]["pr_head_oid"], head_oid)

    def test_snapshot_reports_exact_remediation_when_base_commit_is_missing(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            repository, _base_oid, head_oid = make_repository(Path(temporary))
            missing_base_oid = "0" * 40

            completed = self.invoke(
                repository,
                [{"json": pr_payload(missing_base_oid, head_oid, [])}],
                "snapshot",
                "--repo",
                "octo/repo",
                "--pr",
                "7",
            )

            self.assertEqual(completed.returncode, 1)
            payload = json.loads(completed.stdout)
            self.assertEqual(payload["code"], "base_commit_missing")
            self.assertEqual(payload["data"]["base_oid"], missing_base_oid)
            self.assertEqual(payload["data"]["remediation"], "git fetch --all --prune")


if __name__ == "__main__":
    unittest.main()
