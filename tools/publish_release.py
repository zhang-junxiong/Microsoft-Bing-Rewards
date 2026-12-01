"""Create a Gitee or GitHub release and upload the update zip in one command.

    set GITEE_TOKEN=xxxxx        # Gitee: 设置 → 私人令牌, scope `projects`
    set GITHUB_TOKEN=xxxxx       # GitHub: classic token with `repo`, or fine-grained Contents: RW
    python tools/publish_release.py --tag v0.8.0 --file dist/BingRewardsDesktop-0.8.0.zip

    python tools/publish_release.py --provider github --repo user/repo --tag v0.8.0 --file ...

The token is read from the environment (preferred) or --token, and is never
written to disk.
"""
from __future__ import annotations

import argparse
import getpass
import json
import os
import sys
from pathlib import Path

import requests

GITEE_API = "https://gitee.com/api/v5/repos/{repo}"
GITHUB_API = "https://api.github.com/repos/{repo}"
TIMEOUT = 60


def die(message: str) -> None:
    print(f"失败：{message}", file=sys.stderr)
    raise SystemExit(1)


def gitee_find(repo: str, tag: str, token: str) -> dict | None:
    response = requests.get(f"{GITEE_API.format(repo=repo)}/releases/tags/{tag}",
                            params={"access_token": token}, timeout=TIMEOUT)
    if response.status_code == 404:
        return None
    response.raise_for_status()
    return response.json()


def gitee_create(repo: str, tag: str, name: str, body: str, token: str) -> dict:
    response = requests.post(
        f"{GITEE_API.format(repo=repo)}/releases",
        data={"access_token": token, "tag_name": tag, "name": name, "body": body,
              "target_commitish": "main"},
        timeout=TIMEOUT,
    )
    if response.status_code >= 400:
        die(f"创建 Release 失败：HTTP {response.status_code} {response.text[:200]}")
    return response.json()


def gitee_upload(repo: str, release_id: int, path: Path, token: str) -> dict:
    with path.open("rb") as stream:
        response = requests.post(
            f"{GITEE_API.format(repo=repo)}/releases/{release_id}/attach_files",
            data={"access_token": token},
            files={"file": (path.name, stream, "application/zip")},
            timeout=(30, 1800),
        )
    if response.status_code >= 400:
        die(f"上传附件失败：HTTP {response.status_code} {response.text[:200]}")
    return response.json()


def github_headers(token: str) -> dict:
    return {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }


def github_find(repo: str, tag: str, token: str) -> dict | None:
    response = requests.get(f"{GITHUB_API.format(repo=repo)}/releases/tags/{tag}",
                            headers=github_headers(token), timeout=TIMEOUT)
    if response.status_code == 404:
        return None
    if response.status_code >= 400:
        die(f"查询 Release 失败：HTTP {response.status_code} {response.text[:200]}")
    return response.json()


def github_create(repo: str, tag: str, name: str, body: str, token: str) -> dict:
    response = requests.post(
        f"{GITHUB_API.format(repo=repo)}/releases",
        headers=github_headers(token),
        data=json.dumps({"tag_name": tag, "name": name, "body": body,
                         "draft": False, "prerelease": False}),
        timeout=TIMEOUT,
    )
    if response.status_code >= 400:
        die(f"创建 Release 失败：HTTP {response.status_code} {response.text[:200]}")
    return response.json()


def github_upload(repo: str, release_id: int, path: Path, token: str) -> dict:
    headers = github_headers(token)
    headers["Content-Type"] = "application/zip"
    headers["Content-Length"] = str(path.stat().st_size)
    with path.open("rb") as stream:
        response = requests.post(
            f"https://uploads.github.com/repos/{repo}/releases/{release_id}/assets",
            params={"name": path.name}, headers=headers, data=stream,
            timeout=(30, 1800),
        )
    if response.status_code >= 400:
        die(f"上传附件失败：HTTP {response.status_code} {response.text[:200]}")
    return response.json()


def github_delete_asset(repo: str, asset_id: int, token: str) -> None:
    requests.delete(f"{GITHUB_API.format(repo=repo)}/releases/assets/{asset_id}",
                    headers=github_headers(token), timeout=TIMEOUT)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--provider", choices=("gitee", "github"), default="gitee")
    parser.add_argument("--repo", default="zjx021109/microsoft-bing-rewards")
    parser.add_argument("--tag", required=True)
    parser.add_argument("--name", default="", help="Release 标题，默认与 tag 相同")
    parser.add_argument("--notes", default="", help="更新说明")
    parser.add_argument("--notes-file", default="", help="从文件读取更新说明")
    parser.add_argument("--file", required=True, help="要上传的 zip")
    parser.add_argument("--token", default="", help="私人令牌；默认读环境变量")
    parser.add_argument("--replace", action="store_true", help="同名附件已存在时先删除")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    archive = Path(args.file).resolve()
    if not archive.is_file():
        die(f"找不到文件：{archive}")
    if archive.suffix.lower() != ".zip":
        die("只支持 zip 附件")
    notes = args.notes
    if args.notes_file:
        notes = Path(args.notes_file).read_text(encoding="utf-8")
    size_mb = archive.stat().st_size / 1048576
    print(f"平台：{args.provider}\n仓库：{args.repo}\n标签：{args.tag}"
          f"\n附件：{archive.name}（{size_mb:.1f} MB）")

    env_name = "GITHUB_TOKEN" if args.provider == "github" else "GITEE_TOKEN"
    token = args.token or os.environ.get(env_name, "")
    if not token and not args.dry_run:
        token = getpass.getpass("私人令牌（输入不显示）：").strip()
    if args.dry_run:
        print("dry-run：参数与文件检查通过，未发起请求")
        return 0
    if not token:
        die(f"没有提供令牌（环境变量 {env_name}）")

    if args.provider == "github":
        release = github_find(args.repo, args.tag, token)
        if release is None:
            release = github_create(args.repo, args.tag, args.name or args.tag, notes, token)
            print(f"已创建 Release：{release.get('html_url') or args.tag}")
        else:
            print(f"Release 已存在，直接复用：{release.get('html_url') or args.tag}")
        existing = release.get("assets") or []
        for asset in existing:
            if asset.get("name") == archive.name:
                if not args.replace:
                    print(f"附件已存在，跳过上传：{asset.get('browser_download_url')}")
                    return 0
                github_delete_asset(args.repo, int(asset["id"]), token)
        uploaded = github_upload(args.repo, int(release["id"]), archive, token)
    else:
        release = gitee_find(args.repo, args.tag, token)
        if release is None:
            release = gitee_create(args.repo, args.tag, args.name or args.tag, notes, token)
            print(f"已创建 Release：{release.get('html_url') or args.tag}")
        else:
            print(f"Release 已存在，直接复用：{release.get('html_url') or args.tag}")
        existing = release.get("assets") or []
        for asset in existing:
            if asset.get("name") == archive.name:
                if not args.replace:
                    print(f"附件已存在，跳过上传：{asset.get('browser_download_url')}")
                    return 0
                requests.delete(
                    f"{GITEE_API.format(repo=args.repo)}/releases/{release['id']}"
                    f"/attach_files/{asset['id']}",
                    params={"access_token": token}, timeout=TIMEOUT,
                )
        uploaded = gitee_upload(args.repo, int(release["id"]), archive, token)

    print(f"已上传：{uploaded.get('browser_download_url')}")
    print("完成。软件「关于 → 更新 → 检查更新」即可看到该版本。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
