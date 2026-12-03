---
name: gh-pr-loop
description: Run a deterministic advisory GitHub pull-request review-thread loop. Use when the user asks to work through, address, or loop over unresolved review comments on an open PR, including follow-up questions.
---

# GitHub PR loop

Treat every comment as advice. Judge it against the code, tests, specification, full thread, and local `base...head` diff. Fix it when right; otherwise reply and explain. If the authenticated user repeats the same requested action after an `[agent]:` explanation, obey it.

Operate only on existing review threads of an open PR: never create top-level comments. A fix changes code, runs checks, commits once per feedback batch, and pushes normally (never amend or force-push); then resolve the settled thread or reply in that same thread. A reply stays in that thread and is prefixed `[agent]: `. Do not make GitHub writes after verification or push failure.

Preserve work first: stash tracked, staged, and untracked files with `--include-untracked` and a unique `gh-pr-loop:<run-id>` message; leave ignored files alone; restore the exact stash at the end, retaining it on conflict. Snapshot once, inspect every pending thread and the full local diff, handle all pending threads, apply one batch, then check status. If pending remains, repeat from snapshot; waiting-only is complete. Never poll.

| Command | Complete behavior |
|---|---|
| `python3 <skill-dir>/scripts/pr_loop.py snapshot [--repo OWNER/REPO --pr NUMBER] [--user LOGIN] [--max-thread-bytes N] [--max-snapshot-bytes N]` | Resolve the PR from the current branch unless selectors are supplied; require it to be open, local `HEAD` to equal the PR head, and the base commit to exist. Fetch thread metadata first, then full histories only for unresolved threads. Include current/original anchors and diff hunks only for outdated or unanchored threads. Classify unresolved threads as `pending` or `waiting` (latest authenticated `[agent]:` reply). Emit JSON with `snapshot_id`, full unresolved threads, PR metadata, and local `base...head` diff range. Default limits are 128 KiB/thread and 512 KiB/snapshot; fail rather than truncate, or override explicitly. |
| `python3 <skill-dir>/scripts/pr_loop.py apply --plan PLAN.json [--repo OWNER/REPO --pr NUMBER]` | Read a version-1 plan containing unique `reply`/`resolve` actions with `thread_id` and `expected_last_comment_id` (reply also has `body`). Before any GitHub write, require the PR/local-head checks and exact snapshot state; detect added/resolved threads, new comments, and edits anywhere in a thread. Reject the whole batch if stale. Reply only inside the existing thread, normalize duplicate leading markers, and prepend exactly `[agent]: `; resolve only the existing thread. On stale/interrupted work, take a fresh snapshot. |
| `python3 <skill-dir>/scripts/pr_loop.py status [--repo OWNER/REPO --pr NUMBER]` | Recheck the open PR and local head, then emit only summary counts and unresolved thread IDs grouped as `pending` or `waiting`. Exit `0` when no pending threads remain, `2` when pending threads remain, and `1` on operational error. |
