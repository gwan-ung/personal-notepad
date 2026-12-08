"""암호화 볼트: 폴더 1개 = 볼트 1개, 노트 1개 = 암호화 파일 1개."""
from __future__ import annotations

import base64
import json
import os
import secrets
import shutil
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

from securepad import crypto

MIN_PASSWORD_LENGTH = 10
# n*r*p 상한: 기본값(2^17*8*1)의 4배. 변조된 헤더로 메모리·시간을 과도하게 쓰지 못하게 한다.
MAX_KDF_COST = 2**22
HEADER_NAME = "vault.json"
NOTE_SUFFIX = ".snote"
NOTE_MAGIC = b"SNOTE\x01"
REKEY_DIR = ".rekey"
REKEY_COMMIT = "COMMIT"
_VERIFIER_PLAINTEXT = b"securepad-verifier-v1"
_VERIFIER_AAD = b"securepad-vault-verifier"
_FORMAT = "securepad-vault"
_VERSION = 1


class VaultError(Exception):
    """볼트 관련 오류의 기본 클래스. 메시지는 사용자에게 그대로 보여줄 수 있다."""


class VaultNotFound(VaultError):
    def __init__(self) -> None:
        super().__init__("볼트를 찾을 수 없습니다")


class VaultExists(VaultError):
    def __init__(self) -> None:
        super().__init__("이 폴더에는 이미 볼트가 있습니다")


class PasswordPolicyError(VaultError):
    def __init__(self) -> None:
        super().__init__(f"비밀번호는 최소 {MIN_PASSWORD_LENGTH}자 이상이어야 합니다")


class PasswordMismatch(VaultError):
    def __init__(self) -> None:
        super().__init__("비밀번호 확인이 일치하지 않습니다")


class WrongPassword(VaultError):
    def __init__(self) -> None:
        super().__init__("비밀번호가 올바르지 않습니다")


class Corrupted(VaultError):
    def __init__(self) -> None:
        super().__init__("노트 파일이 손상되었습니다")


class OrphanNotes(VaultError):
    def __init__(self) -> None:
        super().__init__("vault.json 없이 노트 파일만 있습니다. 백업에서 vault.json을 복원하세요")


class RekeyIncomplete(VaultError):
    """비밀번호는 바뀌었지만 파일 교체를 끝내지 못함. 볼트는 잠기고 다음 잠금 해제에서 마무리된다."""

    def __init__(self) -> None:
        super().__init__("비밀번호는 변경되었지만 파일 정리를 끝내지 못했습니다. 새 비밀번호로 다시 여세요")


class VaultLocked(VaultError):
    def __init__(self) -> None:
        super().__init__("볼트가 잠겨 있습니다")


class NoteNotFound(VaultError):
    def __init__(self) -> None:
        super().__init__("노트를 찾을 수 없습니다")


@dataclass
class Note:
    id: str | None
    title: str
    body: str
    updated_at: float = 0.0


@dataclass(frozen=True)
class NoteEntry:
    id: str
    title: str
    updated_at: float
    corrupted: bool


def _b64e(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def _b64d(text: str) -> bytes:
    return base64.b64decode(text.encode("ascii"), validate=True)


def _check_new_password(password: str, confirm: str) -> None:
    if len(password) < MIN_PASSWORD_LENGTH:
        raise PasswordPolicyError()
    if password != confirm:
        raise PasswordMismatch()


def _atomic_write(path: Path, data: bytes) -> None:
    """같은 폴더의 임시 파일에 쓴 뒤 교체한다. 실패하면 기존 파일과 폴더는 그대로다."""
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=".tmp-", suffix=".part")
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, path)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise


def _header_bytes(params: crypto.KdfParams, key: bytes) -> bytes:
    header = {
        "format": _FORMAT,
        "version": _VERSION,
        "kdf": {
            "name": "scrypt",
            "n": params.n,
            "r": params.r,
            "p": params.p,
            "salt": _b64e(params.salt),
        },
        "verifier": _b64e(crypto.encrypt(key, _VERIFIER_PLAINTEXT, _VERIFIER_AAD)),
    }
    return json.dumps(header, indent=2).encode("utf-8")


def _read_header(root: Path) -> tuple[crypto.KdfParams, bytes]:
    header_path = root / HEADER_NAME
    if not header_path.is_file():
        raise VaultNotFound()
    try:
        header = json.loads(header_path.read_text(encoding="utf-8"))
        if header["format"] != _FORMAT or header["version"] != _VERSION:
            raise ValueError("unsupported")
        kdf = header["kdf"]
        if kdf["name"] != "scrypt":
            raise ValueError("unsupported kdf")
        n, r, p = kdf["n"], kdf["r"], kdf["p"]
        if not all(type(x) is int for x in (n, r, p)):
            raise ValueError("kdf params must be int")
        if not (2**14 <= n <= 2**20 and n & (n - 1) == 0 and 1 <= r <= 32 and 1 <= p <= 4):
            raise ValueError("kdf params out of range")
        if n * r * p > MAX_KDF_COST:
            raise ValueError("kdf cost too high")
        if not isinstance(kdf["salt"], str) or not isinstance(header["verifier"], str):
            raise TypeError("salt/verifier must be base64 text")
        params = crypto.KdfParams(salt=_b64d(kdf["salt"]), n=n, r=r, p=p)
        if len(params.salt) < crypto.SALT_BYTES:
            raise ValueError("salt too short")
        verifier = _b64d(header["verifier"])
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError) as exc:
        raise VaultError("볼트 헤더 파일이 손상되었습니다") from exc
    return params, verifier


def _note_aad(note_id: str) -> bytes:
    return NOTE_MAGIC + note_id.encode("ascii")


def _is_valid_id(note_id: str) -> bool:
    return len(note_id) == 32 and all(c in "0123456789abcdef" for c in note_id)


def is_vault(path: str | os.PathLike[str]) -> bool:
    return (Path(path) / HEADER_NAME).is_file()


def has_orphan_notes(path: str | os.PathLike[str]) -> bool:
    """헤더 없이 노트 파일(또는 비밀번호 변경 잔여물)만 남아 있는지."""
    root = Path(path)
    if is_vault(root) or not root.is_dir():
        return False
    return any(root.glob(f"*{NOTE_SUFFIX}")) or (root / REKEY_DIR).exists()


class Vault:
    """잠금 해제된 볼트. create() 또는 unlock()으로만 만든다."""

    def __init__(self, root: Path, key: bytes) -> None:
        self._root = root
        self._key: bytes | None = key

    # ---- 생성 / 열기 / 잠금 -------------------------------------------------
    @classmethod
    def create(cls, path: str | os.PathLike[str], password: str, confirm: str) -> Vault:
        root = Path(path)
        _check_new_password(password, confirm)
        if is_vault(root):
            raise VaultExists()
        if has_orphan_notes(root):
            raise OrphanNotes()
        root.mkdir(parents=True, exist_ok=True)
        params = crypto.KdfParams.generate()
        key = crypto.derive_key(password, params)
        _atomic_write(root / HEADER_NAME, _header_bytes(params, key))
        return cls(root, key)

    @classmethod
    def unlock(cls, path: str | os.PathLike[str], password: str) -> Vault:
        root = Path(path)
        if not (root / HEADER_NAME).is_file():
            raise VaultNotFound()  # 헤더가 없으면 어떤 파일도 건드리지 않는다
        _recover_rekey(root)
        params, verifier = _read_header(root)
        try:
            key = crypto.derive_key(password, params)
        except (ValueError, MemoryError) as exc:
            raise VaultError("볼트 헤더 파일이 손상되었습니다") from exc
        try:
            plaintext = crypto.decrypt(key, verifier, _VERIFIER_AAD)
        except crypto.DecryptionError as exc:
            raise WrongPassword() from exc
        if plaintext != _VERIFIER_PLAINTEXT:
            raise WrongPassword()
        return cls(root, key)

    def lock(self) -> None:
        self._key = None

    @property
    def is_locked(self) -> bool:
        return self._key is None

    @property
    def root(self) -> Path:
        return self._root

    def _require_key(self) -> bytes:
        if self._key is None:
            raise VaultLocked()
        return self._key

    # ---- 노트 -----------------------------------------------------------------
    def _note_path(self, note_id: str) -> Path:
        if not _is_valid_id(note_id):
            raise NoteNotFound()
        return self._root / f"{note_id}{NOTE_SUFFIX}"

    def _note_ids(self) -> list[str]:
        ids = []
        for entry in self._root.glob(f"*{NOTE_SUFFIX}"):
            note_id = entry.name[: -len(NOTE_SUFFIX)]
            if entry.is_file() and _is_valid_id(note_id):
                ids.append(note_id)
        return ids

    @staticmethod
    def _encode_note(key: bytes, note_id: str, note: Note) -> bytes:
        payload = json.dumps(
            {"title": note.title, "body": note.body, "updated_at": note.updated_at},
            ensure_ascii=False,
        ).encode("utf-8", errors="surrogatepass")  # 짝 없는 서로게이트도 저장 가능
        return NOTE_MAGIC + crypto.encrypt(key, payload, _note_aad(note_id))

    @staticmethod
    def _decode_note(key: bytes, note_id: str, blob: bytes) -> Note:
        if not blob.startswith(NOTE_MAGIC):
            raise Corrupted()
        try:
            payload = crypto.decrypt(key, blob[len(NOTE_MAGIC):], _note_aad(note_id))
            data = json.loads(payload.decode("utf-8", errors="surrogatepass"))
            return Note(
                id=note_id,
                title=str(data["title"]),
                body=str(data["body"]),
                updated_at=float(data["updated_at"]),
            )
        except (crypto.DecryptionError, ValueError, KeyError, TypeError) as exc:
            raise Corrupted() from exc

    def load_note(self, note_id: str) -> Note:
        key = self._require_key()
        path = self._note_path(note_id)
        if not path.is_file():
            raise NoteNotFound()
        return self._decode_note(key, note_id, path.read_bytes())

    def list_notes(self) -> list[NoteEntry]:
        """최근 수정 순. 손상된 노트도 corrupted=True로 포함한다."""
        key = self._require_key()
        entries = []
        for note_id in self._note_ids():
            path = self._root / f"{note_id}{NOTE_SUFFIX}"
            try:
                note = self._decode_note(key, note_id, path.read_bytes())
                entries.append(NoteEntry(note_id, note.title, note.updated_at, False))
            except Corrupted:
                entries.append(NoteEntry(note_id, "(손상된 노트)", 0.0, True))
        entries.sort(key=lambda e: (e.corrupted, -e.updated_at))
        return entries

    def save_note(self, note: Note) -> Note:
        """노트를 암호화해 저장하고, id와 수정 시각이 채워진 노트를 돌려준다."""
        key = self._require_key()
        note_id = note.id or secrets.token_hex(16)
        saved = Note(id=note_id, title=note.title, body=note.body, updated_at=time.time())
        _atomic_write(self._note_path(note_id), self._encode_note(key, note_id, saved))
        return saved

    def delete_note(self, note_id: str) -> None:
        self._require_key()
        path = self._note_path(note_id)
        if not path.is_file():
            raise NoteNotFound()
        path.unlink()

    # ---- 마스터 비밀번호 변경 -------------------------------------------------
    def change_password(self, current: str, new: str, confirm: str) -> None:
        """모든 노트를 새 키로 다시 암호화한다.

        새 암호문을 .rekey 폴더에 모두 쓴 뒤 COMMIT 표시를 남기고 교체한다.
        COMMIT 전에 중단되면 기존 볼트가 그대로이고, 이후에 중단되면 다음 unlock에서 마무리된다.
        손상된 노트는 다시 암호화할 수 없으므로 원본 그대로 둔다.
        """
        self._require_key()
        _check_new_password(new, confirm)
        Vault.unlock(self._root, current)  # 현재 비밀번호 확인 (틀리면 WrongPassword)
        old_key = self._require_key()

        notes: list[Note] = []
        for note_id in self._note_ids():
            try:
                notes.append(self._decode_note(old_key, note_id, (self._root / f"{note_id}{NOTE_SUFFIX}").read_bytes()))
            except Corrupted:
                continue

        params = crypto.KdfParams.generate()
        new_key = crypto.derive_key(new, params)
        staging = self._root / REKEY_DIR
        if staging.exists():
            shutil.rmtree(staging)
        staging.mkdir()
        try:
            for note in notes:
                assert note.id is not None
                _atomic_write(staging / f"{note.id}{NOTE_SUFFIX}", self._encode_note(new_key, note.id, note))
            _atomic_write(staging / HEADER_NAME, _header_bytes(params, new_key))
            _atomic_write(staging / REKEY_COMMIT, b"ok")
        except BaseException:
            shutil.rmtree(staging, ignore_errors=True)
            raise
        # COMMIT 이후에는 새 키가 정본이다. 교체가 실패하면 세션을 잠가
        # 옛 키로 쓰거나 덮어쓰는 일이 없게 하고, 다음 unlock에서 마무리한다.
        for attempt in range(3):
            try:
                _finish_rekey(self._root)
                break
            except OSError:
                if attempt == 2:
                    self._key = None
                    raise RekeyIncomplete() from None
                time.sleep(0.2)
        self._key = new_key


def _finish_rekey(root: Path) -> None:
    """COMMIT된 .rekey 내용을 옮긴다. 중간에 실패해도 다시 호출하면 이어서 끝낸다."""
    staging = root / REKEY_DIR
    for staged in staging.glob(f"*{NOTE_SUFFIX}"):
        os.replace(staged, root / staged.name)
    if (staging / HEADER_NAME).is_file():
        os.replace(staging / HEADER_NAME, root / HEADER_NAME)
    shutil.rmtree(staging)


def _recover_rekey(root: Path) -> None:
    """중단된 비밀번호 변경을 정리한다: COMMIT이 있으면 마무리, 없으면 폐기."""
    staging = root / REKEY_DIR
    if not staging.is_dir():
        return
    if (staging / REKEY_COMMIT).is_file():
        _finish_rekey(root)
    else:
        shutil.rmtree(staging)
