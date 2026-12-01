"""Mirror local git history to GitHub through the Git Data API.

`git push` needs github.com:443, which is blocked on some networks while
api.github.com stays reachable. This script replays every commit (blobs, trees,
commits, refs) over HTTPS so the repository ends up identical in content and
history, with the same messages and timestamps.

    set GITHUB_TOKEN=xxxxx
    python tools/sync_github.py --repo owner/name --tag v0.8.0

Only works when the target branch does not exist yet (an empty repository).
"""
from __future__ import annotations

import argparse
import base64
import getpass
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parents[1]
API = "https://api.github.com/repos/{repo}"
TIMEOUT = 60


def git(*args: str, binary: bool = False):
    result = subprocess.run(["git", *args], cwd=ROOT, capture_output=True)
    if result.returncode != 0:
        raise RuntimeError(result.stderr.decode("utf-8", "replace").strip())
    return result.stdout if binary else result.stdout.decode("utf-8", "replace")


class GitHub:
    def __init__(self, repo: str, token: str) -> None:
        self.repo = repo
        self.session = requests.Session()
        self.session.headers.update({
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "BingRewardsDesktop-sync",
        })
        self.blobs: dict[str, str] = {}

    def _url(self, path: str) -> str:
        return f"{API.format(repo=self.repo)}{path}"

    def post(self, path: str, payload: dict) -> dict:
        for attempt in range(4):
            response = self.session.post(self._url(path), json=payload, timeout=TIMEOUT)
            if response.status_code in (429, 500, 502, 503):
                time.sleep(2 * (attempt + 1))
                continue
            if response.status_code >= 400:
                raise RuntimeError(f"{path} 失败：HTTP {response.status_code} {response.text[:300]}")
            return response.json()
        raise RuntimeError(f"{path} 连续失败，已停止")

    def patch(self, path: str, payload: dict) -> dict:
        response = self.session.patch(self._url(path), json=payload, timeout=TIMEOUT)
        if response.status_code >= 400:
            raise RuntimeError(f"{path} 失败：HTTP {response.status_code} {response.text[:300]}")
        return response.json()

    def get(self, path: str) -> dict:
        response = self.session.get(self._url(path), timeout=TIMEOUT)
        if response.status_code in (404, 409):
            return {}
        if response.status_code >= 400:
            raise RuntimeError(f"{path} 失败：HTTP {response.status_code} {response.text[:300]}")
        return response.json()

    def upload_blob(self, sha: str) -> str:
        cached = self.blobs.get(sha)
        if cached:
            return cached
        content = git("cat-file", "blob", sha, binary=True)
        data = self.post("/git/blobs", {
            "content": base64.b64encode(content).decode("ascii"),
            "encoding": "base64",
        })
        self.blobs[sha] = data["sha"]
        return data["sha"]


def parse_tree(raw: bytes) -> list[dict]:
    entries = []
    for item in raw.split(b"\0"):
        if not item:
            continue
        meta, path = item.split(b"\t", 1)
        mode, kind, sha = meta.decode("ascii").split()
        if kind != "blob":
            raise RuntimeError(f"暂不支持非文件条目：{path.decode('utf-8', 'replace')}")
        entries.append({
            "path": path.decode("utf-8"),
            "mode": mode,
            "type": "blob",
            "sha": sha,
        })
    return entries


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", required=True, help="owner/name")
    parser.add_argument("--branch", default="main")
    parser.add_argument("--tag", default="", help="额外创建的轻量标签，例如 v0.8.0")
    parser.add_argument("--token", default="", help="默认读 GITHUB_TOKEN")
    parser.add_argument("--force", action="store_true",
                        help="分支已存在时强制覆盖（用本地历史替换远端）")
    args = parser.parse_args()

    token = args.token or os.environ.get("GITHUB_TOKEN", "")
    if not token:
        token = getpass.getpass("GitHub 令牌（输入不显示）：").strip()
    if not token:
        print("没有提供令牌", file=sys.stderr)
        return 1

    api = GitHub(args.repo, token)
    existing = api.get(f"/git/ref/heads/{args.branch}")
    if existing and not args.force:
        print(f"分支 {args.branch} 已存在。确认要用本地历史覆盖，请加 --force。")
        return 1

    commits = git("rev-list", "--reverse", args.branch).split()
    if not commits:
        print("本地没有提交")
        return 1
    print(f"共 {len(commits)} 个提交，开始同步…")

    parent = None
    for index, sha in enumerate(commits, 1):
        message = git("log", "-1", "--format=%B", sha).rstrip("\n")
        author_name = git("log", "-1", "--format=%an", sha).strip()
        author_email = git("log", "-1", "--format=%ae", sha).strip()
        author_date = git("log", "-1", "--format=%aI", sha).strip()
        entries = parse_tree(git("ls-tree", "-r", "-z", sha, binary=True))
        for entry in entries:
            entry["sha"] = api.upload_blob(entry["sha"])
        tree = api.post("/git/trees", {"tree": entries})
        commit = api.post("/git/commits", {
            "message": message,
            "tree": tree["sha"],
            "parents": [parent] if parent else [],
            "author": {"name": author_name, "email": author_email, "date": author_date},
            "committer": {"name": author_name, "email": author_email, "date": author_date},
        })
        parent = commit["sha"]
        subject = message.splitlines()[0] if message else ""
        print(f"[{index}/{len(commits)}] {parent[:8]} {subject}")

    if existing:
        api.patch(f"/git/refs/heads/{args.branch}", {"sha": parent, "force": True})
        print(f"已强制更新分支 {args.branch} -> {parent[:8]}")
    else:
        api.post("/git/refs", {"ref": f"refs/heads/{args.branch}", "sha": parent})
        print(f"已创建分支 {args.branch} -> {parent[:8]}")
    if args.tag:
        tag_ref = api.get(f"/git/ref/tags/{args.tag}")
        if tag_ref and args.force:
            api.patch(f"/git/refs/tags/{args.tag}", {"sha": parent, "force": True})
            print(f"已更新标签 {args.tag}")
        elif tag_ref:
            print(f"标签 {args.tag} 已存在，跳过")
        else:
            api.post("/git/refs", {"ref": f"refs/tags/{args.tag}", "sha": parent})
            print(f"已创建标签 {args.tag}")
    print("同步完成。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
