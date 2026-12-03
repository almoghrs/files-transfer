#!/usr/bin/env python3
from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
from typing import Any
from urllib.parse import urlparse


AGENT_PREFIX = "[agent]: "
SCHEMA_VERSION = 1
DEFAULT_MAX_THREAD_BYTES = 128 * 1024
DEFAULT_MAX_SNAPSHOT_BYTES = 512 * 1024

THREAD_HEADERS_QUERY = """\
query($owner: String!, $repo: String!, $number: Int!, $cursor: String) {
  viewer { login }
  repository(owner: $owner, name: $repo) {
    pullRequest(number: $number) {
      number url title state
      baseRefName baseRefOid headRefName headRefOid
      headRepository { nameWithOwner }
      reviewThreads(first: 100, after: $cursor) {
        pageInfo { hasNextPage endCursor }
        nodes {
          id isResolved isOutdated path line diffSide
          startLine startDiffSide originalLine originalStartLine
        }
      }
    }
  }
}
"""

THREAD_STATE_QUERY = """\
query($threadId: ID!, $cursor: String) {
  node(id: $threadId) {
    ... on PullRequestReviewThread {
      history: comments(first: 100, after: $cursor) {
        pageInfo { hasNextPage endCursor }
        nodes { id updatedAt }
      }
      latest: comments(last: 1) {
        nodes { id body createdAt updatedAt author { login } }
      }
    }
  }
}
"""

THREAD_COMMENTS_QUERY = """\
query($threadId: ID!, $cursor: String, $includeDiff: Boolean!) {
  node(id: $threadId) {
    ... on PullRequestReviewThread {
      comments(first: 100, after: $cursor) {
        pageInfo { hasNextPage endCursor }
        nodes {
          id body createdAt updatedAt author { login }
          diffHunk @include(if: $includeDiff)
        }
      }
    }
  }
}
"""

ADD_REPLY_MUTATION = """\
mutation($threadId: ID!, $body: String!) {
  addPullRequestReviewThreadReply(
    input: {pullRequestReviewThreadId: $threadId, body: $body}
  ) {
    comment { id body url }
  }
}
"""

RESOLVE_THREAD_MUTATION = """\
mutation($threadId: ID!) {
  resolveReviewThread(input: {threadId: $threadId}) {
    thread { id isResolved }
  }
}
"""


class CliError(RuntimeError):
    def __init__(self, code: str, message: str, data: dict[str, Any] | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.data = data or {}


def run(command: list[str], *, stdin: str | None = None) -> str:
    completed = subprocess.run(
        command,
        input=stdin,
        capture_output=True,
        text=True,
    )
    if completed.returncode != 0:
        raise CliError(
            "command_failed",
            f"command failed: {' '.join(command)}",
            {"exit_code": completed.returncode, "stderr": completed.stderr.strip()},
        )
    return completed.stdout.strip()


def run_json(command: list[str], *, stdin: str | None = None) -> dict[str, Any]:
    output = run(command, stdin=stdin)
    try:
        return json.loads(output)
    except json.JSONDecodeError as error:
        raise CliError(
            "invalid_json",
            f"command returned invalid JSON: {error}",
            {"command": command},
        ) from error


def graphql(query: str, variables: dict[str, str | int | bool | None]) -> dict[str, Any]:
    command = ["gh", "api", "graphql", "-F", "query=@-"]
    for name, value in variables.items():
        if value is None:
            continue
        rendered = str(value).lower() if isinstance(value, bool) else str(value)
        command.extend(["-F", f"{name}={rendered}"])
    payload = run_json(command, stdin=query)
    if payload.get("errors"):
        raise CliError("github_graphql_error", "GitHub GraphQL returned errors", {"errors": payload["errors"]})
    return payload


def parse_repo(value: str) -> tuple[str, str]:
    pieces = value.split("/")
    if len(pieces) != 2 or not all(pieces):
        raise CliError("invalid_repo", "--repo must be OWNER/REPO")
    return pieces[0], pieces[1]


def resolve_target(repo_value: str | None, number: int | None) -> tuple[str, str, int]:
    if (repo_value is None) != (number is None):
        raise CliError("incomplete_target", "provide both --repo and --pr, or neither")
    if repo_value is not None and number is not None:
        owner, repo = parse_repo(repo_value)
        return owner, repo, number
    current = run_json(["gh", "pr", "view", "--json", "number,url"])
    path = urlparse(current["url"]).path.strip("/").split("/")
    if len(path) != 4 or path[2] != "pull":
        raise CliError("invalid_pr_url", "gh pr view returned an unexpected pull-request URL")
    return path[0], path[1], int(current["number"])


def fetch_thread_headers(owner: str, repo: str, number: int) -> tuple[dict[str, Any], str, list[dict[str, Any]]]:
    cursor: str | None = None
    metadata: dict[str, Any] | None = None
    viewer_login: str | None = None
    threads: list[dict[str, Any]] = []
    while True:
        payload = graphql(
            THREAD_HEADERS_QUERY,
            {"owner": owner, "repo": repo, "number": number, "cursor": cursor},
        )
        viewer_login = payload["data"]["viewer"]["login"]
        pull_request = payload["data"]["repository"]["pullRequest"]
        if pull_request is None:
            raise CliError("pr_not_found", f"pull request not found: {owner}/{repo}#{number}")
        if metadata is None:
            metadata = {key: value for key, value in pull_request.items() if key != "reviewThreads"}
        connection = pull_request["reviewThreads"]
        threads.extend(connection.get("nodes") or [])
        page_info = connection["pageInfo"]
        if not page_info["hasNextPage"]:
            break
        cursor = page_info["endCursor"]
    assert metadata is not None and viewer_login is not None
    return metadata, viewer_login, threads


def fetch_thread_comments(thread_id: str, *, include_diff: bool) -> list[dict[str, Any]]:
    cursor: str | None = None
    comments: list[dict[str, Any]] = []
    while True:
        payload = graphql(
            THREAD_COMMENTS_QUERY,
            {"threadId": thread_id, "cursor": cursor, "includeDiff": include_diff},
        )
        node = payload["data"]["node"]
        if node is None:
            raise CliError("thread_not_found", f"review thread not found: {thread_id}")
        connection = node["comments"]
        comments.extend(connection.get("nodes") or [])
        page_info = connection["pageInfo"]
        if not page_info["hasNextPage"]:
            return comments
        cursor = page_info["endCursor"]


def fetch_thread_state(thread_id: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    cursor: str | None = None
    history: list[dict[str, Any]] = []
    latest: list[dict[str, Any]] = []
    while True:
        payload = graphql(THREAD_STATE_QUERY, {"threadId": thread_id, "cursor": cursor})
        node = payload["data"]["node"]
        if node is None:
            raise CliError("thread_not_found", f"review thread not found: {thread_id}")
        connection = node["history"]
        history.extend(connection.get("nodes") or [])
        latest = node["latest"].get("nodes") or []
        page_info = connection["pageInfo"]
        if not page_info["hasNextPage"]:
            return history, latest
        cursor = page_info["endCursor"]


def hydrate_thread_states(headers: list[dict[str, Any]]) -> None:
    for header in headers:
        if header["isResolved"]:
            continue
        history, latest = fetch_thread_state(header["id"])
        header["_comment_state"] = [
            {"id": comment["id"], "updated_at": comment.get("updatedAt")}
            for comment in history
        ]
        header["comments"] = {"nodes": latest}


def verify_local_git(base_oid: str, head_oid: str) -> dict[str, str]:
    root = run(["git", "rev-parse", "--show-toplevel"])
    local_head = run(["git", "rev-parse", "HEAD"])
    if local_head != head_oid:
        raise CliError(
            "head_mismatch",
            "local HEAD does not match the pull-request head",
            {"local_head_oid": local_head, "pr_head_oid": head_oid},
        )
    try:
        run(["git", "cat-file", "-e", f"{base_oid}^{{commit}}"])
    except CliError as error:
        raise CliError(
            "base_commit_missing",
            "pull-request base commit is not available locally",
            {"base_oid": base_oid, "remediation": "git fetch --all --prune"},
        ) from error
    return {"root": root, "head_oid": local_head, "diff_range": f"{base_oid}...{head_oid}"}


def load_open_pr(
    repo_value: str | None,
    number_value: int | None,
) -> tuple[str, str, int, dict[str, Any], str, list[dict[str, Any]], dict[str, str]]:
    owner, repo, number = resolve_target(repo_value, number_value)
    metadata, viewer_login, headers = fetch_thread_headers(owner, repo, number)
    if metadata["state"] != "OPEN":
        raise CliError("pr_not_open", "pull request is not open", {"state": metadata["state"]})
    git = verify_local_git(metadata["baseRefOid"], metadata["headRefOid"])
    return owner, repo, number, metadata, viewer_login, headers, git


def normalize_comment(comment: dict[str, Any], *, viewer_login: str, user_login: str) -> dict[str, Any]:
    author = (comment.get("author") or {}).get("login")
    body = comment.get("body") or ""
    is_agent = author == viewer_login and body.startswith(AGENT_PREFIX)
    normalized = {
        "id": comment["id"],
        "author": author,
        "is_agent": is_agent,
        "is_user": author == user_login and not is_agent,
        "body": body,
        "created_at": comment.get("createdAt"),
        "updated_at": comment.get("updatedAt"),
    }
    if "diffHunk" in comment and comment["diffHunk"] is not None:
        normalized["diff_hunk"] = comment["diffHunk"]
    return normalized


def feedback_snapshot_id(threads: list[dict[str, Any]]) -> str:
    guard = [
        {
            "id": thread["id"],
            "comment_state": thread.get("_comment_state")
            or [
                {"id": comment["id"], "updated_at": comment.get("updated_at")}
                for comment in thread.get("comments", [])
            ],
        }
        for thread in sorted(threads, key=lambda item: item["id"])
    ]
    encoded = json.dumps(guard, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def header_last_comment(header: dict[str, Any]) -> dict[str, Any] | None:
    comments = header.get("comments", {}).get("nodes") or []
    return comments[-1] if comments else None


def feedback_guard(headers: list[dict[str, Any]]) -> list[dict[str, Any]]:
    guard: list[dict[str, Any]] = []
    for header in headers:
        if header["isResolved"]:
            continue
        last_comment = header_last_comment(header)
        guard.append(
            {
                "id": header["id"],
                "last_comment_id": (last_comment or {}).get("id"),
                "_comment_state": header.get("_comment_state", []),
            }
        )
    return guard


def serialized_bytes(value: Any) -> int:
    return len(json.dumps(value, sort_keys=True, separators=(",", ":")).encode("utf-8"))


def snapshot(arguments: argparse.Namespace) -> dict[str, Any]:
    owner, repo, number, metadata, viewer_login, headers, git = load_open_pr(arguments.repo, arguments.pr)
    user_login = arguments.user or viewer_login
    normalized_threads: list[dict[str, Any]] = []
    for header in headers:
        if header["isResolved"]:
            continue
        include_diff = bool(header["isOutdated"] or header["line"] is None)
        comments = [
            normalize_comment(comment, viewer_login=viewer_login, user_login=user_login)
            for comment in fetch_thread_comments(header["id"], include_diff=include_diff)
        ]
        last_comment_id = comments[-1]["id"] if comments else None
        state = "waiting" if comments and comments[-1]["is_agent"] else "pending"
        normalized_thread = {
            "id": header["id"],
            "state": state,
            "is_outdated": header["isOutdated"],
            "path": header["path"],
            "line": header["line"],
            "diff_side": header["diffSide"],
            "start_line": header["startLine"],
            "start_diff_side": header["startDiffSide"],
            "original_line": header["originalLine"],
            "original_start_line": header["originalStartLine"],
            "last_comment_id": last_comment_id,
            "comments": comments,
        }
        observed_bytes = serialized_bytes(normalized_thread)
        if observed_bytes > arguments.max_thread_bytes:
            raise CliError(
                "content_limit_exceeded",
                "review thread exceeds the configured content limit",
                {
                    "thread_id": header["id"],
                    "observed_bytes": observed_bytes,
                    "max_thread_bytes": arguments.max_thread_bytes,
                },
            )
        normalized_threads.append(normalized_thread)
    normalized_threads.sort(key=lambda item: (item["path"] or "", item["line"] or -1, item["id"]))
    pending = sum(thread["state"] == "pending" for thread in normalized_threads)
    waiting = len(normalized_threads) - pending
    pull_request = {
        "owner": owner,
        "repo": repo,
        "number": metadata["number"],
        "url": metadata["url"],
        "title": metadata["title"],
        "base_ref": metadata["baseRefName"],
        "base_oid": metadata["baseRefOid"],
        "head_ref": metadata["headRefName"],
        "head_oid": metadata["headRefOid"],
        "head_repository": (metadata.get("headRepository") or {}).get("nameWithOwner"),
    }
    payload = {
        "schema_version": SCHEMA_VERSION,
        "command": "snapshot",
        "snapshot_id": feedback_snapshot_id(normalized_threads),
        "viewer_login": viewer_login,
        "user_login": user_login,
        "pull_request": pull_request,
        "git": git,
        "summary": {"pending": pending, "waiting": waiting, "unresolved": len(normalized_threads)},
        "threads": normalized_threads,
    }
    observed_bytes = serialized_bytes(payload)
    if observed_bytes > arguments.max_snapshot_bytes:
        raise CliError(
            "content_limit_exceeded",
            "snapshot exceeds the configured content limit",
            {
                "observed_bytes": observed_bytes,
                "max_snapshot_bytes": arguments.max_snapshot_bytes,
            },
        )
    return payload


def load_plan(path: str) -> dict[str, Any]:
    try:
        with open(path, encoding="utf-8") as plan_file:
            plan = json.load(plan_file)
    except (OSError, json.JSONDecodeError) as error:
        raise CliError("invalid_plan", f"cannot read action plan: {error}") from error
    if plan.get("schema_version") != SCHEMA_VERSION:
        raise CliError("invalid_plan", "unsupported action-plan schema_version")
    if not isinstance(plan.get("snapshot_id"), str) or not isinstance(plan.get("actions"), list):
        raise CliError("invalid_plan", "action plan requires snapshot_id and actions")
    return plan


def prefixed_reply(body: Any) -> str:
    if not isinstance(body, str):
        raise CliError("invalid_plan", "reply action requires a string body")
    normalized = body
    prefix_token = AGENT_PREFIX.rstrip()
    while normalized.startswith(prefix_token):
        normalized = normalized[len(prefix_token):]
        if normalized.startswith(" "):
            normalized = normalized[1:]
    if not normalized.strip():
        raise CliError("invalid_plan", "reply body cannot be empty")
    return f"{AGENT_PREFIX}{normalized}"


def validate_actions(
    plan: dict[str, Any],
    headers: list[dict[str, Any]],
    viewer_login: str,
) -> list[dict[str, Any]]:
    unresolved = {header["id"]: header for header in headers if not header["isResolved"]}
    validated: list[dict[str, Any]] = []
    seen: set[str] = set()
    for index, raw_action in enumerate(plan["actions"]):
        if not isinstance(raw_action, dict):
            raise CliError("invalid_plan", "each action must be an object", {"action_index": index})
        thread_id = raw_action.get("thread_id")
        action = raw_action.get("action")
        if action not in {"reply", "resolve"} or not isinstance(thread_id, str):
            raise CliError("invalid_plan", "actions must be reply or resolve with a thread_id", {"action_index": index})
        if thread_id in seen:
            raise CliError("invalid_plan", "a thread may appear only once per plan", {"thread_id": thread_id})
        seen.add(thread_id)
        header = unresolved.get(thread_id)
        if header is None:
            raise CliError("stale_plan", "target thread is no longer unresolved", {"thread_id": thread_id})
        last_comment = header_last_comment(header)
        last_comment_id = last_comment["id"] if last_comment else None
        if raw_action.get("expected_last_comment_id") != last_comment_id:
            raise CliError(
                "stale_plan",
                "target thread received new feedback",
                {"thread_id": thread_id, "last_comment_id": last_comment_id},
            )
        last_author = ((last_comment or {}).get("author") or {}).get("login")
        last_body = (last_comment or {}).get("body") or ""
        if last_author == viewer_login and last_body.startswith(AGENT_PREFIX):
            raise CliError("stale_plan", "target thread is waiting after an agent reply", {"thread_id": thread_id})
        validated_action = {
            "action": action,
            "thread_id": thread_id,
            "expected_last_comment_id": last_comment_id,
        }
        if action == "reply":
            validated_action["body"] = prefixed_reply(raw_action.get("body"))
        elif "body" in raw_action:
            raise CliError("invalid_plan", "resolve action cannot include a body", {"thread_id": thread_id})
        validated.append(validated_action)
    return validated


def apply_plan(arguments: argparse.Namespace) -> dict[str, Any]:
    plan = load_plan(arguments.plan)
    _, _, _, _, viewer_login, headers, _ = load_open_pr(arguments.repo, arguments.pr)
    hydrate_thread_states(headers)
    current_snapshot_id = feedback_snapshot_id(feedback_guard(headers))
    if current_snapshot_id != plan["snapshot_id"]:
        raise CliError(
            "stale_plan",
            "review-thread state changed after the snapshot",
            {"expected_snapshot_id": plan["snapshot_id"], "current_snapshot_id": current_snapshot_id},
        )
    actions = validate_actions(plan, headers, viewer_login)
    results: list[dict[str, Any]] = []
    for action in actions:
        if action["action"] == "reply":
            payload = graphql(
                ADD_REPLY_MUTATION,
                {"threadId": action["thread_id"], "body": action["body"]},
            )
            comment = payload["data"]["addPullRequestReviewThreadReply"]["comment"]
            results.append(
                {
                    "thread_id": action["thread_id"],
                    "action": "reply",
                    "comment_id": comment["id"],
                    "url": comment.get("url"),
                }
            )
        else:
            payload = graphql(RESOLVE_THREAD_MUTATION, {"threadId": action["thread_id"]})
            thread = payload["data"]["resolveReviewThread"]["thread"]
            results.append(
                {
                    "thread_id": action["thread_id"],
                    "action": "resolve",
                    "is_resolved": thread["isResolved"],
                }
            )
    return {
        "schema_version": SCHEMA_VERSION,
        "command": "apply",
        "snapshot_id": plan["snapshot_id"],
        "results": results,
    }


def status(arguments: argparse.Namespace) -> dict[str, Any]:
    _, _, _, _, viewer_login, headers, _ = load_open_pr(arguments.repo, arguments.pr)
    hydrate_thread_states(headers)
    pending_threads: list[str] = []
    waiting_threads: list[str] = []
    for header in headers:
        if header["isResolved"]:
            continue
        last_comment = header_last_comment(header)
        author = ((last_comment or {}).get("author") or {}).get("login")
        body = (last_comment or {}).get("body") or ""
        if author == viewer_login and body.startswith(AGENT_PREFIX):
            waiting_threads.append(header["id"])
        else:
            pending_threads.append(header["id"])
    pending_threads.sort()
    waiting_threads.sort()
    return {
        "schema_version": SCHEMA_VERSION,
        "command": "status",
        "summary": {
            "pending": len(pending_threads),
            "waiting": len(waiting_threads),
            "unresolved": len(pending_threads) + len(waiting_threads),
        },
        "pending_threads": pending_threads,
        "waiting_threads": waiting_threads,
        "_exit_code": 2 if pending_threads else 0,
    }


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(description="Deterministic GitHub PR review-thread loop")
    subparsers = result.add_subparsers(dest="command", required=True)
    snapshot_parser = subparsers.add_parser("snapshot")
    snapshot_parser.add_argument("--repo")
    snapshot_parser.add_argument("--pr", type=int)
    snapshot_parser.add_argument("--user")
    snapshot_parser.add_argument("--max-thread-bytes", type=int, default=DEFAULT_MAX_THREAD_BYTES)
    snapshot_parser.add_argument("--max-snapshot-bytes", type=int, default=DEFAULT_MAX_SNAPSHOT_BYTES)
    snapshot_parser.set_defaults(handler=snapshot)
    apply_parser = subparsers.add_parser("apply")
    apply_parser.add_argument("--repo")
    apply_parser.add_argument("--pr", type=int)
    apply_parser.add_argument("--plan", required=True)
    apply_parser.set_defaults(handler=apply_plan)
    status_parser = subparsers.add_parser("status")
    status_parser.add_argument("--repo")
    status_parser.add_argument("--pr", type=int)
    status_parser.set_defaults(handler=status)
    return result


def emit(payload: dict[str, Any]) -> None:
    print(json.dumps(payload, sort_keys=True, separators=(",", ":")))


def main() -> int:
    try:
        arguments = parser().parse_args()
        payload = arguments.handler(arguments)
        exit_code = payload.pop("_exit_code", 0)
        emit(payload)
        return exit_code
    except CliError as error:
        emit(
            {
                "schema_version": SCHEMA_VERSION,
                "ok": False,
                "code": error.code,
                "message": error.message,
                "data": error.data,
            }
        )
        return 1


if __name__ == "__main__":
    sys.exit(main())
