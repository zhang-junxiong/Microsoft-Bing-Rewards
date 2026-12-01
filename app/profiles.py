"""Stable identity for a local browser data directory."""
from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Collection
from uuid import uuid4

from .config import DATA_DIR


def profile_path(directory: str | Path) -> Path:
    path = Path(directory) if directory else Path("browser-profile")
    return (DATA_DIR / path).resolve()


def profile_key(directory: str | Path) -> str:
    identity = os.path.normcase(str(profile_path(directory)))
    return hashlib.sha256(identity.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class AccountIdentity:
    display_name: str = ""
    email: str = ""


@dataclass(frozen=True)
class AccountChoice:
    identity: AccountIdentity
    current_label: str
    labels: tuple[str, ...]
    suggested: str
    fixed: bool


ChooseAccount = Callable[[Path, AccountChoice], str | None]
LEGACY_LABEL = "原档案记录"


@contextmanager
def _file_lock(path: Path, timeout: float = 15.0):
    # The JSON file is atomically replaced, so use a stable sibling for locking.
    path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = path.with_suffix(".lock")
    deadline = time.monotonic() + timeout
    stream = None
    # On Windows a concurrent open of the same lock file can fail with
    # PermissionError before any lock is taken; retry instead of crashing.
    while stream is None:
        try:
            stream = lock_path.open("a+b")
        except PermissionError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(0.05)
    try:
        if os.name == "nt":
            import msvcrt
            stream.seek(0)
            while True:
                try:
                    msvcrt.locking(stream.fileno(), msvcrt.LK_LOCK, 1)
                    break
                except OSError:
                    if time.monotonic() >= deadline:
                        raise
                    time.sleep(0.05)
        else:
            import fcntl
            fcntl.flock(stream, fcntl.LOCK_EX)
        yield  # Closing the handle releases the lock, also after an exception.
    finally:
        stream.close()


class ProfileNames:
    """Most recently observed display name for a browser profile."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.RLock()
        try:
            self._names = self._read()
        except (OSError, ValueError):
            self._names = {}

    def _read(self) -> dict[str, str]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        if not isinstance(data, dict) or any(not re.fullmatch(r"[0-9a-f]{64}", key) for key in data):
            raise ValueError("档案显示名文件格式无效")
        return {key: self._clean(value) for key, value in data.items()}

    @staticmethod
    def _clean(value: object) -> str:
        if not isinstance(value, str):
            raise ValueError("显示名必须是文本")
        label = value.strip()
        if not label or len(label) > 80 or any(ord(char) < 32 for char in label):
            raise ValueError("显示名应为 1–80 个可显示字符")
        return label

    def get(self, directory: str | Path, *, refresh: bool = False) -> str:
        with self._lock:
            if refresh:
                try:
                    self._names = self._read()
                except (OSError, ValueError):
                    return ""
            return self._names.get(profile_key(directory), "")

    def seed(self, names: dict[str, str]) -> None:
        """Import legacy display names without overwriting newer ones."""
        if not isinstance(names, dict) or not names:
            return
        try:
            with self._lock, _file_lock(self.path):
                latest = self._read()
                updated = dict(latest)
                for key, value in names.items():
                    if not isinstance(key, str) or key in latest or not re.fullmatch(r"[0-9a-f]{64}", key):
                        continue
                    try:
                        updated[key] = self._clean(value)
                    except ValueError:
                        continue
                if updated != latest:
                    self._save(updated)
                self._names = updated
        except (OSError, ValueError):
            pass

    def set(self, directory: str | Path, name: str) -> bool:
        label = self._clean(name)
        key = profile_key(directory)
        with self._lock, _file_lock(self.path):
            self._names = self._read()
            if self._names.get(key) == label:
                return False
            updated = {**self._names, key: label}
            self._save(updated)
            self._names = updated
            return True

    def _save(self, data: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temp = None
        try:
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8",
                                             dir=self.path.parent, delete=False) as stream:
                temp = Path(stream.name)
                json.dump(data, stream, ensure_ascii=False, indent=2)
            temp.replace(self.path)
        finally:
            if temp:
                temp.unlink(missing_ok=True)


class AccountBindings:
    """Local record selections, kept separately from settings and browser sessions."""
    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.RLock()
        try:
            self._profiles = self._read()
        except ValueError:
            self._profiles = {}

    def _read(self) -> dict:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                raise ValueError("绑定文件格式无效")
            for profile, item in data.items():
                if not re.fullmatch(r"[0-9a-f]{64}", profile):
                    raise ValueError("档案标识无效")
                records = item["records"]
                if item["active"] not in records:
                    raise ValueError("缺少已选择的记录")
                for key, record in records.items():
                    if (not re.fullmatch(r"[0-9a-f]{64}", key)
                            or not isinstance(record["label"], str) or not record["label"]
                            or not isinstance(record.get("display_name", ""), str)
                            or not re.fullmatch(r"(?:[0-9a-f]{64})?", record["email_hash"])):
                        raise ValueError("账号记录格式无效")
            return data
        except FileNotFoundError:
            return {}
        except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
            raise ValueError(f"无法读取账号绑定记录，请检查 {self.path.name}：{exc}") from exc

    def active_key(self, directory: str | Path) -> str:
        profile = profile_key(directory)
        with self._lock:
            return self._profiles.get(profile, {}).get("active", profile)

    def active_label(self, directory: str | Path) -> str:
        with self._lock:
            item = self._profiles.get(profile_key(directory))
            return item["records"][item["active"]]["label"] if item else ""

    def resolve(
        self, directory: Path, identity: AccountIdentity, choose: ChooseAccount | None,
        legacy_available: bool, *, previous_name: str = "", protected_keys: Collection[str] = (),
        manual: bool = False,
    ) -> str | None:
        profile = profile_key(directory)
        email = identity.email.strip().casefold()
        fingerprint = hashlib.sha256((profile + ":" + email).encode()).hexdigest() if email else ""
        display_name = identity.display_name.strip()
        if len(display_name) > 80 or any(ord(char) < 32 for char in display_name):
            display_name = ""
        with self._lock:
            empty = {"active": "", "records": {}}
            item = self._read().get(profile, empty)
            active, records = item["active"], item["records"]
            legacy_name_current = item == self._profiles.get(profile, empty)
            if not legacy_name_current:
                previous_name = ""  # Do not associate an old name with a changed active record.
            known = next((key for key, record in records.items()
                          if fingerprint and record["email_hash"] == fingerprint), None)
            eligible = {record["label"]: key for key, record in records.items()
                        if not fingerprint or not record["email_hash"] or key == known}
            unclaimed_legacy = legacy_available and profile not in records
            if unclaimed_legacy:
                eligible[LEGACY_LABEL] = profile
            current = records[active]["label"] if active else ""
            selected = known
            if records and not fingerprint:
                # Older bindings stored only the last active record's display name,
                # separately. Record labels are user-defined and can be unrelated.
                observed = {key: record.get("display_name", previous_name if key == active else "")
                            for key, record in records.items()}
                matches = [key for key, name in observed.items() if display_name and name == display_name]
                if len(matches) == 1:
                    selected = matches[0]
                elif (len(records) == 1 and not unclaimed_legacy
                      and ("display_name" in records[active] or legacy_name_current)
                      and not (observed[active] and display_name)):
                    selected = active
                if selected and (records[selected]["email_hash"] or selected in protected_keys):
                    selected = None
            suggestion = records[selected]["label"] if selected else ""
            fresh = not records and not unclaimed_legacy
            if not suggestion and (fresh or email):
                base = email.split("@")[0][:50] if email else display_name
                suggestion = base if base and base != LEGACY_LABEL else "本地记录"
                if any(record["label"] == suggestion for record in records.values()):
                    suggestion = ""
            if not records and unclaimed_legacy:
                suggestion = LEGACY_LABEL
            prompt = AccountChoice(identity, current,
                                   (suggestion,) if known else tuple(eligible),
                                   suggestion, bool(known))

        # A GUI chooser may wait for the main thread, which also reads active_key.
        if manual or not (selected or fresh):
            label = choose(directory, prompt) if choose else None
        else:
            label = suggestion
        if not isinstance(label, str) or not label.strip():
            return None
        label = label.strip()
        if len(label) > 80 or any(ord(char) < 32 for char in label):
            raise ValueError("记录名应为 1–80 个可显示字符")
        if known and label != suggestion:
            raise ValueError("此账号已绑定到另一条记录，请核对绑定名称")
        if label not in eligible and (label == LEGACY_LABEL or
                                      any(record["label"] == label for record in records.values())):
            raise ValueError("该记录名已属于其他账号，请另取名称")
        key = eligible.get(label) or hashlib.sha256((profile + uuid4().hex).encode()).hexdigest()
        previous = records.get(key, {})
        record = {"label": label, "email_hash": fingerprint or previous.get("email_hash", ""),
                  "display_name": display_name or previous.get("display_name", "")}
        with self._lock, _file_lock(self.path):
            latest = self._read()
            if latest.get(profile, empty) != item:
                raise ValueError("档案绑定已变化，请重新核对")
            if key == active and records[key] == record:
                self._profiles = latest
                return key
            updated = {**latest, profile: {"active": key, "records": {**records, key: record}}}
            self._save(updated)
            self._profiles = updated
        return key

    def _save(self, data: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temp = None
        try:
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8",
                                             dir=self.path.parent, delete=False) as stream:
                temp = Path(stream.name)
                json.dump(data, stream, ensure_ascii=False, indent=2)
            temp.replace(self.path)
        finally:
            if temp:
                temp.unlink(missing_ok=True)
