"""Package a built folder into a Gitee release zip plus an update manifest.

Usage (after build.bat produced dist/BingRewardsDesktop):

    python tools/make_update.py --repo yourname/BingRewardsDesktop
    python tools/make_update.py --repo yourname/BingRewardsDesktop --notes "修复积分读取"

Outputs, in dist/:
    BingRewardsDesktop-<version>.zip   上传到 Gitee Release 的附件
    latest.json                        更新清单（可选，填到设置里的「更新清单地址」）
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app import __version__  # noqa: E402

NAME = "BingRewardsDesktop"


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def make_zip(source: Path, destination: Path) -> Path:
    if not (source / f"{NAME}.exe").is_file():
        raise SystemExit(f"缺少 {source / (NAME + '.exe')}，请先运行 build.bat")
    with zipfile.ZipFile(destination, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as bundle:
        for path in sorted(source.rglob("*")):
            if path.is_dir():
                continue
            relative = path.relative_to(source.parent)
            bundle.write(path, relative.as_posix())
    return destination


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", required=True, help="Gitee 仓库，格式 用户名/仓库名")
    parser.add_argument("--tag", default=f"v{__version__}", help="Release 标签，默认 v<版本>")
    parser.add_argument("--source", default=str(ROOT / "dist" / NAME),
                        help="打包目录，默认 dist/BingRewardsDesktop")
    parser.add_argument("--notes", default="", help="更新说明，写入 latest.json")
    parser.add_argument("--no-manifest", action="store_true", help="只生成 zip")
    args = parser.parse_args()

    source = Path(args.source).resolve()
    destination = ROOT / "dist"
    destination.mkdir(exist_ok=True)
    archive = destination / f"{NAME}-{__version__}.zip"
    if archive.exists():
        archive.unlink()
    make_zip(source, archive)

    digest = sha256(archive)
    size = archive.stat().st_size
    print(f"已生成：{archive}（{size / 1048576:.1f} MB）")
    print(f"SHA-256：{digest}")
    print(f"上传到 Release {args.tag}，文件名保持 {archive.name}")

    if not args.no_manifest:
        repo = args.repo.strip().strip("/")
        url = (f"https://gitee.com/{repo}/releases/download/{args.tag}/{archive.name}")
        manifest = {
            "version": __version__,
            "tag": args.tag,
            "notes": args.notes or f"v{__version__}",
            "url": url,
            "name": archive.name,
            "sha256": digest,
            "size": size,
            "page_url": f"https://gitee.com/{repo}/releases/tag/{args.tag}",
        }
        target = destination / "latest.json"
        target.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"已生成清单：{target}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
