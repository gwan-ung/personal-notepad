"""Sprint contract 테스트 케이스 1~12 (+ 비밀번호 변경 중단 복구)."""
from __future__ import annotations

import time
from pathlib import Path

import pytest

from securepad import vault as v
from securepad.vault import Note, Vault

PW = "correct-horse-1"
NEW_PW = "battery-staple-22"


def all_bytes(root: Path) -> bytes:
    return b"".join(p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file())


@pytest.fixture
def vault_dir(tmp_path: Path) -> Path:
    return tmp_path / "vault"


@pytest.fixture
def opened(vault_dir: Path) -> Vault:
    return Vault.create(vault_dir, PW, PW)


def test_tc01_create_empty_vault(vault_dir: Path) -> None:
    vault = Vault.create(vault_dir, PW, PW)
    assert (vault_dir / "vault.json").is_file()
    assert vault.list_notes() == []


def test_tc02_confirm_mismatch_creates_nothing(vault_dir: Path) -> None:
    with pytest.raises(v.PasswordMismatch):
        Vault.create(vault_dir, PW, PW + "x")
    assert not vault_dir.exists() or list(vault_dir.iterdir()) == []


def test_tc03_short_password_rejected(vault_dir: Path) -> None:
    with pytest.raises(v.PasswordPolicyError) as info:
        Vault.create(vault_dir, "123456789", "123456789")
    assert "최소 10자" in str(info.value)
    assert not vault_dir.exists()


def test_tc03b_create_over_existing_vault_rejected(opened: Vault, vault_dir: Path) -> None:
    with pytest.raises(v.VaultExists):
        Vault.create(vault_dir, PW, PW)


def test_tc04_unlock_right_and_wrong(opened: Vault, vault_dir: Path) -> None:
    opened.save_note(Note(None, "제목", "본문"))
    assert len(Vault.unlock(vault_dir, PW).list_notes()) == 1
    with pytest.raises(v.WrongPassword) as info:
        Vault.unlock(vault_dir, "wrong-password-1")
    assert str(info.value) == "비밀번호가 올바르지 않습니다"


def test_tc05_no_plaintext_on_disk(opened: Vault, vault_dir: Path) -> None:
    opened.save_note(Note(None, "운영DB", "pw=Secr3t!"))
    data = all_bytes(vault_dir)
    assert "운영DB".encode() not in data
    assert b"Secr3t" not in data
    assert "운영DB".encode("utf-16-le") not in data


def test_tc06_fresh_nonce_each_save(opened: Vault, vault_dir: Path) -> None:
    note = opened.save_note(Note(None, "t", "same body"))
    path = vault_dir / f"{note.id}.snote"
    first = path.read_bytes()
    opened.save_note(note)
    second = path.read_bytes()
    magic = len(v.NOTE_MAGIC)
    assert first[magic:magic + 12] != second[magic:magic + 12]


def test_tc07_tampered_note_isolated(opened: Vault, vault_dir: Path) -> None:
    good = opened.save_note(Note(None, "good", "ok"))
    bad = opened.save_note(Note(None, "bad", "will break"))
    path = vault_dir / f"{bad.id}.snote"
    blob = bytearray(path.read_bytes())
    blob[-1] ^= 0x01
    path.write_bytes(bytes(blob))

    entries = {e.id: e for e in opened.list_notes()}
    assert entries[bad.id].corrupted
    assert not entries[good.id].corrupted
    assert opened.load_note(good.id).body == "ok"
    with pytest.raises(v.Corrupted):
        opened.load_note(bad.id)


def test_tc07b_swapped_note_files_detected(opened: Vault, vault_dir: Path) -> None:
    a = opened.save_note(Note(None, "a", "A"))
    b = opened.save_note(Note(None, "b", "B"))
    pa, pb = vault_dir / f"{a.id}.snote", vault_dir / f"{b.id}.snote"
    da, db = pa.read_bytes(), pb.read_bytes()
    pa.write_bytes(db)
    pb.write_bytes(da)
    with pytest.raises(v.Corrupted):
        opened.load_note(a.id)


def test_tc08_missing_header(opened: Vault, vault_dir: Path) -> None:
    opened.save_note(Note(None, "t", "b"))
    (vault_dir / "vault.json").unlink()
    before = {p.name: p.read_bytes() for p in vault_dir.iterdir()}
    with pytest.raises(v.VaultNotFound) as info:
        Vault.unlock(vault_dir, PW)
    assert str(info.value) == "볼트를 찾을 수 없습니다"
    assert {p.name: p.read_bytes() for p in vault_dir.iterdir()} == before


def test_tc09_failed_save_keeps_old_file(opened: Vault, vault_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    note = opened.save_note(Note(None, "t", "original"))
    path = vault_dir / f"{note.id}.snote"
    before = path.read_bytes()

    def boom(*_args: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(v.os, "replace", boom)
    with pytest.raises(OSError):
        opened.save_note(Note(note.id, "t", "changed"))
    monkeypatch.undo()

    assert path.read_bytes() == before
    assert sorted(p.name for p in vault_dir.iterdir()) == sorted([path.name, "vault.json"])
    assert opened.load_note(note.id).body == "original"


def test_tc10_delete_note(opened: Vault, vault_dir: Path) -> None:
    note = opened.save_note(Note(None, "t", "b"))
    opened.delete_note(note.id)
    assert not (vault_dir / f"{note.id}.snote").exists()
    assert opened.list_notes() == []
    with pytest.raises(v.NoteNotFound):
        opened.delete_note(note.id)


def test_tc11_change_password(opened: Vault, vault_dir: Path) -> None:
    originals = [opened.save_note(Note(None, f"n{i}", f"body {i}")) for i in range(3)]
    opened.change_password(PW, NEW_PW, NEW_PW)

    with pytest.raises(v.WrongPassword):
        Vault.unlock(vault_dir, PW)
    reopened = Vault.unlock(vault_dir, NEW_PW)
    for note in originals:
        assert reopened.load_note(note.id).body == note.body
    assert opened.load_note(originals[0].id).body == "body 0"  # 열린 세션도 새 키 사용
    assert not (vault_dir / v.REKEY_DIR).exists()


def test_tc11b_change_password_wrong_current(opened: Vault, vault_dir: Path) -> None:
    with pytest.raises(v.WrongPassword):
        opened.change_password("not-the-password", NEW_PW, NEW_PW)
    assert Vault.unlock(vault_dir, PW)


def test_tc11c_interrupted_before_commit_keeps_old(opened: Vault, vault_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    note = opened.save_note(Note(None, "t", "keep me"))
    real_write = v._atomic_write

    def fail_on_header(path: Path, data: bytes) -> None:
        if path.name == v.HEADER_NAME:
            raise OSError("power loss")
        real_write(path, data)

    monkeypatch.setattr(v, "_atomic_write", fail_on_header)
    with pytest.raises(OSError):
        opened.change_password(PW, NEW_PW, NEW_PW)
    monkeypatch.undo()

    assert Vault.unlock(vault_dir, PW).load_note(note.id).body == "keep me"
    assert not (vault_dir / v.REKEY_DIR).exists()


def test_tc11d_interrupted_after_commit_locks_and_finishes_on_unlock(
    opened: Vault, vault_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    note = opened.save_note(Note(None, "t", "move me"))
    monkeypatch.setattr(v.time, "sleep", lambda _s: None)

    def crash(_root: Path) -> None:
        raise PermissionError("file in use")

    monkeypatch.setattr(v, "_finish_rekey", crash)
    with pytest.raises(v.RekeyIncomplete):
        opened.change_password(PW, NEW_PW, NEW_PW)
    monkeypatch.undo()

    assert opened.is_locked  # 옛 키로 저장해 데이터가 섞이는 일이 없어야 함
    with pytest.raises(v.VaultLocked):
        opened.save_note(Note(None, "x", "y"))
    with pytest.raises(v.WrongPassword):
        Vault.unlock(vault_dir, PW)
    assert Vault.unlock(vault_dir, NEW_PW).load_note(note.id).body == "move me"
    assert not (vault_dir / v.REKEY_DIR).exists()


def test_tc11e_partial_move_then_retry_succeeds(opened: Vault, vault_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    notes = [opened.save_note(Note(None, f"n{i}", f"b{i}")) for i in range(3)]
    monkeypatch.setattr(v.time, "sleep", lambda _s: None)
    real_replace = v.os.replace
    calls = {"n": 0}

    def flaky(src: object, dst: object) -> None:
        moving_out = v.REKEY_DIR in str(src) and v.REKEY_DIR not in str(dst)
        if moving_out:
            calls["n"] += 1
        if moving_out and calls["n"] == 2:  # 두 번째 노트를 옮길 때 한 번 실패
            raise PermissionError("antivirus has the file open")
        real_replace(src, dst)

    monkeypatch.setattr(v.os, "replace", flaky)
    opened.change_password(PW, NEW_PW, NEW_PW)
    monkeypatch.undo()
    assert not opened.is_locked
    edited = opened.save_note(Note(notes[0].id, "n0", "EDITED"))
    reopened = Vault.unlock(vault_dir, NEW_PW)
    assert reopened.load_note(edited.id).body == "EDITED"
    assert [reopened.load_note(n.id).body for n in notes[1:]] == ["b1", "b2"]


def test_tc08b_create_refused_when_orphan_notes(opened: Vault, vault_dir: Path) -> None:
    opened.save_note(Note(None, "t", "b"))
    (vault_dir / "vault.json").unlink()
    assert v.has_orphan_notes(vault_dir)
    with pytest.raises(v.OrphanNotes):
        Vault.create(vault_dir, PW, PW)
    assert not (vault_dir / "vault.json").exists()


def test_tc08c_missing_header_leaves_rekey_untouched(opened: Vault, vault_dir: Path) -> None:
    staging = vault_dir / v.REKEY_DIR
    staging.mkdir()
    (staging / v.REKEY_COMMIT).write_bytes(b"ok")
    (vault_dir / "vault.json").unlink()
    with pytest.raises(v.VaultNotFound):
        Vault.unlock(vault_dir, PW)
    assert (staging / v.REKEY_COMMIT).exists()


def test_header_verifier_type_validated(opened: Vault, vault_dir: Path) -> None:
    import json

    header_path = vault_dir / "vault.json"
    header = json.loads(header_path.read_text(encoding="utf-8"))
    header["verifier"] = 123
    header_path.write_text(json.dumps(header), encoding="utf-8")
    with pytest.raises(v.VaultError, match="헤더"):
        Vault.unlock(vault_dir, PW)


@pytest.mark.parametrize(
    "kdf_patch",
    [
        {"n": 100000},
        {"n": 0},
        {"n": -1},
        {"n": True},
        {"n": 131072.9},
        {"n": 2**30},
        {"r": 2**20},
        {"p": 2**20},
        {"p": 0},
        {"salt": "AAAA"},
        {"salt": 123},
        {"n": 2**20, "r": 32},
        {"n": 2**20, "r": 8, "p": 4},
    ],
)
def test_header_kdf_params_validated(opened: Vault, vault_dir: Path, kdf_patch: dict) -> None:
    import json

    header_path = vault_dir / "vault.json"
    header = json.loads(header_path.read_text(encoding="utf-8"))
    header["kdf"].update(kdf_patch)
    header_path.write_text(json.dumps(header), encoding="utf-8")
    start = time.perf_counter()
    with pytest.raises(v.VaultError, match="헤더"):
        Vault.unlock(vault_dir, PW)
    assert time.perf_counter() - start < 1.0


@pytest.mark.parametrize(
    "body",
    ["", "가" * 10 + "😀🔐 pw=\"x'y\"\n\ttab\r\nCRLF", "x" * (1024 * 1024)],
    ids=["empty", "unicode", "1MB"],
)
def test_tc12_round_trip(opened: Vault, vault_dir: Path, body: str) -> None:
    saved = opened.save_note(Note(None, "제목 😀", body))
    loaded = Vault.unlock(vault_dir, PW).load_note(saved.id)
    assert loaded.title == "제목 😀"
    assert loaded.body == body


def test_locked_vault_refuses_access(opened: Vault) -> None:
    opened.lock()
    with pytest.raises(v.VaultLocked):
        opened.list_notes()
    with pytest.raises(v.VaultLocked):
        opened.save_note(Note(None, "t", "b"))


def test_invalid_note_id_rejected(opened: Vault) -> None:
    with pytest.raises(v.NoteNotFound):
        opened.load_note("../vault")


# ---- 하드 임계값 -------------------------------------------------------------
def test_threshold_unlock_time(opened: Vault, vault_dir: Path) -> None:
    start = time.perf_counter()
    Vault.unlock(vault_dir, PW)
    elapsed = time.perf_counter() - start
    print(f"unlock {elapsed:.3f}s")
    assert 0.2 <= elapsed <= 2.0


def test_threshold_open_100_notes(opened: Vault, vault_dir: Path) -> None:
    for i in range(100):
        opened.save_note(Note(None, f"note {i}", "host=10.0.0.1\nuser=admin\n" * 20))
    start = time.perf_counter()
    entries = Vault.unlock(vault_dir, PW).list_notes()
    elapsed = time.perf_counter() - start
    print(f"open 100 notes {elapsed:.3f}s")
    assert len(entries) == 100
    assert elapsed <= 3.0


def test_threshold_save_1mb(opened: Vault) -> None:
    start = time.perf_counter()
    opened.save_note(Note(None, "big", "y" * (1024 * 1024)))
    elapsed = time.perf_counter() - start
    print(f"save 1MB {elapsed:.3f}s")
    assert elapsed <= 1.0


def test_lone_surrogate_round_trip(opened: Vault, vault_dir: Path) -> None:
    body = "secret-aaa\ud83d tail"  # 이모지 절반만 남은 본문
    saved = opened.save_note(Note(None, "t", body))
    assert Vault.unlock(vault_dir, PW).load_note(saved.id).body == body


def test_deeply_nested_header_is_reported(opened: Vault, vault_dir: Path) -> None:
    (vault_dir / "vault.json").write_text("[" * 200000 + "]" * 200000, encoding="utf-8")
    with pytest.raises(v.VaultError, match="헤더"):
        Vault.unlock(vault_dir, PW)
