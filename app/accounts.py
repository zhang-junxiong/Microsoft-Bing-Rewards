from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from .config import APP_DIR, DATA_DIR
from .logger import Logger


@dataclass
class Account:
    name: str
    profile_dir: str
    proxy: str = ""
    enabled: bool = True


def ordered_profiles(data_dir: Path, default_dir: str, extra_names: str,
                     accounts: list[Account]) -> dict[str, Path]:
    """Offer enabled accounts in file order, then the other configured directories."""
    by_name = {account.name: account for account in accounts}
    names = [account.name for account in accounts if account.enabled]
    extras = [name.strip() for name in extra_names.split(",") if name.strip()]
    names.extend(name for name in [*extras, "default"] if name not in by_name)
    names.extend(by_name)
    result = {}
    seen = set()
    for name in dict.fromkeys(names):
        if name in by_name:
            directory = data_dir / by_name[name].profile_dir
        elif name == "default":
            directory = data_dir / default_dir
        else:
            directory = data_dir / "profiles" / name
        path = directory.resolve()
        if path not in seen:
            result[name] = path
            seen.add(path)
    return result


def load_accounts(path: str = "accounts.json", logger: Logger | None = None,
                  *, enabled_only: bool = True) -> list[Account]:
    file = Path(path)
    if not file.is_absolute():
        preferred = DATA_DIR / file
        file = preferred if preferred.exists() or not (APP_DIR / file).exists() else APP_DIR / file
    if not file.exists():
        return []
    try:
        data = json.loads(file.read_text(encoding="utf-8"))
        accounts = []
        for item in data:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name") or "").strip()
            profile_dir = str(item.get("profile_dir") or "").strip()
            if not name or not profile_dir:
                continue
            accounts.append(
                Account(
                    name=name,
                    profile_dir=profile_dir,
                    proxy=str(item.get("proxy") or "").strip(),
                    enabled=item.get("enabled", True) is True,
                )
            )
        return [account for account in accounts if account.enabled or not enabled_only]
    except Exception as exc:
        if logger:
            logger.warn(f"读取 accounts.json 失败：{exc}")
        return []
