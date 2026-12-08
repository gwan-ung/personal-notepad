"""화면 동작 테스트 (계약 케이스 13~16 + 주요 흐름). 화면(DISPLAY)이 없으면 건너뛴다.

리눅스에서는 `xvfb-run -a python -m pytest tests/test_ui.py`로 실행한다.
"""
from __future__ import annotations

import os
import sys
import time
from pathlib import Path

import pytest

tk = pytest.importorskip("tkinter")
if sys.platform != "win32" and not os.environ.get("DISPLAY"):
    pytest.skip("화면(DISPLAY)이 없어 UI 테스트를 건너뜁니다", allow_module_level=True)

from securepad.clipboard import TkClipboard  # noqa: E402
from securepad.ui.app import EMPTY_HINT, App  # noqa: E402
from securepad.vault import Note, Vault  # noqa: E402

PW = "correct-horse-1"


class Asker:
    """messagebox 대신 미리 정한 답을 돌려주고 호출을 기록한다."""

    def __init__(self) -> None:
        self.answers: dict[str, object] = {}
        self.calls: list[tuple[str, str]] = []

    def __call__(self, kind: str, _title: str, message: str) -> object:
        self.calls.append((kind, message))
        return self.answers.get(kind)


def pump(root: tk.Tk, seconds: float = 0.0) -> None:
    deadline = time.monotonic() + seconds
    while True:
        root.update()
        if time.monotonic() >= deadline:
            return
        time.sleep(0.02)


@pytest.fixture
def root():
    window = tk.Tk()
    yield window
    try:
        window.destroy()
    except tk.TclError:
        pass


def make_app(root: tk.Tk, tmp_path: Path, asker: Asker, **kwargs: object) -> App:
    app = App(root, tmp_path / "vault", tmp_path / "settings.json", TkClipboard(root), ask=asker, **kwargs)
    pump(root)
    return app


def unlocked_app(root: tk.Tk, tmp_path: Path, asker: Asker, notes: list[Note] = (), **kwargs: object) -> App:
    vault = Vault.create(tmp_path / "vault", PW, PW)
    for note in notes:
        vault.save_note(note)
    app = make_app(root, tmp_path, asker, **kwargs)
    assert app.screen == "unlock"
    app.form_entries[0].insert(0, PW)
    app.form_submit()
    pump(root)
    assert app.screen == "editor"
    return app


def test_setup_flow_and_mismatch(root: tk.Tk, tmp_path: Path) -> None:
    app = make_app(root, tmp_path, Asker())
    assert app.screen == "setup"
    app.form_entries[0].insert(0, PW)
    app.form_entries[1].insert(0, PW + "x")
    app.form_submit()
    assert app.form_error.cget("text") == "비밀번호 확인이 일치하지 않습니다"
    assert not (tmp_path / "vault" / "vault.json").exists()
    app.form_entries[0].insert(0, PW)
    app.form_entries[1].insert(0, PW)
    app.form_submit()
    assert app.screen == "editor"
    assert (tmp_path / "vault" / "vault.json").exists()


def test_wrong_password_shows_message_only(root: tk.Tk, tmp_path: Path) -> None:
    Vault.create(tmp_path / "vault", PW, PW).save_note(Note(None, "운영DB", "secret"))
    app = make_app(root, tmp_path, Asker())
    app.form_entries[0].insert(0, "wrong-password-x")
    app.form_submit()
    assert app.screen == "unlock"
    assert app.form_error.cget("text") == "비밀번호가 올바르지 않습니다"
    assert app.form_entries[0].get() == ""


def test_tc16_empty_vault_shows_hint(root: tk.Tk, tmp_path: Path) -> None:
    app = unlocked_app(root, tmp_path, Asker())
    pump(root)
    assert app.empty_label.winfo_ismapped()
    assert app.empty_label.cget("text") == EMPTY_HINT
    app.new_note()
    pump(root)
    assert not app.empty_label.winfo_ismapped()


def test_edit_save_rename_find_delete(root: tk.Tk, tmp_path: Path) -> None:
    asker = Asker()
    app = unlocked_app(root, tmp_path, asker)
    app.new_note()
    _name, tab = app.current_tab()
    tab.text.insert("1.0", "host=10.0.0.1\nuser=admin\npw=Secr3t!")
    pump(root)
    assert tab.dirty
    asker.answers["askstring"] = "운영DB"
    app.rename_current()
    app.save_current()
    assert not tab.dirty
    assert [e.title for e in app.entries] == ["운영DB"]
    assert Vault.unlock(tmp_path / "vault", PW).load_note(tab.note.id).body.endswith("pw=Secr3t!")

    app.show_find()
    app.find_entry.insert(0, "USER")
    assert app.find_next()
    assert tab.text.get("found.first", "found.last") == "user"

    asker.answers["askyesno"] = True
    note_id = tab.note.id
    app.delete_current()
    assert app.entries == []
    assert not (tmp_path / "vault" / f"{note_id}.snote").exists()


def test_corrupted_note_listed_and_isolated(root: tk.Tk, tmp_path: Path) -> None:
    vault = Vault.create(tmp_path / "vault", PW, PW)
    good = vault.save_note(Note(None, "good", "ok"))
    bad = vault.save_note(Note(None, "bad", "x"))
    path = tmp_path / "vault" / f"{bad.id}.snote"
    path.write_bytes(path.read_bytes()[:-1] + b"\x00")
    asker = Asker()
    app = make_app(root, tmp_path, asker)
    app.form_entries[0].insert(0, PW)
    app.form_submit()
    titles = [e.title for e in app.entries]
    assert "(손상된 노트)" in titles
    app.open_note(bad.id)
    assert any("손상" in m for k, m in asker.calls if k == "showerror")
    app.open_note(good.id)
    assert app.current_tab()[1].text.get("1.0", "end-1c") == "ok"


def test_tc13_auto_lock_saves_and_hides(root: tk.Tk, tmp_path: Path) -> None:
    app = unlocked_app(root, tmp_path, Asker(), idle_check_ms=50)
    app.apply_settings(1, 30)
    now = [1000.0]
    app.idle._clock = lambda: now[0]
    app.idle.touch()
    app.new_note()
    _name, tab = app.current_tab()
    tab.text.insert("1.0", "unsaved secret")
    pump(root, 0.2)
    assert app.screen == "editor"  # 아직 1분 안 지남
    now[0] += 61
    pump(root, 0.3)
    assert app.screen == "unlock"
    assert app.tabs == {}
    notes = Vault.unlock(tmp_path / "vault", PW)
    bodies = [notes.load_note(e.id).body for e in notes.list_notes()]
    assert bodies == ["unsaved secret"]


def test_manual_lock_ctrl_l(root: tk.Tk, tmp_path: Path) -> None:
    app = unlocked_app(root, tmp_path, Asker())
    app.lock()
    assert app.screen == "unlock"
    assert app.vault is None


def test_tc14_clipboard_cleared_after_timeout(root: tk.Tk, tmp_path: Path) -> None:
    app = unlocked_app(root, tmp_path, Asker())
    app.apply_settings(10, 5)
    app.new_note()
    _name, tab = app.current_tab()
    tab.text.insert("1.0", "pw=Secr3t!")
    tab.text.tag_add("sel", "1.0", "end-1c")
    tab.text.event_generate("<<Copy>>")
    pump(root)
    assert root.clipboard_get() == "pw=Secr3t!"
    pump(root, 5.3)
    with pytest.raises(tk.TclError):
        root.clipboard_get()


def test_tc14_other_copy_is_kept(root: tk.Tk, tmp_path: Path) -> None:
    app = unlocked_app(root, tmp_path, Asker())
    app.apply_settings(10, 5)
    app.new_note()
    _name, tab = app.current_tab()
    tab.text.insert("1.0", "pw=Secr3t!")
    tab.text.tag_add("sel", "1.0", "end-1c")
    tab.text.event_generate("<<Copy>>")
    pump(root)
    root.clipboard_clear()
    root.clipboard_append("copied elsewhere")
    pump(root, 5.3)
    assert root.clipboard_get() == "copied elsewhere"


def test_cut_removes_text_and_protects_clipboard(root: tk.Tk, tmp_path: Path) -> None:
    app = unlocked_app(root, tmp_path, Asker())
    app.new_note()
    _name, tab = app.current_tab()
    tab.text.insert("1.0", "abc")
    tab.text.tag_add("sel", "1.0", "end-1c")
    tab.text.event_generate("<<Cut>>")
    pump(root)
    assert tab.text.get("1.0", "end-1c") == ""
    assert root.clipboard_get() == "abc"


def test_tc15_close_with_unsaved_asks(root: tk.Tk, tmp_path: Path) -> None:
    asker = Asker()
    app = unlocked_app(root, tmp_path, asker)
    app.new_note()
    pump(root)
    asker.answers["askyesnocancel"] = None  # 취소
    app.quit()
    assert root.winfo_exists()
    assert asker.calls[-1][0] == "askyesnocancel"
    asker.answers["askyesnocancel"] = True  # 저장 후 종료
    app.quit()
    assert len(Vault.unlock(tmp_path / "vault", PW).list_notes()) == 1


def test_change_password_from_app(root: tk.Tk, tmp_path: Path) -> None:
    app = unlocked_app(root, tmp_path, Asker(), notes=[Note(None, "t", "body")])
    app.vault.change_password(PW, "new-password-123", "new-password-123")
    app.lock()
    app.form_entries[0].insert(0, "new-password-123")
    app.form_submit()
    assert app.screen == "editor"
    assert [e.title for e in app.entries] == ["t"]
