"""Bounded, metadata-only snapshots of explicitly allowed local directories."""

import hashlib
import hmac
import os
import re
import stat
import time
from dataclasses import dataclass
from pathlib import Path
from secrets import token_bytes


SENSITIVE_COMPONENT = re.compile(
    r"secret|password|passwd|credentials?|token|keychain|keyring|private|"
    r"customer|client|isolat|vault|quarantine|keypair|id_(rsa|dsa|ecdsa|ed25519)|"
    r"sso|認証|機密|顧客|秘密|隔離",
    re.IGNORECASE,
)
SENSITIVE_SUFFIXES = {
    ".key", ".pem", ".p12", ".pfx", ".kdbx", ".mobileprovision", ".keystore",
    ".sqlite", ".db", ".gpg", ".asc", ".env",
}
DIRECTORY_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW


def sensitive_name(name: str) -> bool:
    return (
        name.startswith(".") or SENSITIVE_COMPONENT.search(name) is not None
        or Path(name.casefold()).suffix in SENSITIVE_SUFFIXES
    )


@dataclass(frozen=True)
class FileMeta:
    path_id: str
    identity: tuple[int, int, int]
    size: int
    mtime_ns: int


def _open_root(path: Path) -> int:
    fd = os.open("/", DIRECTORY_FLAGS)
    try:
        for name in path.parts[1:]:
            child = os.open(name, DIRECTORY_FLAGS, dir_fd=fd)
            os.close(fd)
            fd = child
        return fd
    except BaseException:
        os.close(fd)
        raise


class FileActivity:
    def __init__(self, roots: tuple[Path, ...], excluded: tuple[Path, ...], *, max_entries=2000):
        self.roots = roots
        self.excluded = excluded
        self.max_entries = max_entries
        self._key = token_bytes(32)
        self._previous: dict[Path, tuple[tuple[int, int, int], dict[tuple[int, int, int], FileMeta]]] = {}

    def reset(self):
        self._previous.clear()

    def _id(self, value: str) -> str:
        return hmac.new(self._key, os.fsencode(value), hashlib.sha256).hexdigest()[:32]

    @staticmethod
    def _identity(info):
        return info.st_dev, info.st_ino, getattr(info, "st_birthtime_ns", int(getattr(info, "st_birthtime", 0) * 1e9))

    def _snapshot(self, root: Path):
        if (
            not root.is_absolute() or ".." in root.parts
            or len(root.parts) < 3 or root == Path.home() or Path.home().is_relative_to(root)
            or any(sensitive_name(part) for part in root.parts[1:])
            or any(root.is_relative_to(path) for path in self.excluded)
            or any(root != other and root.is_relative_to(other) for other in self.roots)
        ):
            raise ValueError("excluded root")
        root_fd = _open_root(root)
        deadline = time.monotonic() + 0.35
        remaining = self.max_entries
        result = {}

        try:
            root_identity = self._identity(os.fstat(root_fd))

            def walk(fd, folder, depth):
                nonlocal remaining
                if depth > 16:
                    raise TimeoutError("depth limit")
                with os.scandir(fd) as entries:
                    for entry in entries:
                        remaining -= 1
                        if remaining < 0 or time.monotonic() > deadline:
                            raise TimeoutError("scan limit")
                        path = folder / entry.name
                        if sensitive_name(entry.name) or any(path.is_relative_to(p) for p in self.excluded):
                            continue
                        info = entry.stat(follow_symlinks=False)
                        if info.st_dev != root_identity[0]:
                            continue
                        identity = self._identity(info)
                        if stat.S_ISDIR(info.st_mode):
                            child = os.open(entry.name, DIRECTORY_FLAGS, dir_fd=fd)
                            try:
                                if self._identity(os.fstat(child)) != identity:
                                    raise OSError("directory changed")
                                walk(child, path, depth + 1)
                            finally:
                                os.close(child)
                        elif stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
                            result[identity] = FileMeta(
                                self._id(str(path)), identity, info.st_size, info.st_mtime_ns
                            )

            walk(root_fd, root, 0)
            check = _open_root(root)
            try:
                if self._identity(os.fstat(check)) != root_identity:
                    raise OSError("root changed")
            finally:
                os.close(check)
            return root_identity, result
        finally:
            os.close(root_fd)

    def sample(self):
        reports = []
        for root in self.roots:
            root_id = self._id(str(root))
            try:
                current = self._snapshot(root)
            except (ValueError, OSError) as error:
                self._previous.pop(root, None)
                status = {
                    ValueError: "excluded",
                    TimeoutError: "scan_limit",
                    PermissionError: "permission_denied",
                }.get(type(error), "unavailable")
                reports.append((root_id, status, []))
                continue
            previous = self._previous.get(root)
            self._previous[root] = current
            if previous is None or previous[0] != current[0]:
                reports.append((root_id, "baseline", []))
                continue
            before, after = previous[1], current[1]
            changes = []
            for identity in sorted(before.keys() | after.keys()):
                old, new = before.get(identity), after.get(identity)
                event = {}
                if old is None:
                    event["operation"] = "appeared"
                elif new is None:
                    event["operation"] = "disappeared"
                elif old.path_id != new.path_id:
                    event.update(operation="moved", previous_path_id=old.path_id)
                elif (old.size, old.mtime_ns) != (new.size, new.mtime_ns):
                    event["operation"] = "updated"
                if event:
                    meta = new or old
                    changes.append({
                        **event,
                        "file_id": self._id(repr(identity)),
                        "path_id": meta.path_id,
                        "size_bytes": meta.size,
                        "mtime_ns": meta.mtime_ns,
                    })
            reports.append((root_id, "changed" if changes else "unchanged", changes))
        return reports
