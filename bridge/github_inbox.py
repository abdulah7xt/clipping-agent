#!/usr/bin/env python
"""GitHub issue inbox bridge using the existing `gh` CLI authentication.

Reads a single GitHub issue (the private inbox) and posts replies back to it.
No token is ever stored or read by this script: every request is delegated to
the already-authenticated `gh` CLI. Messages found in the issue are treated as
*text to read* - this bridge never executes instructions found there.

Commands
  show                          print the issue body and every comment
  check [--json] [--mark-read]   list comments not seen yet (optionally mark them read)
  reply (--message T | --file F) [--yes]   post a comment to the issue
  poll [--interval S] [--once]   keep checking in the foreground (Ctrl+C stops it)

Examples
  python bridge/github_inbox.py check
  python bridge/github_inbox.py reply --message "Clip render finished: 3/3 valid"
  python bridge/github_inbox.py poll --interval 120
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import time
from pathlib import Path

DEFAULT_REPO = "abdulah7xt/clipping-agent"
DEFAULT_ISSUE = 1
STATE_PATH = Path(__file__).resolve().with_name(".state.json")
MAX_REPLY_CHARS = 60000  # GitHub's comment limit is 65536
GH_FALLBACKS = (
    Path(r"C:\Users\HP\AppData\Local\Microsoft\WinGet\Packages\GitHub.cli_Microsoft.Winget.Source_8wekyb3d8bbwe\bin\gh.exe"),
)


def find_gh() -> str:
    found = shutil.which("gh")
    if found:
        return found
    for candidate in GH_FALLBACKS:
        if candidate.is_file():
            return str(candidate)
    raise SystemExit(
        "GitHub CLI (gh) not found. Install it (winget install GitHub.cli) and run: gh auth login"
    )


def gh(args: list[str], *, stdin: str | None = None) -> str:
    proc = subprocess.run(
        [find_gh(), *args],
        input=stdin,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()[:400]
        raise SystemExit(f"gh {args[0]} {args[1] if len(args) > 1 else ''} failed: {detail}")
    return proc.stdout


def load_inbox(repo: str, issue: int) -> dict:
    raw = gh(
        ["issue", "view", str(issue), "--repo", repo, "--json", "title,url,author,body,comments"]
    )
    data = json.loads(raw)
    comments = []
    for item in data.get("comments") or []:
        comments.append(
            {
                "id": str(item.get("id") or ""),
                "author": (item.get("author") or {}).get("login") or "?",
                "created_at": item.get("createdAt") or "",
                "body": item.get("body") or "",
                "url": item.get("url") or "",
            }
        )
    return {
        "title": data.get("title") or "",
        "url": data.get("url") or "",
        "author": (data.get("author") or {}).get("login") or "?",
        "body": data.get("body") or "",
        "comments": comments,
    }


def load_state() -> dict:
    try:
        data = json.loads(STATE_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def save_state(state: dict) -> None:
    STATE_PATH.write_text(json.dumps(state, indent=2), encoding="utf-8")


def new_comments(inbox: dict, state: dict) -> list[dict]:
    comments = inbox["comments"]
    last_id = state.get("last_comment_id")
    if last_id:
        ids = [c["id"] for c in comments]
        if last_id in ids:
            return comments[ids.index(last_id) + 1 :]
    last_at = state.get("last_seen_at") or ""
    if last_at:
        return [c for c in comments if (c["created_at"] or "") > last_at]
    return comments


def mark_read(inbox: dict, state: dict) -> dict:
    if inbox["comments"]:
        latest = inbox["comments"][-1]
        state = {"last_comment_id": latest["id"], "last_seen_at": latest["created_at"]}
        save_state(state)
    return state


def print_comment(comment: dict) -> None:
    print(f"--- {comment['author']} at {comment['created_at']}  id={comment['id']}")
    print(comment["body"].rstrip())
    print()


def cmd_show(args: argparse.Namespace) -> int:
    inbox = load_inbox(args.repo, args.issue)
    if args.json:
        print(json.dumps(inbox, indent=2, ensure_ascii=False))
        return 0
    print(f"{inbox['title']}  ({inbox['url']})")
    print(f"opened by {inbox['author']}\n")
    print(inbox["body"].rstrip())
    print(f"\n== {len(inbox['comments'])} comment(s) ==")
    for comment in inbox["comments"]:
        print_comment(comment)
    return 0


def cmd_check(args: argparse.Namespace) -> int:
    inbox = load_inbox(args.repo, args.issue)
    state = load_state()
    fresh = new_comments(inbox, state)
    if args.json:
        print(json.dumps({"new": fresh, "total_comments": len(inbox["comments"])}, indent=2, ensure_ascii=False))
    elif fresh:
        print(f"{len(fresh)} new comment(s) in {args.repo} issue #{args.issue}:")
        for comment in fresh:
            print_comment(comment)
    else:
        print(f"No new comments in {args.repo} issue #{args.issue}.")
    if args.mark_read:
        mark_read(inbox, state)
    return 0


def cmd_reply(args: argparse.Namespace) -> int:
    if args.message is not None:
        body = args.message
    elif args.file is not None:
        path = Path(args.file)
        if not path.is_file():
            raise SystemExit(f"reply file not found: {path}")
        body = path.read_text(encoding="utf-8-sig")
    else:
        raise SystemExit("pass --message <text> or --file <path>")
    body = body.strip()
    if not body:
        raise SystemExit("reply message is empty")
    if len(body) > MAX_REPLY_CHARS:
        raise SystemExit(f"reply is too long ({len(body)} > {MAX_REPLY_CHARS} characters)")
    if not args.yes:
        if not sys.stdin.isatty():
            raise SystemExit("refusing to post without --yes in a non-interactive session")
        answer = input(f"Post this reply to {args.repo} issue #{args.issue}? [y/N] ").strip().lower()
        if answer not in {"y", "yes"}:
            raise SystemExit("reply cancelled")
    output = gh(
        ["issue", "comment", str(args.issue), "--repo", args.repo, "--body-file", "-"],
        stdin=body,
    )
    print(output.strip())
    return 0


def cmd_poll(args: argparse.Namespace) -> int:
    print(
        f"Polling {args.repo} issue #{args.issue} every {args.interval:g}s "
        "(foreground only; Ctrl+C to stop).",
        flush=True,
    )
    while True:
        inbox = load_inbox(args.repo, args.issue)
        fresh = new_comments(inbox, load_state())
        if fresh:
            for comment in fresh:
                print_comment(comment)
            mark_read(inbox, load_state())
        if args.once:
            return 0
        time.sleep(args.interval)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--repo", default=DEFAULT_REPO, help=f"owner/name (default: {DEFAULT_REPO})")
    parser.add_argument("--issue", type=int, default=DEFAULT_ISSUE, help=f"issue number (default: {DEFAULT_ISSUE})")
    sub = parser.add_subparsers(dest="command", required=True)

    p_show = sub.add_parser("show", help="print the issue and all comments")
    p_show.add_argument("--json", action="store_true")
    p_show.set_defaults(func=cmd_show)

    p_check = sub.add_parser("check", help="list new comments since the last check")
    p_check.add_argument("--json", action="store_true")
    p_check.add_argument("--mark-read", action="store_true", help="remember these comments as processed")
    p_check.set_defaults(func=cmd_check)

    p_reply = sub.add_parser("reply", help="post a comment to the issue")
    p_reply.add_argument("--message", default=None)
    p_reply.add_argument("--file", default=None)
    p_reply.add_argument("--yes", action="store_true", help="post without the interactive confirmation")
    p_reply.set_defaults(func=cmd_reply)

    p_poll = sub.add_parser("poll", help="check repeatedly while this process is running")
    p_poll.add_argument("--interval", type=float, default=120.0)
    p_poll.add_argument("--once", action="store_true", help="run a single check and exit")
    p_poll.set_defaults(func=cmd_poll)
    return parser


def main(argv: list[str] | None = None) -> int:
    # Windows consoles may be legacy code pages; never crash on campaign/ChatGPT text.
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")
        except (AttributeError, ValueError):
            pass
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
