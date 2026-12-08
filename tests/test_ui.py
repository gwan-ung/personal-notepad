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

from securepad.clipboard import TkClipboard
from securepad.ui.app import EMPTY_HINT, App
from securepad.vault import Note, Vault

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


def widget_text(widget: tk.Misc) -> str:
    """화면에 남아 있는 모든 Text/Entry/Label 내용을 모은다."""
    parts = []
    for child in widget.winfo_children():
        if isinstance(child, tk.Text):
            parts.append(child.get("1.0", "end"))
        elif hasattr(child, "get") and child.winfo_class() in ("TEntry", "Entry"):
            parts.append(child.get())
        elif child.winfo_class() in ("TLabel", "Label"):
            parts.append(str(child.cget("text")))
        parts.append(widget_text(child))
    return "\n".join(parts)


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
    assert "unsaved secret" not in widget_text(root)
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


def test_find_in_emoji_note_does_not_crash(root: tk.Tk, tmp_path: Path) -> None:
    app = unlocked_app(root, tmp_path, Asker(), notes=[Note(None, "e", "a😀b\nPASS=x😀\npass=y")])
    app.open_note(app.entries[0].id)
    _name, tab = app.current_tab()
    tab.text.mark_set("insert", "1.0")
    app.show_find()
    app.find_entry.insert(0, "pass")
    assert app.find_next()
    assert tab.text.get("found.first", "found.last") == "PASS"
    assert app.find_next()
    assert tab.text.get("found.first", "found.last") == "pass"
    app.find_entry.delete(0, "end")
    app.find_entry.insert(0, "B")
    assert app.find_next()
    assert tab.text.get("found.first", "found.last") == "b"
    app.find_entry.delete(0, "end")
    app.find_entry.insert(0, "zzz")
    assert not app.find_next()


def test_missing_header_screen_does_not_offer_create(root: tk.Tk, tmp_path: Path) -> None:
    vault = Vault.create(tmp_path / "vault", PW, PW)
    vault.save_note(Note(None, "t", "b"))
    (tmp_path / "vault" / "vault.json").unlink()
    app = make_app(root, tmp_path, Asker())
    assert app.screen == "missing"
    assert "볼트를 찾을 수 없습니다" in widget_text(root)
    assert not (tmp_path / "vault" / "vault.json").exists()


def test_find_entry_copy_is_guarded(root: tk.Tk, tmp_path: Path) -> None:
    app = unlocked_app(root, tmp_path, Asker())
    app.apply_settings(10, 5)
    app.show_find()
    app.find_entry.insert(0, "Secr3t")
    app.find_entry.selection_range(0, "end")
    app.find_entry.event_generate("<<Copy>>")
    pump(root)
    assert root.clipboard_get() == "Secr3t"
    pump(root, 5.3)
    with pytest.raises(tk.TclError):
        root.clipboard_get()


def test_lock_closes_open_dialogs(root: tk.Tk, tmp_path: Path) -> None:
    app = unlocked_app(root, tmp_path, Asker())
    app.open_settings()
    app.open_change_password()
    pump(root)
    assert len([w for w in root.winfo_children() if isinstance(w, tk.Toplevel)]) == 2
    app.lock()
    pump(root)
    assert [w for w in root.winfo_children() if isinstance(w, tk.Toplevel)] == []


def test_lock_during_rename_dialog_is_safe(root: tk.Tk, tmp_path: Path) -> None:
    asker = Asker()
    app = unlocked_app(root, tmp_path, asker)
    app.new_note()

    def lock_while_asking(kind: str, _title: str, _message: str) -> object:
        app.lock(auto=True)
        return "new title"

    app._ask = lock_while_asking
    app.rename_current()  # 예외 없이 끝나야 함
    assert app.screen == "unlock"


def test_rekey_incomplete_forces_lock(root: tk.Tk, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from securepad import vault as v

    app = unlocked_app(root, tmp_path, Asker(), notes=[Note(None, "t", "body")])
    monkeypatch.setattr(v.time, "sleep", lambda _s: None)
    monkeypatch.setattr(v, "_finish_rekey", lambda _r: (_ for _ in ()).throw(PermissionError("busy")))
    app.open_change_password()
    pump(root)
    dialog = next(w for w in root.winfo_children() if isinstance(w, tk.Toplevel))
    entries = [w for w in dialog.winfo_children()[0].winfo_children() if w.winfo_class() == "TEntry"]
    for entry, value in zip(entries, [PW, "new-password-123", "new-password-123"]):
        entry.insert(0, value)
    next(w for w in dialog.winfo_children()[0].winfo_children() if w.winfo_class() == "TButton").invoke()
    pump(root)
    monkeypatch.undo()
    assert app.screen == "unlock"
    assert "새 비밀번호로 다시 여세요" in app.form_error.cget("text")
    app.form_entries[0].insert(0, "new-password-123")
    app.form_submit()
    assert app.screen == "editor"
    assert [e.title for e in app.entries] == ["t"]


def test_auto_lock_keeps_renamed_empty_note(root: tk.Tk, tmp_path: Path) -> None:
    asker = Asker()
    app = unlocked_app(root, tmp_path, asker)
    app.new_note()
    asker.answers["askstring"] = "운영DB 접속정보"
    app.rename_current()
    app.lock(auto=True)
    titles = [e.title for e in Vault.unlock(tmp_path / "vault", PW).list_notes()]
    assert titles == ["운영DB 접속정보"]


def test_auto_lock_is_fail_closed_on_io_error(root: tk.Tk, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    app = unlocked_app(root, tmp_path, Asker(), notes=[Note(None, "t", "secret-aaa")], idle_check_ms=50)
    app.open_note(app.entries[0].id)
    tab = app.current_tab()[1]
    tab.text.insert("end", " edited")

    def broken(_self: Vault) -> list:
        raise PermissionError("antivirus")

    monkeypatch.setattr(Vault, "list_notes", broken)
    now = [1000.0]
    app.idle._clock = lambda: now[0]
    app.idle.touch()
    now[0] += 601
    pump(root, 0.3)
    assert app.screen == "unlock"
    assert "secret-aaa" not in widget_text(root)
    monkeypatch.undo()
    assert Vault.unlock(tmp_path / "vault", PW).load_note(tab.note.id).body == "secret-aaa edited"


def test_unlock_with_io_error_still_arms_auto_lock(root: tk.Tk, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    Vault.create(tmp_path / "vault", PW, PW).save_note(Note(None, "t", "b"))
    app = make_app(root, tmp_path, Asker(), idle_check_ms=50)

    def broken(_self: Vault) -> list:
        raise PermissionError("antivirus")

    monkeypatch.setattr(Vault, "list_notes", broken)
    app.form_entries[0].insert(0, PW)
    app.form_submit()
    assert app.screen == "editor"
    assert "읽지 못했습니다" in app.status.cget("text")
    now = [1000.0]
    app.idle._clock = lambda: now[0]
    app.idle.touch()
    now[0] += 601
    pump(root, 0.3)
    assert app.screen == "unlock"


def test_rekey_incomplete_keeps_unsaved_edits(root: tk.Tk, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from securepad import vault as v

    app = unlocked_app(root, tmp_path, Asker(), notes=[Note(None, "t", "original")])
    app.open_note(app.entries[0].id)
    tab = app.current_tab()[1]
    tab.text.insert("end", " UNSAVED-EDIT")
    pump(root)
    monkeypatch.setattr(v.time, "sleep", lambda _s: None)
    monkeypatch.setattr(v, "_finish_rekey", lambda _r: (_ for _ in ()).throw(PermissionError("busy")))
    app.open_change_password()
    pump(root)
    dialog = next(w for w in root.winfo_children() if isinstance(w, tk.Toplevel))
    body = dialog.winfo_children()[0]
    for entry, value in zip(
        [w for w in body.winfo_children() if w.winfo_class() == "TEntry"],
        [PW, "new-password-123", "new-password-123"],
    ):
        entry.insert(0, value)
    next(w for w in body.winfo_children() if w.winfo_class() == "TButton").invoke()
    pump(root)
    monkeypatch.undo()
    assert app.screen == "unlock"
    reopened = Vault.unlock(tmp_path / "vault", "new-password-123")
    assert reopened.load_note(tab.note.id).body == "original UNSAVED-EDIT"


def test_real_rename_dialog_closed_by_auto_lock(root: tk.Tk, tmp_path: Path) -> None:
    app = unlocked_app(root, tmp_path, Asker(), notes=[Note(None, "운영DB-제목", "b")])
    app.open_note(app.entries[0].id)
    app._ask = None  # 실제 대화상자 사용
    root.after(200, lambda: app.lock(auto=True))
    app.rename_current()  # 대화상자가 잠금으로 닫히면 돌아온다
    pump(root)
    assert app.screen == "unlock"
    assert [w for w in root.winfo_children() if isinstance(w, tk.Toplevel)] == []
    assert "운영DB-제목" not in widget_text(root)


def test_real_confirm_dialog_closed_by_auto_lock(root: tk.Tk, tmp_path: Path) -> None:
    app = unlocked_app(root, tmp_path, Asker(), notes=[Note(None, "운영DB-제목", "b")])
    app.open_note(app.entries[0].id)
    app._ask = None
    root.after(200, lambda: app.lock(auto=True))
    app.delete_current()
    pump(root)
    assert app.screen == "unlock"
    assert [w for w in root.winfo_children() if isinstance(w, tk.Toplevel)] == []
    assert len(Vault.unlock(tmp_path / "vault", PW).list_notes()) == 1


def test_auto_lock_discards_empty_new_note(root: tk.Tk, tmp_path: Path) -> None:
    app = unlocked_app(root, tmp_path, Asker())
    app.new_note()
    app.lock(auto=True)
    assert Vault.unlock(tmp_path / "vault", PW).list_notes() == []


def test_auto_lock_with_lone_surrogate_body(root: tk.Tk, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    app = unlocked_app(root, tmp_path, Asker(), idle_check_ms=50)
    app.new_note()
    tab = app.current_tab()[1]
    tab.text.insert("1.0", "secret-aaa\U0001F600")
    tab.text.delete("1.11")  # Tk 8.6: 이모지 절반 삭제
    pump(root)
    now = [1000.0]
    app.idle._clock = lambda: now[0]
    app.idle.touch()
    now[0] += 601
    pump(root, 0.3)
    assert app.screen == "unlock"
    assert "secret-aaa" not in widget_text(root)


def test_auto_lock_even_if_save_raises_unexpected(root: tk.Tk, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    app = unlocked_app(root, tmp_path, Asker(), idle_check_ms=50)
    app.new_note()
    app.current_tab()[1].text.insert("1.0", "secret-bbb")

    def boom(_self: Vault, _note: Note) -> Note:
        raise RuntimeError("unexpected")

    monkeypatch.setattr(Vault, "save_note", boom)
    now = [1000.0]
    app.idle._clock = lambda: now[0]
    app.idle.touch()
    now[0] += 601
    pump(root, 0.3)
    assert app.screen == "unlock"
    assert "secret-bbb" not in widget_text(root)
    assert app.pending_warning


def _toplevels(root: tk.Tk) -> list:
    return [w for w in root.winfo_children() if isinstance(w, tk.Toplevel) and w.winfo_exists()]


@pytest.mark.parametrize(("key", "expected"), [("<Return>", True), ("<Escape>", False)])
def test_confirm_dialog_keyboard(root: tk.Tk, tmp_path: Path, key: str, expected: bool) -> None:
    app = unlocked_app(root, tmp_path, Asker())
    app._ask = None
    result = []

    def press() -> None:
        # OS 포커스와 무관하게 대화상자 창에 키를 보낸다 (Windows는 백그라운드 창에 포커스를 주지 않음)
        _toplevels(root)[0].event_generate(key)

    root.after(300, press)
    result.append(app._confirm("askyesno", "t", "진행할까요?"))
    assert result == [expected]
    assert _toplevels(root) == []


def test_confirm_dialog_focuses_first_button(root: tk.Tk, tmp_path: Path) -> None:
    app = unlocked_app(root, tmp_path, Asker())
    app._ask = None
    seen = []

    def check() -> None:
        dialog = _toplevels(root)[0]
        try:
            widget = dialog.focus_lastfor()  # 창이 활성화되면 초점을 받을 위젯
            seen.append(str(widget.cget("text")) if widget.winfo_class() == "TButton" else widget.winfo_class())
        finally:
            dialog.event_generate("<Escape>")

    root.after(300, check)
    app._confirm("askyesnocancel", "t", "저장할까요?")
    assert seen == ["예"]


def test_shortcuts_blocked_while_modal_open(root: tk.Tk, tmp_path: Path) -> None:
    app = unlocked_app(root, tmp_path, Asker())
    app.new_note()
    app._ask = None
    counts = []

    def during() -> None:
        before = len(app.tabs)
        app._shortcut(app.new_note)
        app._shortcut(app.rename_current)
        counts.append((before, len(app.tabs), len(_toplevels(root))))
        _toplevels(root)[0].event_generate("<Escape>")

    root.after(300, during)
    app.rename_current()
    assert counts == [(1, 1, 1)]


def test_delete_from_list_with_delete_key(root: tk.Tk, tmp_path: Path) -> None:
    asker = Asker()
    asker.answers["askyesno"] = True
    app = unlocked_app(root, tmp_path, asker, notes=[Note(None, "a", "1"), Note(None, "b", "2")])
    target = app.entries[0]
    app.open_note(target.id)  # 열린 탭도 함께 닫혀야 함
    app.note_list.selection_set(0)
    # Windows는 같은 프로세스에서 두 번째로 만든 창에 키보드 포커스를 주지 않아 키 이벤트가 전달되지 않는다.
    # 그래서 Delete 키 바인딩이 있는지 확인하고, 바인딩이 부르는 경로를 직접 실행한다.
    assert app.note_list.bind("<Delete>")
    app.delete_selected()
    pump(root)
    assert [e.title for e in app.entries] == [t for t in ("a", "b") if t != target.title]
    assert app._tab_for_note(target.id) is None
    assert not (tmp_path / "vault" / f"{target.id}.snote").exists()


def test_delete_from_list_cancel_keeps_note(root: tk.Tk, tmp_path: Path) -> None:
    asker = Asker()
    asker.answers["askyesno"] = False
    app = unlocked_app(root, tmp_path, asker, notes=[Note(None, "a", "1")])
    app.note_list.selection_set(0)
    app.delete_selected()
    assert len(app.entries) == 1


def test_context_menu_offers_delete(root: tk.Tk, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    asker = Asker()
    asker.answers["askyesno"] = True
    app = unlocked_app(root, tmp_path, asker, notes=[Note(None, "a", "1")])
    pump(root)
    popups = []
    # Windows의 tk_popup은 메뉴가 닫힐 때까지 돌아오지 않으므로 띄우는 동작만 기록한다
    monkeypatch.setattr(tk.Menu, "tk_popup", lambda self, x, y, entry="": popups.append((x, y)))
    app.note_list.event_generate("<Button-3>", x=10, y=5, rootx=50, rooty=50)
    assert popups == [(50, 50)]
    labels = [app.list_menu.entrycget(i, "label") for i in range(app.list_menu.index("end") + 1)]
    assert labels == ["열기", "삭제"]
    app.list_menu.invoke(1)
    pump(root)
    assert app.entries == []


def test_corrupted_note_can_be_deleted_from_list(root: tk.Tk, tmp_path: Path) -> None:
    vault = Vault.create(tmp_path / "vault", PW, PW)
    bad = vault.save_note(Note(None, "bad", "x"))
    path = tmp_path / "vault" / f"{bad.id}.snote"
    path.write_bytes(path.read_bytes()[:-1] + b"\x00")
    asker = Asker()
    asker.answers["askyesno"] = True
    app = make_app(root, tmp_path, asker)
    app.form_entries[0].insert(0, PW)
    app.form_submit()
    assert app.entries[0].corrupted
    app.note_list.selection_set(0)
    app.delete_selected()
    assert app.entries == []
    assert not path.exists()


def test_delete_unsaved_new_note_closes_tab(root: tk.Tk, tmp_path: Path) -> None:
    asker = Asker()
    asker.answers["askyesno"] = True
    app = unlocked_app(root, tmp_path, asker)
    app.new_note()
    app.delete_current()
    assert app.tabs == {}


def _click_tab_x(root: tk.Tk, app: App, index: int) -> bool:
    """index번 탭의 x 요소 좌표를 찾아 클릭한다. 찾으면 True."""
    nb = app.notebook
    pump(root)
    for y in range(1, 40):
        for x in range(1, nb.winfo_width()):
            if "close" in nb.identify(x, y) and nb.index(f"@{x},{y}") == index:
                nb.event_generate("<ButtonPress-1>", x=x, y=y)
                nb.event_generate("<ButtonRelease-1>", x=x, y=y)
                pump(root)
                return True
    return False


def test_tab_has_x_and_delete_choice_deletes(root: tk.Tk, tmp_path: Path) -> None:
    asker = Asker()
    asker.answers["tabclose"] = "delete"
    app = unlocked_app(root, tmp_path, asker, notes=[Note(None, "a", "1")])
    note_id = app.entries[0].id
    app.open_note(note_id)
    assert _click_tab_x(root, app, 0)
    assert asker.calls[-1][0] == "tabclose"
    assert app.tabs == {}
    assert app.entries == []
    assert not (tmp_path / "vault" / f"{note_id}.snote").exists()


def test_tab_x_close_only_keeps_note(root: tk.Tk, tmp_path: Path) -> None:
    asker = Asker()
    asker.answers["tabclose"] = "close"
    app = unlocked_app(root, tmp_path, asker, notes=[Note(None, "a", "1")])
    app.open_note(app.entries[0].id)
    assert _click_tab_x(root, app, 0)
    assert app.tabs == {}
    assert [e.title for e in app.entries] == ["a"]


def test_tab_x_cancel_keeps_tab(root: tk.Tk, tmp_path: Path) -> None:
    asker = Asker()
    asker.answers["tabclose"] = None
    app = unlocked_app(root, tmp_path, asker, notes=[Note(None, "a", "1")])
    app.open_note(app.entries[0].id)
    assert _click_tab_x(root, app, 0)
    assert len(app.tabs) == 1


def test_tab_x_close_dirty_asks_to_save(root: tk.Tk, tmp_path: Path) -> None:
    asker = Asker()
    asker.answers["tabclose"] = "close"
    asker.answers["askyesnocancel"] = True
    app = unlocked_app(root, tmp_path, asker)
    app.new_note()
    app.current_tab()[1].text.insert("1.0", "keep me")
    pump(root)
    assert _click_tab_x(root, app, 0)
    assert app.tabs == {}
    note = app.entries[0]
    assert Vault.unlock(tmp_path / "vault", PW).load_note(note.id).body == "keep me"


def test_tab_x_untouched_new_note_closes_without_asking(root: tk.Tk, tmp_path: Path) -> None:
    asker = Asker()
    app = unlocked_app(root, tmp_path, asker)
    app.new_note()
    assert _click_tab_x(root, app, 0)
    assert app.tabs == {}
    assert all(kind != "tabclose" for kind, _ in asker.calls)


def test_tab_x_dialog_real_buttons(root: tk.Tk, tmp_path: Path) -> None:
    app = unlocked_app(root, tmp_path, Asker())
    app._ask = None
    labels = []

    def look() -> None:
        dialog = _toplevels(root)[0]
        buttons = [w for w in dialog.winfo_children()[0].winfo_children()[1].winfo_children()]
        labels.extend(b.cget("text") for b in buttons)
        dialog.event_generate("<Escape>")

    root.after(300, look)
    assert app._confirm("tabclose", "t", "이 노트를 어떻게 할까요?") is None
    assert labels == ["삭제", "닫기만", "취소"]
