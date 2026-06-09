"""
Odoo Attendance — Windows desktop + tray app.
Port of the GNOME Shell extension esyon/odoo-attendance-gnome.
Talks to Odoo 19 JSON-2 API: hr.attendance check-in / check-out / status.
"""
from __future__ import annotations

import json
import os
import sys
import threading
import traceback
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

import keyring
import requests
from PIL import Image, ImageDraw
from pystray import Icon, Menu, MenuItem

APP_NAME = "OdooAttendance"
APP_TITLE = "Odoo Attendance"
KEYRING_SERVICE = "odoo-attendance-windows"
KEYRING_USER = "api_key"
CONFIG_DIR = Path(os.environ.get("APPDATA", str(Path.home()))) / APP_NAME
CONFIG_FILE = CONFIG_DIR / "config.json"
LOG_FILE = CONFIG_DIR / "odoo-attendance.log"
POLL_SECONDS = 60
HTTP_TIMEOUT = 15

COLOR_BG = "#1f2128"
COLOR_CARD = "#2a2d36"
COLOR_TEXT = "#e6e7eb"
COLOR_DIM = "#8a8f9a"
COLOR_GREEN = "#2ea043"
COLOR_GREY = "#6e6e6e"
COLOR_RED = "#c9352b"
COLOR_BTN_PRIMARY = "#2ea043"
COLOR_BTN_PRIMARY_HOVER = "#3cb454"
COLOR_BTN_DANGER = "#c9352b"
COLOR_BTN_DANGER_HOVER = "#d8463c"


def log(msg: str) -> None:
    try:
        CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        with LOG_FILE.open("a", encoding="utf-8") as f:
            f.write(f"[{datetime.now().isoformat(timespec='seconds')}] {msg}\n")
    except Exception:
        pass


# ---------- config ----------

def load_config() -> dict[str, str]:
    if CONFIG_FILE.exists():
        try:
            return json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
        except Exception:
            return {}
    return {}


def save_config(cfg: dict[str, str]) -> None:
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    CONFIG_FILE.write_text(json.dumps(cfg, indent=2), encoding="utf-8")


def get_api_key() -> str:
    return keyring.get_password(KEYRING_SERVICE, KEYRING_USER) or ""


def set_api_key(value: str) -> None:
    if value:
        keyring.set_password(KEYRING_SERVICE, KEYRING_USER, value)
    else:
        try:
            keyring.delete_password(KEYRING_SERVICE, KEYRING_USER)
        except keyring.errors.PasswordDeleteError:
            pass


def is_configured() -> bool:
    cfg = load_config()
    return bool(cfg.get("base_url") and cfg.get("login") and get_api_key())


# ---------- datetime helpers (mirror odooClient.js) ----------

def utc_now_odoo() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def local_midnight_utc() -> str:
    now = datetime.now().astimezone()
    midnight_local = now.replace(hour=0, minute=0, second=0, microsecond=0)
    return midnight_local.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def parse_odoo_dt(value: str) -> datetime:
    return datetime.strptime(value, "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)


def format_hours(hours: float) -> str:
    total_seconds = int(round(hours * 3600))
    h, rem = divmod(total_seconds, 3600)
    m, _ = divmod(rem, 60)
    return f"{h:d}h {m:02d}m"


# ---------- odoo client ----------

class OdooError(Exception):
    pass


class OdooClient:
    def __init__(self, base_url: str, api_key: str, login: str):
        self.base_url = (base_url or "").rstrip("/")
        self.api_key = api_key
        self.login = login
        self._uid: int | None = None
        self._employee_id: int | None = None

    def _call(self, model: str, method: str, payload: dict[str, Any]) -> Any:
        if not self.base_url:
            raise OdooError("Base URL not configured")
        if not self.api_key:
            raise OdooError("API key not configured")
        url = f"{self.base_url}/json/2/{model}/{method}"
        headers = {
            "Authorization": f"bearer {self.api_key}",
            "Content-Type": "application/json; charset=utf-8",
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/131.0.0.0 Safari/537.36"
            ),
            "Accept": "application/json, text/plain, */*",
        }
        log(f"POST {url} payload={json.dumps(payload)[:300]}")
        resp = requests.post(url, headers=headers, json=payload, timeout=HTTP_TIMEOUT)
        log(f"<- {resp.status_code} body={resp.text[:300]}")
        if resp.status_code >= 400:
            raise OdooError(f"HTTP {resp.status_code}: {resp.text[:200]}")
        try:
            return resp.json()
        except ValueError as e:
            raise OdooError(f"Bad JSON from server: {e}") from e

    def resolve_uid(self) -> int:
        if self._uid is not None:
            return self._uid
        if not self.login:
            raise OdooError("Login/email not configured")
        result = self._call("res.users", "search_read", {
            "domain": ["|", ["login", "=", self.login], ["email", "=", self.login]],
            "fields": ["id"],
            "limit": 1,
        })
        if not result:
            raise OdooError(f"No user matches login '{self.login}'")
        self._uid = int(result[0]["id"])
        return self._uid

    def resolve_employee_id(self) -> int:
        if self._employee_id is not None:
            return self._employee_id
        uid = self.resolve_uid()
        result = self._call("hr.employee", "search_read", {
            "domain": [["user_id", "=", uid]],
            "fields": ["id", "name"],
            "limit": 1,
        })
        if not result:
            raise OdooError("No employee record linked to your user")
        self._employee_id = int(result[0]["id"])
        return self._employee_id

    def get_open_attendance(self) -> dict | None:
        uid = self.resolve_uid()
        result = self._call("hr.attendance", "search_read", {
            "domain": [["employee_id.user_id", "=", uid], ["check_out", "=", False]],
            "fields": ["id", "check_in", "check_out"],
            "order": "check_in desc",
            "limit": 1,
        })
        return result[0] if result else None

    def get_today_records(self) -> list[dict]:
        uid = self.resolve_uid()
        return self._call("hr.attendance", "search_read", {
            "domain": [["employee_id.user_id", "=", uid],
                       ["check_in", ">=", local_midnight_utc()]],
            "fields": ["id", "check_in", "check_out", "worked_hours"],
            "order": "check_in",
        }) or []

    def check_in(self) -> int:
        emp_id = self.resolve_employee_id()
        result = self._call("hr.attendance", "create", {
            "vals_list": [{"employee_id": emp_id, "check_in": utc_now_odoo()}],
        })
        if isinstance(result, list) and result:
            return int(result[0])
        if isinstance(result, int):
            return result
        raise OdooError(f"Unexpected create response: {result!r}")

    def check_out(self, attendance_id: int) -> None:
        self._call("hr.attendance", "write", {
            "ids": [attendance_id],
            "vals": {"check_out": utc_now_odoo()},
        })


def worked_hours_today(records: list[dict]) -> float:
    total = 0.0
    now = datetime.now(timezone.utc)
    for r in records:
        if r.get("check_out"):
            total += float(r.get("worked_hours") or 0.0)
        elif r.get("check_in"):
            start = parse_odoo_dt(r["check_in"])
            total += (now - start).total_seconds() / 3600.0
    return total


# ---------- icon ----------

def _make_icon(color: tuple[int, int, int]) -> Image.Image:
    size = 64
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.ellipse((4, 4, size - 4, size - 4), fill=color, outline=(30, 30, 30, 255), width=2)
    cx, cy = size // 2, size // 2
    d.line((cx, cy, cx, cy - 18), fill=(255, 255, 255, 255), width=4)
    d.line((cx, cy, cx + 14, cy), fill=(255, 255, 255, 255), width=4)
    return img


ICON_CHECKED_IN = _make_icon((46, 160, 67))
ICON_CHECKED_OUT = _make_icon((110, 110, 110))
ICON_ERROR = _make_icon((201, 60, 55))


# ---------- shared mutable state ----------

class AppState:
    def __init__(self):
        self.lock = threading.Lock()
        self.status_text = "Loading…"
        self.worked_hours = 0.0
        self.records: list[dict] = []
        self.open_attendance_id: int | None = None
        self.last_error: str | None = None
        self.checked_in_since: datetime | None = None  # local tz

    def snapshot(self) -> dict:
        with self.lock:
            return {
                "status_text": self.status_text,
                "worked_hours": self.worked_hours,
                "records": list(self.records),
                "open_attendance_id": self.open_attendance_id,
                "last_error": self.last_error,
                "checked_in_since": self.checked_in_since,
            }


# ---------- settings dialog ----------

def open_settings_dialog(parent, on_saved: Callable[[], None]) -> None:
    """Modal Toplevel of the main window."""
    import tkinter as tk
    from tkinter import ttk, messagebox

    cfg = load_config()
    api_key = get_api_key()

    dlg = tk.Toplevel(parent)
    dlg.title(f"{APP_TITLE} — Settings")
    dlg.configure(bg=COLOR_BG)
    dlg.resizable(False, False)
    dlg.transient(parent)
    dlg.grab_set()
    try:
        dlg.attributes("-topmost", True)
    except tk.TclError:
        pass

    style = ttk.Style(dlg)
    try:
        style.theme_use("clam")
    except tk.TclError:
        pass
    style.configure("Settings.TFrame", background=COLOR_BG)
    style.configure("Settings.TLabel", background=COLOR_BG, foreground=COLOR_TEXT)
    style.configure("Hint.TLabel", background=COLOR_BG, foreground=COLOR_DIM)
    style.configure("Settings.TEntry", fieldbackground=COLOR_CARD, foreground=COLOR_TEXT,
                    insertcolor=COLOR_TEXT, bordercolor=COLOR_CARD)
    style.configure("Settings.TCheckbutton", background=COLOR_BG, foreground=COLOR_TEXT)
    style.configure("Settings.TButton", background=COLOR_CARD, foreground=COLOR_TEXT,
                    borderwidth=0, padding=(14, 6))
    style.map("Settings.TButton", background=[("active", "#373b46")])
    style.configure("Primary.TButton", background=COLOR_BTN_PRIMARY, foreground="white",
                    borderwidth=0, padding=(14, 6))
    style.map("Primary.TButton", background=[("active", COLOR_BTN_PRIMARY_HOVER)])

    frm = ttk.Frame(dlg, padding=18, style="Settings.TFrame")
    frm.grid(row=0, column=0)

    ttk.Label(frm, text="Odoo URL", style="Settings.TLabel").grid(row=0, column=0, sticky="w")
    url_var = tk.StringVar(value=cfg.get("base_url", ""))
    ttk.Entry(frm, textvariable=url_var, width=46, style="Settings.TEntry")\
        .grid(row=1, column=0, sticky="ew", pady=(2, 10))

    ttk.Label(frm, text="Login (email or username)", style="Settings.TLabel").grid(row=2, column=0, sticky="w")
    login_var = tk.StringVar(value=cfg.get("login", ""))
    ttk.Entry(frm, textvariable=login_var, width=46, style="Settings.TEntry")\
        .grid(row=3, column=0, sticky="ew", pady=(2, 10))

    ttk.Label(frm, text="API key", style="Settings.TLabel").grid(row=4, column=0, sticky="w")
    key_var = tk.StringVar(value=api_key)
    key_entry = ttk.Entry(frm, textvariable=key_var, width=46, show="•", style="Settings.TEntry")
    key_entry.grid(row=5, column=0, sticky="ew", pady=(2, 4))

    show_var = tk.BooleanVar(value=False)
    def toggle_show():
        key_entry.configure(show="" if show_var.get() else "•")
    ttk.Checkbutton(frm, text="Show key", variable=show_var, command=toggle_show,
                    style="Settings.TCheckbutton").grid(row=6, column=0, sticky="w", pady=(0, 10))

    ttk.Label(frm, style="Hint.TLabel",
              text="Stored in Windows Credential Manager.\n"
                   "Get a key in Odoo: User → Preferences → Account Security → API Keys.")\
        .grid(row=7, column=0, sticky="w", pady=(0, 14))

    btns = ttk.Frame(frm, style="Settings.TFrame")
    btns.grid(row=8, column=0, sticky="e")

    def on_save():
        url = url_var.get().strip().rstrip("/")
        login = login_var.get().strip()
        key = key_var.get().strip()
        if not url or not login or not key:
            messagebox.showerror("Missing fields",
                                 "URL, login, and API key are all required.",
                                 parent=dlg)
            return
        save_config({"base_url": url, "login": login})
        set_api_key(key)
        dlg.destroy()
        on_saved()

    ttk.Button(btns, text="Cancel", command=dlg.destroy, style="Settings.TButton")\
        .grid(row=0, column=0, padx=(0, 6))
    ttk.Button(btns, text="Save", command=on_save, style="Primary.TButton")\
        .grid(row=0, column=1)

    dlg.update_idletasks()
    if parent.winfo_viewable():
        px, py = parent.winfo_rootx(), parent.winfo_rooty()
        pw, ph = parent.winfo_width(), parent.winfo_height()
        w, h = dlg.winfo_reqwidth(), dlg.winfo_reqheight()
        dlg.geometry(f"+{px + (pw - w) // 2}+{py + (ph - h) // 2}")
    else:
        sw, sh = dlg.winfo_screenwidth(), dlg.winfo_screenheight()
        w, h = dlg.winfo_reqwidth(), dlg.winfo_reqheight()
        dlg.geometry(f"+{(sw - w) // 2}+{(sh - h) // 2}")

    dlg.wait_window()


# ---------- main window ----------

class MainWindow:
    def __init__(self, app: "App"):
        import tkinter as tk
        from tkinter import ttk

        self.app = app
        self.root = tk.Tk()
        self.root.title(APP_TITLE)
        self.root.configure(bg=COLOR_BG)
        self.root.geometry("420x520")
        self.root.minsize(380, 460)
        self.root.protocol("WM_DELETE_WINDOW", self.hide)

        # styling
        style = ttk.Style(self.root)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        style.configure("Bg.TFrame", background=COLOR_BG)
        style.configure("Card.TFrame", background=COLOR_CARD)
        style.configure("Bg.TLabel", background=COLOR_BG, foreground=COLOR_TEXT)
        style.configure("Card.TLabel", background=COLOR_CARD, foreground=COLOR_TEXT)
        style.configure("Dim.TLabel", background=COLOR_BG, foreground=COLOR_DIM)
        style.configure("CardDim.TLabel", background=COLOR_CARD, foreground=COLOR_DIM)
        style.configure("Status.TLabel", background=COLOR_BG, foreground=COLOR_TEXT,
                        font=("Segoe UI", 14, "bold"))
        style.configure("WorkedBig.TLabel", background=COLOR_CARD, foreground=COLOR_TEXT,
                        font=("Segoe UI", 28, "bold"))
        style.configure("WorkedSmall.TLabel", background=COLOR_CARD, foreground=COLOR_DIM,
                        font=("Segoe UI", 10))
        style.configure("Error.TLabel", background="#3a1f1d", foreground="#f6b0a8",
                        font=("Segoe UI", 9))
        style.configure("Action.TButton", background=COLOR_BTN_PRIMARY, foreground="white",
                        borderwidth=0, padding=(16, 10), font=("Segoe UI", 11, "bold"))
        style.map("Action.TButton", background=[("active", COLOR_BTN_PRIMARY_HOVER),
                                                ("disabled", "#3a3d46")])
        style.configure("ActionOut.TButton", background=COLOR_BTN_DANGER, foreground="white",
                        borderwidth=0, padding=(16, 10), font=("Segoe UI", 11, "bold"))
        style.map("ActionOut.TButton", background=[("active", COLOR_BTN_DANGER_HOVER),
                                                   ("disabled", "#3a3d46")])
        style.configure("Sub.TButton", background=COLOR_CARD, foreground=COLOR_TEXT,
                        borderwidth=0, padding=(10, 6))
        style.map("Sub.TButton", background=[("active", "#373b46")])
        style.configure("Records.Treeview",
                        background=COLOR_CARD, fieldbackground=COLOR_CARD,
                        foreground=COLOR_TEXT, borderwidth=0, rowheight=24)
        style.configure("Records.Treeview.Heading",
                        background=COLOR_BG, foreground=COLOR_DIM,
                        borderwidth=0, relief="flat")
        style.map("Records.Treeview.Heading", background=[("active", COLOR_BG)])

        outer = ttk.Frame(self.root, padding=16, style="Bg.TFrame")
        outer.pack(fill="both", expand=True)

        # status row (badge + text)
        status_row = ttk.Frame(outer, style="Bg.TFrame")
        status_row.pack(fill="x", pady=(0, 12))
        self.badge = tk.Canvas(status_row, width=14, height=14, bg=COLOR_BG,
                               highlightthickness=0)
        self.badge.pack(side="left", padx=(0, 8))
        self._badge_dot = self.badge.create_oval(2, 2, 12, 12, fill=COLOR_GREY, outline="")
        self.status_lbl = ttk.Label(status_row, text="Loading…", style="Status.TLabel")
        self.status_lbl.pack(side="left")

        # error banner (hidden when no error)
        self.error_frame = tk.Frame(outer, bg="#3a1f1d", highlightthickness=0)
        self.error_lbl = ttk.Label(self.error_frame, text="", style="Error.TLabel",
                                   wraplength=380, justify="left", padding=(10, 8))
        self.error_lbl.pack(fill="x")

        # worked card
        worked_card = ttk.Frame(outer, style="Card.TFrame", padding=18)
        worked_card.pack(fill="x", pady=(0, 12))
        ttk.Label(worked_card, text="Worked today", style="CardDim.TLabel").pack(anchor="w")
        self.worked_big = ttk.Label(worked_card, text="0h 00m", style="WorkedBig.TLabel")
        self.worked_big.pack(anchor="w", pady=(2, 0))
        self.worked_sub = ttk.Label(worked_card, text="", style="WorkedSmall.TLabel")
        self.worked_sub.pack(anchor="w")

        # records label + tree
        ttk.Label(outer, text="Today's records", style="Dim.TLabel").pack(anchor="w")
        tree_frame = ttk.Frame(outer, style="Card.TFrame", padding=6)
        tree_frame.pack(fill="both", expand=True, pady=(4, 12))
        self.tree = ttk.Treeview(tree_frame, columns=("in", "out", "dur"),
                                 show="headings", height=5, style="Records.Treeview")
        self.tree.heading("in", text="Check in")
        self.tree.heading("out", text="Check out")
        self.tree.heading("dur", text="Duration")
        self.tree.column("in", width=110, anchor="w")
        self.tree.column("out", width=110, anchor="w")
        self.tree.column("dur", width=100, anchor="w")
        self.tree.pack(fill="both", expand=True)

        # primary action button
        self.action_btn = ttk.Button(outer, text="Check in",
                                     command=self._on_action_click,
                                     style="Action.TButton")
        self.action_btn.pack(fill="x", pady=(0, 10))

        # bottom row
        bottom = ttk.Frame(outer, style="Bg.TFrame")
        bottom.pack(fill="x")
        ttk.Button(bottom, text="Refresh", command=self.app.request_refresh,
                   style="Sub.TButton").pack(side="left")
        ttk.Button(bottom, text="Settings…",
                   command=lambda: open_settings_dialog(self.root, self.app.on_settings_saved),
                   style="Sub.TButton").pack(side="left", padx=(6, 0))
        ttk.Button(bottom, text="Hide to tray", command=self.hide,
                   style="Sub.TButton").pack(side="right")

        # tick the worked time every minute while visible & checked in
        self._tick_id: str | None = None
        self._schedule_tick()

        # initial paint
        self.refresh_ui()

    def _schedule_tick(self) -> None:
        if self._tick_id is not None:
            try:
                self.root.after_cancel(self._tick_id)
            except Exception:
                pass
        self._tick_id = self.root.after(60_000, self._tick)

    def _tick(self) -> None:
        # quick local tick: just repaint, so worked-hours estimate updates
        self.refresh_ui()
        self._schedule_tick()

    def refresh_ui(self) -> None:
        snap = self.app.state.snapshot()

        # if checked in, recompute worked hours from the start time on the fly
        worked = snap["worked_hours"]
        if snap["checked_in_since"] is not None:
            # find the open record, recompute its in-progress duration
            now = datetime.now(timezone.utc)
            extra = 0.0
            base = 0.0
            for r in snap["records"]:
                if r.get("check_out"):
                    base += float(r.get("worked_hours") or 0.0)
                elif r.get("check_in"):
                    extra += (now - parse_odoo_dt(r["check_in"])).total_seconds() / 3600.0
            worked = base + extra

        self.status_lbl.configure(text=snap["status_text"])
        if snap["last_error"]:
            color = COLOR_RED
        elif snap["open_attendance_id"] is not None:
            color = COLOR_GREEN
        else:
            color = COLOR_GREY
        self.badge.itemconfigure(self._badge_dot, fill=color)

        self.worked_big.configure(text=format_hours(worked))
        if snap["checked_in_since"]:
            self.worked_sub.configure(
                text=f"Since {snap['checked_in_since'].strftime('%H:%M')}")
        else:
            self.worked_sub.configure(text="")

        if snap["last_error"]:
            self.error_lbl.configure(text=snap["last_error"])
            self.error_frame.pack(fill="x", pady=(0, 12), before=self.error_frame.master.winfo_children()[1]
                                  if len(self.error_frame.master.winfo_children()) > 1 else None)
            self.error_frame.pack_configure(fill="x", pady=(0, 12))
        else:
            self.error_frame.pack_forget()

        # records
        for iid in self.tree.get_children():
            self.tree.delete(iid)
        for r in snap["records"]:
            ci = parse_odoo_dt(r["check_in"]).astimezone().strftime("%H:%M")
            if r.get("check_out"):
                co = parse_odoo_dt(r["check_out"]).astimezone().strftime("%H:%M")
                dur = format_hours(float(r.get("worked_hours") or 0.0))
            else:
                co = "ongoing"
                dur = format_hours(
                    (datetime.now(timezone.utc) - parse_odoo_dt(r["check_in"])).total_seconds() / 3600.0)
            self.tree.insert("", "end", values=(ci, co, dur))

        # action button
        if not is_configured():
            self.action_btn.configure(text="Open settings first…", state="disabled",
                                      style="Action.TButton")
        elif snap["open_attendance_id"] is not None:
            self.action_btn.configure(text="Check out", state="normal",
                                      style="ActionOut.TButton")
        else:
            self.action_btn.configure(text="Check in", state="normal",
                                      style="Action.TButton")

    def _on_action_click(self) -> None:
        snap = self.app.state.snapshot()
        if snap["open_attendance_id"] is not None:
            self.action_btn.configure(text="Checking out…", state="disabled")
            self.app.do_check_out()
        else:
            self.action_btn.configure(text="Checking in…", state="disabled")
            self.app.do_check_in()

    def show(self) -> None:
        self.root.deiconify()
        self.root.lift()
        try:
            self.root.attributes("-topmost", True)
            self.root.after(200, lambda: self.root.attributes("-topmost", False))
        except Exception:
            pass
        self.root.focus_force()
        self.refresh_ui()

    def hide(self) -> None:
        self.root.withdraw()

    def schedule(self, fn: Callable[[], None]) -> None:
        try:
            self.root.after(0, fn)
        except Exception:
            pass

    def run(self) -> None:
        self.root.mainloop()

    def quit_(self) -> None:
        try:
            self.root.destroy()
        except Exception:
            pass


# ---------- app ----------

class App:
    def __init__(self):
        self.state = AppState()
        self.stop_event = threading.Event()
        self.window: MainWindow | None = None
        self.icon: Icon | None = None

    def _client(self) -> OdooClient:
        cfg = load_config()
        return OdooClient(
            base_url=cfg.get("base_url", ""),
            api_key=get_api_key(),
            login=cfg.get("login", ""),
        )

    # ----- API actions, all run off the Tk thread -----

    def refresh(self) -> None:
        try:
            if not is_configured():
                with self.state.lock:
                    self.state.status_text = "Not configured"
                    self.state.worked_hours = 0.0
                    self.state.records = []
                    self.state.open_attendance_id = None
                    self.state.checked_in_since = None
                    self.state.last_error = None
                self._apply_icon(ICON_CHECKED_OUT)
                return

            client = self._client()
            open_att = client.get_open_attendance()
            records = client.get_today_records()
            worked = worked_hours_today(records)

            with self.state.lock:
                self.state.last_error = None
                self.state.worked_hours = worked
                self.state.records = records
                if open_att:
                    self.state.open_attendance_id = int(open_att["id"])
                    started_local = parse_odoo_dt(open_att["check_in"]).astimezone()
                    self.state.checked_in_since = started_local
                    self.state.status_text = f"Checked in since {started_local.strftime('%H:%M')}"
                    self._apply_icon(ICON_CHECKED_IN)
                else:
                    self.state.open_attendance_id = None
                    self.state.checked_in_since = None
                    self.state.status_text = "Not checked in"
                    self._apply_icon(ICON_CHECKED_OUT)
        except Exception as e:
            with self.state.lock:
                self.state.last_error = str(e)
                self.state.status_text = "Error"
                self.state.open_attendance_id = None
                self.state.checked_in_since = None
            self._apply_icon(ICON_ERROR)
            traceback.print_exc()
        finally:
            if self.window is not None:
                self.window.schedule(self.window.refresh_ui)
            if self.icon is not None:
                try:
                    self.icon.update_menu()
                except Exception:
                    pass

    def _apply_icon(self, image: Image.Image) -> None:
        if self.icon is not None:
            try:
                self.icon.icon = image
            except Exception:
                pass

    def request_refresh(self) -> None:
        threading.Thread(target=self.refresh, daemon=True).start()

    def do_check_in(self) -> None:
        def work():
            try:
                self._client().check_in()
            except Exception as e:
                with self.state.lock:
                    self.state.last_error = f"Check-in failed: {e}"
                self._apply_icon(ICON_ERROR)
            self.refresh()
        threading.Thread(target=work, daemon=True).start()

    def do_check_out(self) -> None:
        def work():
            try:
                with self.state.lock:
                    att_id = self.state.open_attendance_id
                if att_id is None:
                    open_att = self._client().get_open_attendance()
                    att_id = int(open_att["id"]) if open_att else None
                if att_id is None:
                    raise OdooError("No open attendance to check out")
                self._client().check_out(att_id)
            except Exception as e:
                with self.state.lock:
                    self.state.last_error = f"Check-out failed: {e}"
                self._apply_icon(ICON_ERROR)
            self.refresh()
        threading.Thread(target=work, daemon=True).start()

    # ----- settings -----

    def on_settings_saved(self) -> None:
        # invalidate any cached uid/employee, refresh, and update UI
        self.request_refresh()

    # ----- tray menu callbacks (run on pystray's thread) -----

    def _tray_show(self, _icon=None, _item=None) -> None:
        if self.window is not None:
            self.window.schedule(self.window.show)

    def _tray_check_in(self, _icon=None, _item=None) -> None:
        self.do_check_in()

    def _tray_check_out(self, _icon=None, _item=None) -> None:
        self.do_check_out()

    def _tray_refresh(self, _icon=None, _item=None) -> None:
        self.request_refresh()

    def _tray_settings(self, _icon=None, _item=None) -> None:
        if self.window is not None:
            self.window.schedule(
                lambda: (self.window.show(),
                         open_settings_dialog(self.window.root, self.on_settings_saved)))

    def _tray_quit(self, _icon=None, _item=None) -> None:
        self.stop_event.set()
        if self.icon is not None:
            try:
                self.icon.stop()
            except Exception:
                pass
        if self.window is not None:
            self.window.schedule(self.window.quit_)

    def _build_menu_items(self) -> tuple:
        snap = self.state.snapshot()
        checked_in = snap["open_attendance_id"] is not None
        items: list[MenuItem] = [
            MenuItem("Show window", self._tray_show, default=True),
            Menu.SEPARATOR,
            MenuItem(snap["status_text"], None, enabled=False),
            MenuItem(f"Worked today: {format_hours(snap['worked_hours'])}", None, enabled=False),
        ]
        if snap["last_error"]:
            short = snap["last_error"]
            if len(short) > 60:
                short = short[:57] + "…"
            items.append(MenuItem(f"! {short}", None, enabled=False))
        items.append(Menu.SEPARATOR)
        if checked_in:
            items.append(MenuItem("Check out", self._tray_check_out))
        else:
            items.append(MenuItem("Check in", self._tray_check_in))
        items.append(MenuItem("Refresh", self._tray_refresh))
        items.append(Menu.SEPARATOR)
        items.append(MenuItem("Settings...", self._tray_settings))
        items.append(MenuItem("Quit", self._tray_quit))
        return tuple(items)

    # ----- lifecycle -----

    def _poll_loop(self) -> None:
        self.refresh()
        while not self.stop_event.wait(POLL_SECONDS):
            self.refresh()

    def run(self) -> None:
        self.window = MainWindow(self)
        self.icon = Icon(
            APP_NAME,
            icon=ICON_CHECKED_OUT,
            title=APP_TITLE,
            menu=Menu(lambda: self._build_menu_items()),
        )
        # pystray.run_detached spawns its own thread; tray clicks marshal
        # back to Tk via window.schedule().
        self.icon.run_detached()
        threading.Thread(target=self._poll_loop, daemon=True).start()

        # First-run: if no config, pop the settings dialog right away,
        # otherwise the user just sees "Open settings first…".
        if not is_configured():
            self.window.schedule(
                lambda: open_settings_dialog(self.window.root, self.on_settings_saved))

        try:
            self.window.run()  # blocks until window destroyed
        finally:
            self.stop_event.set()
            if self.icon is not None:
                try:
                    self.icon.stop()
                except Exception:
                    pass


def main() -> int:
    App().run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
