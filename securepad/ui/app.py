"""tkinter 편집기 화면: 볼트 생성 / 잠금 해제 / 탭 편집기."""
from __future__ import annotations

import re
import sys
import tkinter as tk
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from tkinter import messagebox, ttk

from securepad import settings as settings_mod
from securepad.clipboard import ClipboardBackend, ClipboardGuard, default_backend
from securepad.idle import IdleTimer
from securepad.instance_lock import AlreadyRunning, InstanceLock
from securepad.ui import textsearch
from securepad.vault import (
    Corrupted,
    Note,
    NoteEntry,
    RekeyIncomplete,
    Vault,
    VaultError,
    has_orphan_notes,
    is_vault,
)

APP_TITLE = "보안 노트패드"
EMPTY_HINT = "노트가 없습니다. Ctrl+N으로 새 노트를 만드세요."
IDLE_CHECK_MS = 5000
DIALOG_BUTTONS: dict[str, tuple[tuple[str, object], ...]] = {
    "askyesno": (("예", True), ("아니요", False)),
    "askyesnocancel": (("예", True), ("아니요", False), ("취소", None)),
    "showerror": (("확인", None),),
    "tabclose": (("삭제", "delete"), ("닫기만", "close"), ("취소", None)),
}
TAB_STYLE = "Closable.TNotebook"


def _x_image(master: tk.Misc, color: str) -> tk.PhotoImage:
    """탭 이름 옆에 그릴 12x12 x 아이콘."""
    image = tk.PhotoImage(master=master, width=12, height=12)
    for i in range(2, 10):
        for x in (i, i + 1, 11 - i, 10 - i):  # 두 대각선, 2픽셀 굵기
            if 2 <= x <= 9:
                image.put(color, (x, i))
    return image


def _install_closable_tab_style(root: tk.Misc) -> list[tk.PhotoImage]:
    """ttk.Notebook 탭에 x(close) 요소를 붙인다. 이미지 참조를 돌려준다 (GC 방지)."""
    images = [_x_image(root, "#666666"), _x_image(root, "#b00020"), _x_image(root, "#7a0016")]
    style = ttk.Style(root)
    try:
        style.element_create(
            "close", "image", images[0],
            ("active", "pressed", "!disabled", images[2]),
            ("active", "!disabled", images[1]),
            border=6, sticky="",
        )
    except tk.TclError:
        pass  # 이미 만들어져 있음
    style.layout(TAB_STYLE, [(f"{TAB_STYLE}.client", {"sticky": "nswe"})])
    style.layout(f"{TAB_STYLE}.Tab", [
        (f"{TAB_STYLE}.tab", {"sticky": "nswe", "children": [
            (f"{TAB_STYLE}.padding", {"side": "top", "sticky": "nswe", "children": [
                (f"{TAB_STYLE}.focus", {"side": "top", "sticky": "nswe", "children": [
                    (f"{TAB_STYLE}.label", {"side": "left", "sticky": ""}),
                    (f"{TAB_STYLE}.close", {"side": "left", "sticky": ""}),
                ]}),
            ]}),
        ]}),
    ])
    return images
IO_ERROR = "파일을 읽거나 쓰지 못했습니다. 폴더 권한이나 다른 프로그램(백신 등)이 파일을 쓰고 있는지 확인하세요"


@dataclass
class Tab:
    note: Note
    text: tk.Text
    dirty: bool = False


def _editor_font() -> tuple[str, int] | str:
    return ("Consolas", 11) if sys.platform == "win32" else "TkFixedFont"


class App:
    def __init__(
        self,
        root: tk.Tk,
        vault_dir: Path,
        settings_path: Path,
        clipboard_backend: ClipboardBackend | None = None,
        idle_check_ms: int = IDLE_CHECK_MS,
        ask: Callable[..., object] | None = None,
    ) -> None:
        self.root = root
        self.vault_dir = vault_dir
        self.settings_path = settings_path
        self.settings = settings_mod.load(settings_path)
        self.vault: Vault | None = None
        self.tabs: dict[str, Tab] = {}  # notebook 탭 위젯 이름 -> Tab
        self.entries: list[NoteEntry] = []
        self.pending_warning: str | None = None
        self._idle_check_ms = idle_check_ms
        self._idle_job: str | None = None
        self._ask = ask  # 테스트에서 대화상자를 대신할 수 있게
        self.idle = IdleTimer(self.settings.lock_minutes * 60)
        self.clipboard = ClipboardGuard(
            clipboard_backend or default_backend(root),
            lambda ms, fn: root.after(ms, fn),
            self.settings.clipboard_seconds,
            on_fail=self._clipboard_failed,
        )
        self._content: ttk.Frame | None = None
        self._dialogs: list[tk.Toplevel] = []
        self._surrogates = self._detect_surrogates()

        root.title(APP_TITLE)
        root.geometry("1000x640")
        root.minsize(640, 400)
        root.protocol("WM_DELETE_WINDOW", self.quit)
        for sequence in ("<Key>", "<Button>", "<Motion>", "<MouseWheel>"):
            root.bind_all(sequence, lambda _e: self.idle.touch(), add="+")

        if is_vault(vault_dir):
            self.show_unlock()
        elif has_orphan_notes(vault_dir):
            self.show_missing_header()
        else:
            self.show_setup()

    def _clipboard_failed(self) -> None:
        message = "클립보드를 지우지 못했습니다. 다른 프로그램이 클립보드를 쓰고 있습니다. 직접 다른 내용을 복사해 덮어쓰세요"
        if self.screen == "editor":
            self._set_status(message)
        elif self.screen == "unlock" and self.form_error.winfo_exists():
            self.form_error.config(text=message)

    def _detect_surrogates(self) -> bool:
        """Tk가 BMP 밖 문자(이모지)를 2칸으로 세는지 확인한다 (Tcl 8.6은 2칸)."""
        probe = tk.Text(self.root)
        probe.insert("1.0", "\U0001F600")
        wide = probe.index("1.end") == "1.2"
        probe.destroy()
        return wide

    # ---- 공통 ---------------------------------------------------------------
    def _reset_content(self) -> ttk.Frame:
        if self._content is not None:
            self._content.destroy()
        self._set_menu(tk.Menu(self.root))
        self._content = ttk.Frame(self.root, padding=0)
        self._content.pack(fill="both", expand=True)
        return self._content

    def _modal(self, title: str, build: Callable[[ttk.Frame, Callable[[object], None]], object]) -> object:
        """잠금 시 함께 닫히는 자체 대화상자. 닫히면(잠금 포함) None을 돌려준다."""
        dialog = self._new_dialog(title)
        result: list[object] = [None]

        def finish(value: object) -> None:
            result[0] = value
            dialog.destroy()

        body = ttk.Frame(dialog, padding=16)
        body.pack()
        cancel_value = build(body, finish)
        dialog.protocol("WM_DELETE_WINDOW", lambda: finish(cancel_value))
        dialog.bind("<Escape>", lambda _e: finish(cancel_value))
        try:
            dialog.wait_visibility()
            dialog.grab_set()
            # Windows는 다른 창에 있던 포커스를 새 창으로 넘겨주지 않을 수 있어 강제로 가져온다
            target = getattr(body, "initial_focus", None) or dialog
            target.focus_force()
        except tk.TclError:
            pass  # 보이기 전에 닫힘(잠금 등)
        if dialog.winfo_exists():
            self.root.wait_window(dialog)
        return result[0]

    def _confirm(self, kind: str, title: str, message: str) -> object:
        if self._ask is not None:
            return self._ask(kind, title, message)

        def build(body: ttk.Frame, finish: Callable[[object], None]) -> None:
            ttk.Label(body, text=message, wraplength=360, justify="left").pack(pady=(0, 12))
            row = ttk.Frame(body)
            row.pack()
            buttons = DIALOG_BUTTONS[kind]
            for i, (label, value) in enumerate(buttons):
                button = ttk.Button(row, text=label, command=lambda v=value: finish(v))
                button.pack(side="left", padx=4)
                # 초점이 있는 버튼의 Enter는 그 버튼 값. "break"로 창 전체 Enter(첫 버튼)와 겹치지 않게 한다
                button.bind("<Return>", lambda _e, v=value: (finish(v), "break")[1])
                if i == 0:
                    body.initial_focus = button  # type: ignore[attr-defined]
            body.winfo_toplevel().bind("<Return>", lambda _e: finish(buttons[0][1]))  # Enter = 첫 버튼(예/확인)
            return buttons[-1][1]  # Escape·창 닫기 = 마지막 버튼(취소/아니요/확인)

        return self._modal(title, build)

    def _error(self, message: str) -> None:
        self._confirm("showerror", APP_TITLE, message)

    def _password_form(self, heading: str, labels: list[str], button: str, on_submit: Callable[..., None]) -> None:
        frame = self._reset_content()
        box = ttk.Frame(frame, padding=24)
        box.place(relx=0.5, rely=0.42, anchor="center")
        ttk.Label(box, text=heading, font=("TkDefaultFont", 14, "bold")).grid(row=0, column=0, columnspan=2, pady=(0, 12))
        entries: list[ttk.Entry] = []
        for i, label in enumerate(labels, start=1):
            ttk.Label(box, text=label).grid(row=i, column=0, sticky="e", padx=(0, 8), pady=4)
            entry = ttk.Entry(box, show="•", width=32)
            entry.grid(row=i, column=1, pady=4)
            entries.append(entry)
        self.form_error = ttk.Label(box, text="", foreground="#b00020")
        self.form_error.grid(row=len(labels) + 1, column=0, columnspan=2, pady=(6, 0))

        def submit(_event: object = None) -> None:
            self.root.config(cursor="watch")
            self.root.update_idletasks()
            try:
                on_submit(*[e.get() for e in entries])
            except (VaultError, OSError) as exc:
                if not self.form_error.winfo_exists():
                    raise
                self.form_error.config(text=str(exc) if isinstance(exc, VaultError) else IO_ERROR)
                for e in entries:
                    e.delete(0, "end")
                entries[0].focus_set()
            finally:
                self.root.config(cursor="")

        ttk.Button(box, text=button, command=submit).grid(row=len(labels) + 2, column=0, columnspan=2, pady=(12, 0))
        for e in entries:
            e.bind("<Return>", submit)
        entries[0].focus_set()
        self.form_entries = entries
        self.form_submit = submit

    # ---- 볼트 생성 / 잠금 해제 ----------------------------------------------
    def show_setup(self) -> None:
        self.screen = "setup"
        self._password_form(
            "새 볼트 만들기",
            ["마스터 비밀번호 (10자 이상)", "비밀번호 확인"],
            "볼트 만들기",
            self._create_vault,
        )

    def _create_vault(self, password: str, confirm: str) -> None:
        self.vault = Vault.create(self.vault_dir, password, confirm)
        self.show_editor()

    def show_missing_header(self) -> None:
        self.screen = "missing"
        frame = self._reset_content()
        ttk.Label(
            frame,
            text="볼트를 찾을 수 없습니다.\n\n이 폴더에 노트 파일은 있지만 vault.json이 없습니다.\n"
            "백업에서 vault.json을 복원한 뒤 다시 실행하세요.\n(새 볼트를 만들면 기존 노트를 열 수 없게 되므로 만들지 않습니다.)",
            justify="center",
            padding=24,
        ).place(relx=0.5, rely=0.42, anchor="center")

    def show_unlock(self) -> None:
        self.screen = "unlock"
        self._stop_idle_check()
        self._password_form("볼트 잠금 해제", ["마스터 비밀번호"], "잠금 해제", self._unlock)

    def _unlock(self, password: str) -> None:
        self.vault = Vault.unlock(self.vault_dir, password)
        self.show_editor()
        if self.pending_warning:
            warning, self.pending_warning = self.pending_warning, None
            self._error(warning)

    # ---- 편집기 ---------------------------------------------------------------
    def show_editor(self) -> None:
        self.screen = "editor"
        self.tabs.clear()
        frame = self._reset_content()
        self._build_menu()

        panes = ttk.PanedWindow(frame, orient="horizontal")
        panes.pack(fill="both", expand=True)

        left = ttk.Frame(panes, padding=(6, 6, 0, 6))
        ttk.Label(left, text="노트").pack(anchor="w")
        self.note_list = tk.Listbox(left, activestyle="none", exportselection=False, width=28)
        self.note_list.pack(fill="both", expand=True)
        self.note_list.bind("<<ListboxSelect>>", self._on_list_select)
        self.note_list.bind("<Delete>", lambda _e: (self.delete_selected(), "break")[1])
        self.note_list.bind("<Button-3>", self._show_list_menu)
        ttk.Label(left, text="노트를 오른쪽 클릭하면 삭제할 수 있습니다", foreground="#666").pack(anchor="w", pady=(4, 0))
        panes.add(left, weight=1)

        right = ttk.Frame(panes, padding=6)
        self._tab_images = _install_closable_tab_style(self.root)
        self.notebook = ttk.Notebook(right, style=TAB_STYLE)
        self._pressed_tab: int | None = None
        self.notebook.bind("<ButtonPress-1>", self._on_tab_press, add="+")
        self.notebook.bind("<ButtonRelease-1>", self._on_tab_release, add="+")
        self.notebook.pack(fill="both", expand=True)
        self.empty_label = ttk.Label(right, text=EMPTY_HINT, foreground="#666")
        self.find_bar = ttk.Frame(right)
        ttk.Label(self.find_bar, text="찾기").pack(side="left")
        self.find_entry = ttk.Entry(self.find_bar, width=30)
        self.find_entry.pack(side="left", padx=4)
        self.find_entry.bind("<Return>", lambda _e: self.find_next())
        self.find_entry.bind("<Escape>", lambda _e: self.hide_find())
        self.find_entry.bind("<<Copy>>", lambda _e: self._copy_entry(self.find_entry, cut=False))
        self.find_entry.bind("<<Cut>>", lambda _e: self._copy_entry(self.find_entry, cut=True))
        ttk.Button(self.find_bar, text="다음", command=self.find_next).pack(side="left")
        ttk.Button(self.find_bar, text="닫기", command=self.hide_find).pack(side="left", padx=4)
        panes.add(right, weight=4)

        self.status = ttk.Label(frame, text="", anchor="w", padding=(6, 2))
        self.status.pack(fill="x", side="bottom")

        keys = {
            "<Control-n>": self.new_note,
            "<Control-s>": self.save_current,
            "<Control-w>": self.close_current_tab,
            "<Control-f>": self.show_find,
            "<Control-l>": self.lock,
            "<F2>": self.rename_current,
        }
        for seq, fn in keys.items():
            frame.bind_all(seq, lambda _e, fn=fn: self._shortcut(fn))
        frame.bind("<Destroy>", lambda _e: [self.root.unbind_all(s) for s in keys], add="+")

        self.idle.timeout_seconds = self.settings.lock_minutes * 60
        self.idle.touch()
        self._schedule_idle_check()  # 목록 읽기가 실패해도 자동 잠금은 먼저 켜 둔다
        self.refresh_list()

    def _shortcut(self, fn: Callable[[], object]) -> str:
        """대화상자가 떠 있는 동안에는 잠금(Ctrl+L) 외 단축키를 막는다."""
        modal_open = any(d.winfo_exists() for d in self._dialogs)
        if not modal_open or fn == self.lock:
            fn()
        return "break"

    def _build_menu(self) -> None:
        menu = tk.Menu(self.root)
        file_menu = tk.Menu(menu, tearoff=False)
        file_menu.add_command(label="새 노트", accelerator="Ctrl+N", command=self.new_note)
        file_menu.add_command(label="저장", accelerator="Ctrl+S", command=self.save_current)
        file_menu.add_command(label="모두 저장", command=self.save_all)
        file_menu.add_command(label="제목 변경", accelerator="F2", command=self.rename_current)
        file_menu.add_command(label="탭 닫기", accelerator="Ctrl+W", command=self.close_current_tab)
        file_menu.add_command(label="현재 노트 삭제", command=self.delete_current)
        file_menu.add_separator()
        file_menu.add_command(label="잠금", accelerator="Ctrl+L", command=self.lock)
        file_menu.add_command(label="종료", command=self.quit)
        menu.add_cascade(label="파일", menu=file_menu)
        edit_menu = tk.Menu(menu, tearoff=False)
        edit_menu.add_command(label="찾기", accelerator="Ctrl+F", command=self.show_find)
        menu.add_cascade(label="편집", menu=edit_menu)
        settings_menu = tk.Menu(menu, tearoff=False)
        settings_menu.add_command(label="설정…", command=self.open_settings)
        settings_menu.add_command(label="마스터 비밀번호 변경…", command=self.open_change_password)
        menu.add_cascade(label="설정", menu=settings_menu)
        self._set_menu(menu)

    def _set_menu(self, menu: tk.Menu) -> None:
        old = getattr(self, "_menu", None)
        self.root.config(menu=menu)
        self._menu = menu
        if old is not None:
            old.destroy()

    def _set_status(self, message: str) -> None:
        if self.screen == "editor":
            self.status.config(text=message)

    def refresh_list(self) -> None:
        if self.vault is None or self.vault.is_locked:
            return
        try:
            self.entries = self.vault.list_notes()
        except OSError:
            self._set_status(f"노트 목록을 읽지 못했습니다. {IO_ERROR}")
            return
        self.note_list.delete(0, "end")
        for entry in self.entries:
            self.note_list.insert("end", entry.title or "(제목 없음)")
            if entry.corrupted:
                self.note_list.itemconfig("end", foreground="#b00020")
        self._update_empty_state()

    def _update_empty_state(self) -> None:
        if not self.entries and not self.tabs:
            self.empty_label.place(relx=0.5, rely=0.4, anchor="center")
        else:
            self.empty_label.place_forget()

    # ---- 탭 -------------------------------------------------------------------
    def _tab_for_note(self, note_id: str) -> str | None:
        for name, tab in self.tabs.items():
            if tab.note.id == note_id:
                return name
        return None

    def current_tab(self) -> tuple[str, Tab] | None:
        name = self.notebook.select()
        return (name, self.tabs[name]) if name in self.tabs else None

    def _label(self, tab: Tab) -> str:
        title = tab.note.title or "(제목 없음)"
        label = f"{title} *" if tab.dirty else title
        return f"{label}  "  # 탭 x 버튼과 간격

    def _refresh_tab_label(self, name: str) -> None:
        self.notebook.tab(name, text=self._label(self.tabs[name]))

    def open_tab(self, note: Note, dirty: bool = False) -> str:
        container = ttk.Frame(self.notebook)
        text = tk.Text(container, wrap="none", undo=True, font=_editor_font())
        yscroll = ttk.Scrollbar(container, orient="vertical", command=text.yview)
        xscroll = ttk.Scrollbar(container, orient="horizontal", command=text.xview)
        text.configure(yscrollcommand=yscroll.set, xscrollcommand=xscroll.set)
        text.grid(row=0, column=0, sticky="nsew")
        yscroll.grid(row=0, column=1, sticky="ns")
        xscroll.grid(row=1, column=0, sticky="ew")
        container.rowconfigure(0, weight=1)
        container.columnconfigure(0, weight=1)
        text.insert("1.0", note.body)
        text.edit_reset()
        text.edit_modified(False)
        text.tag_configure("found", background="#ffe08a")

        self.notebook.add(container, text="")
        name = str(container)
        self.tabs[name] = Tab(note=note, text=text, dirty=dirty)
        self._refresh_tab_label(name)
        text.bind("<<Modified>>", lambda _e, n=name: self._on_modified(n))
        text.bind("<<Copy>>", lambda _e: self.copy_selection(cut=False))
        text.bind("<<Cut>>", lambda _e: self.copy_selection(cut=True))
        self.notebook.select(name)
        text.focus_set()
        self._update_empty_state()
        return name

    def _on_modified(self, name: str) -> None:
        tab = self.tabs.get(name)
        if tab is None or not tab.text.edit_modified():
            return
        tab.text.edit_modified(False)
        if not tab.dirty:
            tab.dirty = True
            self._refresh_tab_label(name)

    def _on_list_select(self, _event: object = None) -> None:
        selection = self.note_list.curselection()
        if selection:
            self.open_note(self.entries[selection[0]].id)

    def open_note(self, note_id: str) -> None:
        existing = self._tab_for_note(note_id)
        if existing:
            self.notebook.select(existing)
            return
        assert self.vault is not None
        try:
            note = self.vault.load_note(note_id)
        except Corrupted:
            self._error("이 노트 파일이 손상되어 열 수 없습니다. 다른 노트에는 영향이 없습니다.")
            return
        except VaultError as exc:
            self._error(str(exc))
            return
        except OSError:
            self._error(IO_ERROR)
            return
        self.open_tab(note)

    def new_note(self) -> None:
        count = sum(1 for t in self.tabs.values() if t.note.id is None) + 1
        self.open_tab(Note(id=None, title=f"새 노트 {count}", body=""), dirty=True)

    def _save_tab(self, name: str) -> None:
        assert self.vault is not None
        tab = self.tabs[name]
        tab.note.body = tab.text.get("1.0", "end-1c")
        tab.note = self.vault.save_note(tab.note)
        tab.dirty = False
        self._refresh_tab_label(name)

    def save_current(self) -> None:
        current = self.current_tab()
        if current is None:
            return
        try:
            self._save_tab(current[0])
        except VaultError as exc:
            self._error(f"저장하지 못했습니다: {exc}")
            return
        except OSError:
            self._error(f"저장하지 못했습니다. {IO_ERROR}")
            return
        self.refresh_list()
        self._set_status("암호화해 저장했습니다")

    @staticmethod
    def _is_untouched_new(tab: Tab) -> bool:
        return (
            tab.note.id is None
            and not tab.text.get("1.0", "end-1c")
            and re.fullmatch(r"새 노트 \d+", tab.note.title) is not None
        )

    def save_all(self) -> list[str]:
        """저장에 실패한 노트 제목 목록을 돌려준다."""
        failed = []
        for name, tab in list(self.tabs.items()):
            if self._is_untouched_new(tab):
                continue  # 제목도 본문도 손대지 않은 새 노트는 버린다
            if tab.dirty:
                try:
                    self._save_tab(name)
                except Exception:  # noqa: BLE001 - 잠금이 어떤 저장 오류에도 막히지 않도록 모두 실패로 기록
                    failed.append(tab.note.title)
        if self.screen == "editor" and self.vault and not self.vault.is_locked:
            self.refresh_list()
        return failed

    def _confirm_discard(self, tabs: list[Tab]) -> bool:
        """미저장 탭이 있으면 저장 여부를 묻는다. 진행해도 되면 True."""
        dirty = [t for t in tabs if t.dirty]
        if not dirty:
            return True
        answer = self._confirm(
            "askyesnocancel",
            APP_TITLE,
            f"저장하지 않은 노트가 {len(dirty)}개 있습니다. 저장할까요?",
        )
        if answer is None:
            return False
        if answer:
            for name, tab in list(self.tabs.items()):
                if tab in dirty:
                    try:
                        self._save_tab(name)
                    except (OSError, VaultError):
                        self._error(f"저장하지 못했습니다. {IO_ERROR}")
                        return False
        return True

    def _on_tab_press(self, event: tk.Event) -> str | None:
        if "close" not in self.notebook.identify(event.x, event.y):
            return None
        self._pressed_tab = self.notebook.index(f"@{event.x},{event.y}")
        self.notebook.state(["pressed"])
        return "break"

    def _on_tab_release(self, event: tk.Event) -> None:
        pressed, self._pressed_tab = self._pressed_tab, None
        if pressed is None or not self.notebook.winfo_exists():
            return
        self.notebook.state(["!pressed"])
        if "close" not in self.notebook.identify(event.x, event.y):
            return
        if self.notebook.index(f"@{event.x},{event.y}") == pressed:
            self.on_tab_x(self.notebook.tabs()[pressed])

    def on_tab_x(self, name: str) -> None:
        """탭 x: 삭제 / 닫기만 / 취소를 고르게 한다."""
        tab = self.tabs.get(name)
        if tab is None:
            return
        if self._is_untouched_new(tab):
            self._close_tab_now(name)  # 아무것도 안 쓴 새 노트는 묻지 않고 닫는다
            return
        choice = self._confirm(
            "tabclose",
            APP_TITLE,
            "이 노트를 어떻게 할까요?\n삭제하면 되돌릴 수 없습니다.",
        )
        if name not in self.tabs:
            return  # 대화상자가 떠 있는 동안 잠김
        if choice == "delete":
            if tab.note.id is None:
                self._close_tab_now(name)
            else:
                self._delete_now(tab.note.id)
        elif choice == "close" and self._confirm_discard([tab]) and name in self.tabs:
            self._close_tab_now(name)
            self.refresh_list()

    def close_current_tab(self) -> None:
        current = self.current_tab()
        if current is None:
            return
        name, tab = current
        if not self._confirm_discard([tab]) or name not in self.tabs:
            return  # 취소했거나 대화상자가 떠 있는 동안 잠김
        self.notebook.forget(name)
        self.root.nametowidget(name).destroy()
        del self.tabs[name]
        self.refresh_list()

    def rename_current(self) -> None:
        current = self.current_tab()
        if current is None:
            return
        name, tab = current
        if self._ask is not None:
            new_title = self._ask("askstring", "제목 변경", tab.note.title)
        else:

            def build(body: ttk.Frame, finish: Callable[[object], None]) -> None:
                ttk.Label(body, text="새 제목").pack(anchor="w")
                entry = ttk.Entry(body, width=36)
                entry.insert(0, tab.note.title)
                entry.select_range(0, "end")
                entry.pack(pady=(4, 10))
                body.initial_focus = entry  # type: ignore[attr-defined]
                entry.bind("<Return>", lambda _e: finish(entry.get()))
                entry.bind("<Escape>", lambda _e: finish(None))
                ttk.Button(body, text="확인", command=lambda: finish(entry.get())).pack()

            new_title = self._modal("제목 변경", build)
        if name not in self.tabs:
            return  # 대화상자가 떠 있는 동안 잠김
        if new_title is None or not str(new_title).strip() or new_title == tab.note.title:
            return
        tab.note.title = str(new_title).strip()
        tab.dirty = True
        self._refresh_tab_label(name)

    def delete_current(self) -> None:
        current = self.current_tab()
        if current is None:
            return
        name, tab = current
        if tab.note.id is None:
            # 저장한 적 없는 새 노트: 파일이 없으므로 탭만 닫는다
            if self._confirm("askyesno", APP_TITLE, "저장하지 않은 새 노트를 삭제할까요?") and name in self.tabs:
                self._close_tab_now(name)
            return
        self.delete_note(tab.note.id)

    def delete_selected(self) -> None:
        """노트 목록에서 선택한 노트를 지운다 (Delete 키, 오른쪽 클릭 메뉴)."""
        selection = self.note_list.curselection()
        if selection:
            self.delete_note(self.entries[selection[0]].id)

    def delete_note(self, note_id: str) -> None:
        if not self._confirm("askyesno", APP_TITLE, "선택한 노트를 삭제할까요? 되돌릴 수 없습니다."):
            return
        self._delete_now(note_id)

    def _delete_now(self, note_id: str) -> None:
        if self.vault is None:
            return  # 대화상자가 떠 있는 동안 잠김
        try:
            self.vault.delete_note(note_id)
        except VaultError as exc:
            self._error(str(exc))
            return
        except OSError:
            self._error(IO_ERROR)
            return
        open_tab = self._tab_for_note(note_id)
        if open_tab is not None:
            self._close_tab_now(open_tab)
        self.refresh_list()
        self._set_status("노트를 삭제했습니다")

    def _close_tab_now(self, name: str) -> None:
        self.notebook.forget(name)
        self.root.nametowidget(name).destroy()
        del self.tabs[name]
        self._update_empty_state()

    def _show_list_menu(self, event: tk.Event) -> str:
        index = self.note_list.nearest(event.y)
        if index < 0 or index >= len(self.entries):
            return "break"
        self.note_list.selection_clear(0, "end")
        self.note_list.selection_set(index)
        self.note_list.activate(index)
        note_id = self.entries[index].id
        menu = tk.Menu(self.root, tearoff=False)
        menu.add_command(label="열기", command=lambda: self.open_note(note_id))
        menu.add_command(label="삭제", accelerator="Del", command=lambda: self.delete_note(note_id))
        self.list_menu = menu
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()
        return "break"

    # ---- 찾기 -----------------------------------------------------------------
    def show_find(self) -> None:
        self.find_bar.pack(fill="x", pady=(6, 0))
        self.find_entry.focus_set()
        self.find_entry.select_range(0, "end")

    def hide_find(self) -> None:
        self.find_bar.pack_forget()
        current = self.current_tab()
        if current:
            current[1].text.tag_remove("found", "1.0", "end")
            current[1].text.focus_set()

    def find_next(self) -> bool:
        current = self.current_tab()
        query = self.find_entry.get()
        if current is None or not query:
            return False
        text = current[1].text
        text.tag_remove("found", "1.0", "end")
        lines = text.get("1.0", "end-1c").split("\n")
        line_s, col_s = text.index("insert").split(".")
        line_no = int(line_s) - 1
        start = textsearch.py_index(lines[line_no], int(col_s), self._surrogates)
        hit = textsearch.find(lines, line_no, start, query)
        if hit is None:
            self._set_status(f"'{query}'을(를) 찾을 수 없습니다")
            return False
        found_line, begin, end = hit
        line = lines[found_line]
        pos = f"{found_line + 1}.{textsearch.tk_col(line, begin, self._surrogates)}"
        end_pos = f"{found_line + 1}.{textsearch.tk_col(line, end, self._surrogates)}"
        text.tag_add("found", pos, end_pos)
        text.mark_set("insert", end_pos)
        text.see(pos)
        self._set_status("")
        return True

    # ---- 클립보드 ------------------------------------------------------------
    def copy_selection(self, cut: bool) -> str:
        current = self.current_tab()
        if current is None:
            return "break"
        text = current[1].text
        try:
            selected = text.get("sel.first", "sel.last")
        except tk.TclError:
            return "break"
        if not self._guarded_copy(selected):
            return "break"
        if cut:
            text.delete("sel.first", "sel.last")
        self._set_status(f"복사했습니다. {self.clipboard.seconds}초 뒤 클립보드에서 지워집니다")
        return "break"

    def _guarded_copy(self, selected: str) -> bool:
        try:
            self.clipboard.copy(selected)
        except (OSError, UnicodeError):
            self._error("클립보드에 복사하지 못했습니다")
            return False
        return True

    def _copy_entry(self, entry: ttk.Entry, cut: bool) -> str:
        if not entry.selection_present():
            return "break"
        selected = entry.selection_get()
        if self._guarded_copy(selected) and cut:
            entry.delete("sel.first", "sel.last")
        self._set_status(f"복사했습니다. {self.clipboard.seconds}초 뒤 클립보드에서 지워집니다")
        return "break"

    # ---- 잠금 / 종료 -----------------------------------------------------------
    def _schedule_idle_check(self) -> None:
        self._stop_idle_check()
        self._idle_job = self.root.after(self._idle_check_ms, self._idle_check)

    def _stop_idle_check(self) -> None:
        if self._idle_job is not None:
            self.root.after_cancel(self._idle_job)
            self._idle_job = None

    def _idle_check(self) -> None:
        self._idle_job = None
        if self.screen != "editor":
            return
        try:
            if self.idle.expired():
                self.lock(auto=True)
        finally:
            if self.screen == "editor":  # 잠금이 어떤 이유로든 안 됐으면 계속 감시한다
                self._schedule_idle_check()

    def lock(self, auto: bool = False) -> None:
        if self.screen != "editor" or self.vault is None:
            return
        try:
            failed = self.save_all()
        except Exception:
            if not auto:
                raise
            failed = ["(알 수 없는 오류)"]  # 자동 잠금은 어떤 오류에도 잠가야 한다
        if failed and not auto:
            self._error(f"저장하지 못한 노트가 있어 잠그지 않았습니다: {', '.join(failed)}")
            return
        if failed:
            self.pending_warning = f"자동 잠금 전에 저장하지 못한 노트가 있어 변경 내용이 사라졌습니다: {', '.join(failed)}"
        self._lock_now()

    def _lock_now(self) -> None:
        """어떤 오류가 나도 볼트를 잠그고 잠금 화면으로 간다 (fail-closed)."""
        try:
            self._close_dialogs()
            self.clipboard.clear_or_retry()
        except (OSError, UnicodeError, tk.TclError):
            pass
        finally:
            if self.vault is not None:
                self.vault.lock()
            self.vault = None
            self.tabs.clear()  # 평문 노트를 메모리에 남기지 않도록 참조를 끊는다
            self.entries = []
            self.show_unlock()

    def _close_dialogs(self) -> None:
        for dialog in self._dialogs:
            if dialog.winfo_exists():
                dialog.destroy()
        self._dialogs.clear()

    def _new_dialog(self, title: str) -> tk.Toplevel:
        dialog = tk.Toplevel(self.root)
        dialog.title(title)
        dialog.transient(self.root)
        dialog.resizable(False, False)
        self._dialogs.append(dialog)
        return dialog

    def _force_lock(self, message: str) -> None:
        """볼트가 이미 잠긴 상태(비밀번호 변경 마무리 실패)에서 화면을 잠금으로 돌린다."""
        self._lock_now()
        self.form_error.config(text=message)

    def quit(self) -> None:
        if self.screen == "editor" and not self._confirm_discard(list(self.tabs.values())):
            return
        self._stop_idle_check()
        try:
            self.clipboard.clear_now()
        except OSError:
            pass
        if self.vault is not None:
            self.vault.lock()
        self.root.destroy()

    # ---- 설정 / 비밀번호 변경 -------------------------------------------------
    def apply_settings(self, lock_minutes: int, clipboard_seconds: int) -> None:
        new = settings_mod.Settings(lock_minutes=lock_minutes, clipboard_seconds=clipboard_seconds).validated()
        settings_mod.save(self.settings_path, new)
        self.settings = new
        self.idle.timeout_seconds = new.lock_minutes * 60
        self.clipboard.seconds = new.clipboard_seconds

    def open_settings(self) -> None:
        dialog = self._new_dialog("설정")
        body = ttk.Frame(dialog, padding=16)
        body.pack()
        lock_var = tk.StringVar(value=str(self.settings.lock_minutes))
        clip_var = tk.StringVar(value=str(self.settings.clipboard_seconds))
        lo, hi = settings_mod.LOCK_MINUTES_RANGE
        clo, chi = settings_mod.CLIPBOARD_SECONDS_RANGE
        ttk.Label(body, text=f"자동 잠금 (분, {lo}~{hi})").grid(row=0, column=0, sticky="e", padx=(0, 8), pady=4)
        ttk.Spinbox(body, from_=lo, to=hi, textvariable=lock_var, width=8).grid(row=0, column=1, pady=4)
        ttk.Label(body, text=f"클립보드 삭제 (초, {clo}~{chi})").grid(row=1, column=0, sticky="e", padx=(0, 8), pady=4)
        ttk.Spinbox(body, from_=clo, to=chi, textvariable=clip_var, width=8).grid(row=1, column=1, pady=4)
        error = ttk.Label(body, text="", foreground="#b00020")
        error.grid(row=2, column=0, columnspan=2)

        def save() -> None:
            try:
                self.apply_settings(int(lock_var.get()), int(clip_var.get()))
            except ValueError as exc:
                message = str(exc)
                error.config(text=message if "사이" in message else "숫자를 입력하세요")
                return
            except OSError:
                error.config(text="설정을 저장하지 못했습니다")
                return
            dialog.destroy()

        ttk.Button(body, text="저장", command=save).grid(row=3, column=0, columnspan=2, pady=(10, 0))
        dialog.grab_set()

    def open_change_password(self) -> None:
        dialog = self._new_dialog("마스터 비밀번호 변경")
        body = ttk.Frame(dialog, padding=16)
        body.pack()
        entries = []
        for i, label in enumerate(["현재 비밀번호", "새 비밀번호 (10자 이상)", "새 비밀번호 확인"]):
            ttk.Label(body, text=label).grid(row=i, column=0, sticky="e", padx=(0, 8), pady=4)
            entry = ttk.Entry(body, show="•", width=28)
            entry.grid(row=i, column=1, pady=4)
            entries.append(entry)
        error = ttk.Label(body, text="", foreground="#b00020")
        error.grid(row=3, column=0, columnspan=2)

        def submit() -> None:
            if self.vault is None or not dialog.winfo_exists():
                return
            failed = self.save_all()  # 미저장 편집을 먼저 저장해야 새 키로 함께 옮겨진다
            if failed:
                error.config(text="저장하지 못한 노트가 있어 비밀번호를 변경하지 않았습니다")
                return
            dialog.config(cursor="watch")
            dialog.update_idletasks()
            try:
                self.vault.change_password(*[e.get() for e in entries])
            except RekeyIncomplete as exc:
                self._force_lock(str(exc))
                return
            except (VaultError, OSError) as exc:
                if dialog.winfo_exists():
                    error.config(text=str(exc) if isinstance(exc, VaultError) else IO_ERROR)
                return
            finally:
                if dialog.winfo_exists():
                    dialog.config(cursor="")
            dialog.destroy()
            self._set_status("마스터 비밀번호를 변경했습니다")

        ttk.Button(body, text="변경", command=submit).grid(row=4, column=0, columnspan=2, pady=(10, 0))
        entries[0].focus_set()
        dialog.grab_set()


def run(vault_dir: Path, settings_path: Path) -> None:
    if sys.platform == "win32":
        try:
            import ctypes

            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except (AttributeError, OSError):
            pass
    root = tk.Tk()
    instance = InstanceLock(vault_dir)
    try:
        instance.acquire()
    except AlreadyRunning as exc:
        root.withdraw()
        messagebox.showerror(APP_TITLE, str(exc))
        root.destroy()
        return
    try:
        App(root, vault_dir, settings_path)
        root.mainloop()
    finally:
        instance.release()
