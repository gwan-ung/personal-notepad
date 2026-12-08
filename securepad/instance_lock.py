"""한 볼트를 두 창에서 동시에 열지 못하게 하는 잠금 파일."""
from __future__ import annotations

import sys
from pathlib import Path
from typing import IO


class AlreadyRunning(Exception):
    def __init__(self) -> None:
        super().__init__("이 볼트는 이미 다른 창에서 열려 있습니다")


class LockUnavailable(AlreadyRunning):
    def __init__(self) -> None:
        Exception.__init__(self, "볼트 폴더 옆에 잠금 파일을 만들 수 없습니다. 폴더 쓰기 권한을 확인하세요")


class InstanceLock:
    """볼트 폴더 옆의 `<폴더명>.lock` 파일을 OS 수준으로 잠근다. 프로세스가 죽으면 자동 해제된다."""

    def __init__(self, vault_dir: Path) -> None:
        self.path = vault_dir.parent / f"{vault_dir.name}.lock"
        self._handle: IO[bytes] | None = None

    def acquire(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            handle = open(self.path, "a+b")  # noqa: SIM115 - 프로세스가 살아 있는 동안 열어 둔다
        except OSError as exc:
            raise LockUnavailable() from exc
        try:
            if sys.platform == "win32":
                import msvcrt

                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            handle.close()
            raise AlreadyRunning() from None
        self._handle = handle

    def release(self) -> None:
        if self._handle is None:
            return
        try:
            if sys.platform == "win32":
                import msvcrt

                self._handle.seek(0)
                msvcrt.locking(self._handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(self._handle.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass
        finally:
            self._handle.close()
            self._handle = None
