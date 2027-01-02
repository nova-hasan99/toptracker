# main.py — PyQt6
# Toggle ON/OFF + idle auto-pause/resume (accumulated timer)
# Screenshot every 10 min with small preview + 10s auto-accept
# Professional per-event sounds via QSoundEffect (WAV files in ./sounds)

import sys, time, threading
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
import requests

from PyQt6 import QtCore, QtGui, QtWidgets
from PyQt6.QtMultimedia import QSoundEffect
from pynput import keyboard, mouse
import mss, mss.tools

API_BASE = "http://127.0.0.1:8000"  # change if needed
SOUNDS_DIR = Path(__file__).parent / "sounds"



def format_duration(seconds: int) -> str:
    """Format a duration in whole seconds as HH:MM:SS for display."""
    hours, rem = divmod(max(0, int(seconds)), 3600)
    minutes, secs = divmod(rem, 60)
    return f"{hours:02d}:{minutes:02d}:{secs:02d}"


def format_duration_short(seconds: int) -> str:
    """Format a duration in whole seconds as a compact '1h 23m' style string."""
    hours, rem = divmod(max(0, int(seconds)), 3600)
    minutes = rem // 60
    return f"{hours}h {minutes:02d}m" if hours else f"{minutes}m"

def seconds_to_minutes(seconds: int) -> int:
    """Convert a duration in whole seconds to whole minutes, rounding down."""
    return max(0, int(seconds)) // 60


def seconds_to_hours(seconds: int) -> float:
    """Convert a duration in whole seconds to hours, rounded to 2 decimals."""
    return round(max(0, int(seconds)) / 3600, 2)


def is_idle_timeout(idle_seconds: int, threshold_seconds: int) -> bool:
    """Return True once elapsed idle time has reached the configured threshold."""
    return max(0, int(idle_seconds)) >= max(0, int(threshold_seconds))


def percent_complete(elapsed_seconds: int, total_seconds: int) -> float:
    """Return elapsed_seconds as a percentage (0-100) of total_seconds, clamped."""
    if total_seconds <= 0:
        return 0.0
    return min(100.0, max(0.0, (elapsed_seconds / total_seconds) * 100))


def seconds_to_hms(seconds: int) -> tuple[int, int, int]:
    """Convert a duration in whole seconds to an (hours, minutes, seconds) tuple."""
    hours, rem = divmod(max(0, int(seconds)), 3600)
    minutes, secs = divmod(rem, 60)
    return hours, minutes, secs


def seconds_to_days(seconds: int) -> float:
    """Convert a duration in whole seconds to days, rounded to 2 decimals."""
    return round(max(0, int(seconds)) / 86400, 2)


def seconds_to_weeks(seconds: int) -> float:
    """Convert a duration in whole seconds to weeks, rounded to 2 decimals."""
    return round(max(0, int(seconds)) / 604800, 2)


def seconds_to_months(seconds: int) -> float:
    """Convert a duration in whole seconds to months (30-day), rounded to 2 decimals."""
    return round(max(0, int(seconds)) / 2592000, 2)


def seconds_to_years(seconds: int) -> float:
    """Convert a duration in whole seconds to years (365-day), rounded to 2 decimals."""
    return round(max(0, int(seconds)) / 31536000, 2)


def seconds_to_business_days(seconds: int) -> float:
    """Convert a duration in whole seconds to 8-hour business days, rounded to 2 decimals."""
    return round(max(0, int(seconds)) / 28800, 2)


def seconds_remaining(total_seconds: int, elapsed_seconds: int) -> int:
    """Return how many whole seconds remain before total_seconds is reached, clamped to 0."""
    return max(0, int(total_seconds) - int(elapsed_seconds))


def format_percent(value: float, decimals: int = 0) -> str:
    """Format a 0-100 percentage value as a display string, e.g. '42%' or '42.5%'."""
    clamped = min(100.0, max(0.0, value))
    return f"{clamped:.{decimals}f}%"


def is_overtime(elapsed_seconds: int, total_seconds: int) -> bool:
    """Return True once elapsed_seconds has gone past total_seconds."""
    return max(0, int(elapsed_seconds)) > max(0, int(total_seconds))


# ---------------- Sound Manager ----------------
class SoundManager(QtCore.QObject):
    """Manages cached QSoundEffect instances for UI event sounds."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.effects: dict[str, QSoundEffect] = {}

    def play(self, name: str, volume: float = 0.75) -> None:
        """Play a named sound effect, loading and caching it on first use."""
        file_map = {
            "login": "login.wav",
            "toggle_on": "toggle_on.wav",
            "toggle_off": "toggle_off.wav",
            "auto_resume": "auto_resume.wav",
            "ss_shutter": "ss_shutter.wav",
            "ss_accept": "ss_accept.wav",
            "ss_auto_accept": "ss_auto_accept.wav",
            "ss_reject": "ss_reject.wav",
        }
        fname = file_map.get(name)
        if not fname:
            return
        path = SOUNDS_DIR / fname
        if not path.exists():
            return
        eff = self.effects.get(name)
        if eff is None:
            eff = QSoundEffect(self)
            self.effects[name] = eff
        eff.setSource(QtCore.QUrl.fromLocalFile(str(path)))
        eff.setVolume(max(0.0, min(1.0, volume)))
        eff.play()

sound: "SoundManager|None" = None  # set in main()

# ---------------- State ----------------
@dataclass
class TrackerState:
    """Mutable in-memory session state for the desktop tracker.

    Holds auth info, the active time-tracking session, idle-detection
    counters, and screenshot bookkeeping. A single module-level
    instance (`state`) is shared across the UI and background threads.
    """
 
 # we shuild use the same format as the backend for consistency
# and for easy parsing if needed
# this is the main state of the tracker, and use for self-hosted tracking
 
    token: str | None = None
    user: dict | None = None

    session_id: int | None = None
    session_started_at: datetime | None = None
    session_started_ts: float | None = None
    accumulated_secs: float = 0.0

    key_count: int = 0
    mouse_count: int = 0
    last_activity: float = time.time()
    idle_threshold_sec: int = 60

    tracking_enabled: bool = False
    capture_screens: bool = True
    stop_flag: bool = False

    screenshot_interval_sec: int = 10
    last_screenshot_ts: float = 0.0
    preview_pending: bool = False

state = TrackerState()


# this is the desktop tracker, and use for self-hosted tracking

# ---------------- API helpers ----------------
def api_headers() -> dict[str, str]:
    """Return the Authorization header dict for the current session, or empty if logged out."""
    return {"Authorization": f"Bearer {state.token}"} if state.token else {}

def api_post(path: str, json: dict | None = None, files: dict | None = None, data: dict | None = None) -> dict:
    """POST to the backend API and return the parsed JSON response, raising on HTTP errors."""
    r = requests.post(f"{API_BASE}{path}", json=json, 
                      files=files, data=data,
                      headers=api_headers(), timeout=20)
    r.raise_for_status()
    return r.json()

def api_get(path: str, params: dict | None = None) -> dict:
    """GET from the backend API and return the parsed JSON response, raising on HTTP errors."""
    r = requests.get(f"{API_BASE}{path}", params=params, headers=api_headers(), timeout=20)
    r.raise_for_status()
    return r.json()

def format_duration(seconds: int) -> str:
    """Format a duration in seconds as H:MM:SS for display in the UI."""
    seconds = max(0, int(seconds))
    hrs, rem = divmod(seconds, 3600)
    mins, secs = divmod(rem, 60)
    return f"{hrs}:{mins:02d}:{secs:02d}"

def format_duration_minutes(seconds: int) -> int:
    """Return the whole number of minutes represented by a duration in seconds."""
    return max(0, int(seconds)) // 60

def parse_hms(duration: str) -> int:
    """Parse an "H:MM:SS" string back into a duration in seconds.

    Inverse of format_duration(); handy if a previously displayed
    duration ever needs to be read back in.
    """
    h, m, s = (int(part) for part in duration.split(":"))
    return h * 3600 + m * 60 + s

def format_duration_compact(seconds: int) -> str:
    """Format a duration in seconds as a compact "1h05m" style string, omitting the hour part when zero."""
    seconds = max(0, int(seconds))
    hrs, rem = divmod(seconds, 3600)
    mins = rem // 60
    return f"{hrs}h{mins:02d}m" if hrs else f"{mins}m"

def format_percentage(value: float, decimals: int = 0) -> str:
    """Format a 0-100 ratio as a percentage string (e.g. "42%"), for parity with the backend's as_percentage()."""
    return f"{value:.{decimals}f}%"

def clamp(value: float, lo: float, hi: float) -> float:
    """Clamp a numeric value to the inclusive [lo, hi] range."""
    return max(lo, min(hi, value))

def minutes_to_hms(total_minutes: float) -> str:
    """Format a minute count as "Hh MMm" text for the tray/status labels.

    Thin wrapper around format_duration_short() so callers that track
    progress in minutes (rather than raw seconds) don't need to convert
    by hand before displaying it.
    """
    return format_duration_short(int(round(total_minutes * 60)))

# ---------------- Activity listeners ----------------
def on_key(_) -> None:
    """Pynput keyboard listener callback: bump the key counter and refresh activity timestamp."""
    state.key_count += 1
    state.last_activity = time.time()

def on_move(*_) -> None:
    """Pynput mouse listener callback: bump the mouse counter and refresh activity timestamp."""
    state.mouse_count += 1
    state.last_activity = time.time()

# ---------------- Screenshot utilities ----------------
def take_screenshot_bytes() -> bytes:
    """Capture the full screen and return the image as PNG bytes."""
    with mss.mss() as sct:
        monitor = sct.monitors[0]
        img = sct.grab(monitor)
        return mss.tools.to_png(img.rgb, img.size)

# ---------------- Thread→UI bridge ----------------
class Bridge(QtCore.QObject):
    show_preview = QtCore.pyqtSignal(bytes)          # png bytes
    upload_now = QtCore.pyqtSignal(bytes, int, bool) # png, session_id, auto_accept?
    rejected = QtCore.pyqtSignal()
    session_started = QtCore.pyqtSignal(bool)        # manual? True/False
    session_stopped = QtCore.pyqtSignal()

bridge = Bridge()

# now we can use the bridge to communicate between the heartbeat worker thread and the UI thread, emitting signals when a screenshot is ready for preview, when it should be uploaded, or when the user rejects it. The session_started and session_stopped signals can be used to update the UI when a tracking session begins or ends.

# ---------------- Small Preview Popup ----------------
class PreviewPopup(QtWidgets.QWidget):
    def __init__(self, png_bytes: bytes, countdown_sec: int = 10):
        super().__init__()
        self._png = png_bytes
        self._remaining = countdown_sec
        self._auto_next_accept = False
        self.setWindowFlags(
            QtCore.Qt.WindowType.FramelessWindowHint
            | QtCore.Qt.WindowType.Tool
            | QtCore.Qt.WindowType.WindowStaysOnTopHint
        )
        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_TranslucentBackground, True)

        card = QtWidgets.QFrame()
        card.setStyleSheet("""
        QFrame { background:#101214; border-radius:10px; border:1px solid #2a2e33; }
        QLabel { color:#e6e6e6; font-size:12px; }
        QPushButton { padding:4px 10px; border-radius:8px; font-weight:600; }
        QPushButton#accept { background:#1f6f43; color:white; }
        QPushButton#reject { background:#7a1e1e; color:white; }
        """)
        v = QtWidgets.QVBoxLayout(card); v.setContentsMargins(8,8,8,8); v.setSpacing(6)

        self.img = QtWidgets.QLabel(alignment=QtCore.Qt.AlignmentFlag.AlignCenter)
        pm = QtGui.QPixmap(); pm.loadFromData(png_bytes)
        pm = pm.scaled(280, 170, QtCore.Qt.AspectRatioMode.KeepAspectRatio,
                       QtCore.Qt.TransformationMode.SmoothTransformation)
        self.img.setPixmap(pm)
        v.addWidget(self.img)

        self.timerLabel = QtWidgets.QLabel("Auto-save in 10s",
                                           alignment=QtCore.Qt.AlignmentFlag.AlignCenter)
        v.addWidget(self.timerLabel)

        row = QtWidgets.QHBoxLayout()
        self.acceptBtn = QtWidgets.QPushButton("Accept (10)")
        self.acceptBtn.setObjectName("accept")
        self.rejectBtn = QtWidgets.QPushButton("Reject")
        self.rejectBtn.setObjectName("reject")
        row.addWidget(self.acceptBtn); row.addWidget(self.rejectBtn)
        v.addLayout(row)

        root = QtWidgets.QVBoxLayout(self); root.addWidget(card)

        # Position: top-right
        self.adjustSize()
        scr = QtWidgets.QApplication.primaryScreen().availableGeometry()
        self.move(scr.right() - self.width() - 16, scr.top() + 16)

        self.acceptBtn.clicked.connect(self._accept_manual)
        self.rejectBtn.clicked.connect(self._reject)

        self._timer = QtCore.QTimer(self)
        self._timer.timeout.connect(self._tick)
        self._timer.start(1000)

    def _tick(self):
        self._remaining -= 1
        if self._remaining <= 0:
            self._timer.stop()
            self._auto_next_accept = True
            self._accept_internal()
            return
        self.acceptBtn.setText(f"Accept ({self._remaining})")
        self.timerLabel.setText(f"Auto-save in {self._remaining}s")

    def _accept_manual(self):
        self._auto_next_accept = False
        self._accept_internal()

    def _accept_internal(self):
        if state.session_id:
            bridge.upload_now.emit(self._png, state.session_id, self._auto_next_accept)
            if sound:
                sound.play("ss_auto_accept" if self._auto_next_accept else "ss_accept")
        self.close()

    def _reject(self):
        bridge.rejected.emit()
        if sound: sound.play("ss_reject")
        self.close()

    def sizeHint(self) -> QtCore.QSize:
        """Preferred size for the fixed-position screenshot preview dialog."""
        return QtCore.QSize(300, 240)

# ---------------- iOS-style Toggle ----------------
class ToggleButton(QtWidgets.QAbstractButton):
    toggledAnimated = QtCore.pyqtSignal(bool)
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setCheckable(True)
        self._offset = 0.0
        self._anim = QtCore.QPropertyAnimation(self, b"offset", self)
        self._anim.setDuration(140)
        self._anim.setEasingCurve(QtCore.QEasingCurve.Type.InOutCubic)
        self.setFixedSize(64, 32)
        self.toggled.connect(self._on_toggled)
    def _on_toggled(self, checked: bool):
        self._anim.stop()
        self._anim.setStartValue(self._offset)
        self._anim.setEndValue(1.0 if checked else 0.0)
        self._anim.start()
        self.toggledAnimated.emit(checked)
    def getOffset(self) -> float:
        """Return the toggle knob's current animated offset (0.0-1.0)."""
        return self._offset

    def setOffset(self, v: float) -> None:
        """Set the toggle knob's animated offset and trigger a repaint."""
        self._offset = float(v)
        self.update()
    offset = QtCore.pyqtProperty(float, fget=getOffset, fset=setOffset)
    def paintEvent(self, e):
        p = QtGui.QPainter(self); p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        r = self.rect()
        track = QtGui.QColor("#2b6e3d") if self.isChecked() else QtGui.QColor("#2c3137")
        p.setPen(QtCore.Qt.PenStyle.NoPen); p.setBrush(track)
        p.drawRoundedRect(r.adjusted(1,1,-1,-1), 16, 16)
        knob_d = r.height() - 6
        x = 3 + (r.width() - knob_d - 6) * self._offset
        p.setBrush(QtGui.QColor("#f2f2f2"))
        p.drawEllipse(QtCore.QRectF(x, 3, knob_d, knob_d))

# ---------------- Heartbeat worker ----------------
def heartbeat_worker(interval_sec: int = 15) -> None:
    """Poll loop: send periodic heartbeats and trigger scheduled screenshots while a session is active."""
    while not state.stop_flag:
        if state.session_id:
            now = time.time()
            is_idle = (now - state.last_activity) > state.idle_threshold_sec

            # heartbeat
            try:
                api_post("/heartbeats", data={
                    "session_id": str(state.session_id),
                    "key_count": str(state.key_count),
                    "mouse_count": str(state.mouse_count),
                    "is_idle": "true" if is_idle else "false",
                })
            except Exception as e:
                print("heartbeat failed:", e)

            state.key_count = 0
            state.mouse_count = 0

            # scheduled screenshot (play shutter right when captured)
            if (state.capture_screens and not is_idle and not state.preview_pending
                and (now - state.last_screenshot_ts) >= state.screenshot_interval_sec):
                try:
                    png = take_screenshot_bytes()
                    if sound: sound.play("ss_shutter")
                    state.preview_pending = True
                    bridge.show_preview.emit(png)
                except Exception as e:
                    print("screenshot failed:", e)

        time.sleep(interval_sec)

# ---------------- UI ----------------
class LoginDialog(QtWidgets.QDialog):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("Login")
        f = QtWidgets.QFormLayout(self)
        self.email = QtWidgets.QLineEdit()
        self.pw = QtWidgets.QLineEdit(); self.pw.setEchoMode(QtWidgets.QLineEdit.EchoMode.Password)
        self.btnLogin = QtWidgets.QPushButton("Login")
        self.btnRegister = QtWidgets.QPushButton("Register")
        row = QtWidgets.QHBoxLayout(); row.addWidget(self.btnLogin); row.addWidget(self.btnRegister)
        f.addRow("Email", self.email); f.addRow("Password", self.pw); f.addRow(row)
        self.btnLogin.clicked.connect(self.do_login); self.btnRegister.clicked.connect(self.do_register)

    def do_register(self) -> None:
        """Submit the register form fields to the backend and prompt to log in on success."""
        try:
            api_post("/auth/register", json={"email": self.email.text(), "password": self.pw.text(), "full_name": ""})
            QtWidgets.QMessageBox.information(self, "Success", "Registered. Now login.")
        except Exception as e:
            QtWidgets.QMessageBox.critical(self, "Register failed", str(e))

    def do_login(self) -> None:
        """Authenticate the login form fields and store the session token on success."""
        try:
            res = api_post("/auth/login", json={"email": self.email.text(), "password": self.pw.text()})
            state.token = res["access_token"]; state.user = res["user"]
            if sound: sound.play("login")
            self.accept()
        except Exception as e:
            QtWidgets.QMessageBox.critical(self, "Login failed", str(e))

class MainWindow(QtWidgets.QWidget):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("Time Tracker")
        self.resize(580, 280)

        self.taskBox = QtWidgets.QComboBox()
        self.taskInput = QtWidgets.QLineEdit()
        self.btnAddTask = QtWidgets.QPushButton("Add Task")
        self.btnRefresh = QtWidgets.QPushButton("Refresh Tasks")

        self.toggleSession = ToggleButton()
        self.toggleLabel = QtWidgets.QLabel("Tracker")
        self.chkScreens = QtWidgets.QCheckBox("Screenshots every 10 min"); self.chkScreens.setChecked(True)

        self.timeLabel = QtWidgets.QLabel("00:00:00"); self.timeLabel.setStyleSheet("font-size:18px; font-weight:700;")
        self.status = QtWidgets.QLabel("Idle")

        form = QtWidgets.QFormLayout(); form.addRow("Task", self.taskBox)
        rowNew = QtWidgets.QHBoxLayout(); rowNew.addWidget(self.taskInput); rowNew.addWidget(self.btnAddTask)
        ctrlRow = QtWidgets.QHBoxLayout()
        ctrlRow.addWidget(self.toggleLabel); ctrlRow.addWidget(self.toggleSession); ctrlRow.addSpacing(12)
        ctrlRow.addWidget(self.chkScreens); ctrlRow.addStretch(1)

        v = QtWidgets.QVBoxLayout(self)
        v.addLayout(form); v.addLayout(rowNew); v.addLayout(ctrlRow)
        v.addWidget(self.btnRefresh); v.addWidget(self.timeLabel); v.addWidget(self.status)

        self.btnRefresh.clicked.connect(self.load_tasks)
        self.btnAddTask.clicked.connect(self.add_task)
        self.toggleSession.toggled.connect(self.on_toggle_session)
        self.chkScreens.stateChanged.connect(self.on_toggle_screens)

        self.ui_timer = QtCore.QTimer(self); self.ui_timer.timeout.connect(self.update_time); self.ui_timer.start(1000)
        self.idle_timer = QtCore.QTimer(self); self.idle_timer.timeout.connect(self.check_idle_resume); self.idle_timer.start(1000)

        bridge.show_preview.connect(self.on_show_preview)
        bridge.upload_now.connect(self.on_upload_now)
        bridge.rejected.connect(self.on_rejected)
        bridge.session_started.connect(self.on_session_started)

        self.load_tasks()

    # ---- slots ----
    def on_toggle_screens(self) -> None:
        """Slot: sync the screenshot-capture flag with the checkbox state."""
        state.capture_screens = self.chkScreens.isChecked()

    def on_toggle_session(self, checked: bool):
        state.tracking_enabled = checked
        if checked:
            # manual ON
            started = self.try_start_session()
            if started and sound: sound.play("toggle_on")
        else:
            # manual OFF
            self.force_stop_session()
            if sound: sound.play("toggle_off")

    def try_start_session(self) -> bool:
        if state.session_id is not None:
            return True
        tid = self.taskBox.currentData()
        if not tid:
            QtWidgets.QMessageBox.warning(self, "Select Task", "Please select or create a task first.")
            self.toggleSession.setChecked(False); state.tracking_enabled = False
            return False
        try:
            res = api_post("/sessions/start", json={"task_id": tid})
            state.session_id = res["session_id"]
            state.session_started_at = datetime.now(timezone.utc)
            state.session_started_ts = time.time()
            self.status.setText(f"Running… (session {state.session_id})")
            bridge.session_started.emit(True)   # manual
            return True
        except Exception as e:
            QtWidgets.QMessageBox.critical(self, "Start failed", str(e))
            self.toggleSession.setChecked(False); state.tracking_enabled = False
            return False

    def force_stop_session(self):
        if state.session_id is None:
            state.session_started_at = None
            state.session_started_ts = None
            self.status.setText("Idle")
            return
        if state.session_started_ts is not None:
            state.accumulated_secs += time.time() - state.session_started_ts
        try:
            api_post("/sessions/stop")
        except requests.HTTPError as e:
            resp = getattr(e, "response", None)
            if not (resp is not None and resp.status_code == 400):
                QtWidgets.QMessageBox.critical(self, "Stop failed", str(e))
                self.toggleSession.setChecked(True); state.tracking_enabled = True
                return
        except Exception as e:
            QtWidgets.QMessageBox.critical(self, "Stop failed", str(e))
            self.toggleSession.setChecked(True); state.tracking_enabled = True
            return

        state.session_id = None
        state.session_started_at = None
        state.session_started_ts = None
        self.status.setText("Idle")

    def check_idle_resume(self):
        now = time.time()
        idle = (now - state.last_activity) > state.idle_threshold_sec

        # Auto-pause
        if idle and state.session_id is not None:
            if state.session_started_ts is not None:
                state.accumulated_secs += now - state.session_started_ts
            try:
                api_post("/sessions/stop")
            except requests.HTTPError as e:
                resp = getattr(e, "response", None)
                if not (resp is not None and resp.status_code == 400):
                    print("auto-pause stop error:", e)
            except Exception as e:
                print("auto-pause stop error:", e)
            state.session_id = None
            state.session_started_at = None
            state.session_started_ts = None
            self.status.setText("Paused (idle)")

        # Auto-resume (user back)
        if (not idle) and state.tracking_enabled and state.session_id is None:
            ok = self.try_start_session()
            if ok and sound: sound.play("auto_resume")

    def update_time(self):
        total = state.accumulated_secs
        if state.session_started_ts is not None:
            total += (time.time() - state.session_started_ts)
        t = int(total)
        h, m, s = t // 3600, (t % 3600) // 60, t % 60
        self.timeLabel.setText(f"{h:02d}:{m:02d}:{s:02d}")

    def load_tasks(self):
        try:
            items = api_get("/tasks"); self.taskBox.clear()
            for t in items: self.taskBox.addItem(t["name"], t["id"])
            self.status.setText("Tasks loaded." if self.taskBox.count() else "No tasks yet. Create one.")
        except Exception as e:
            QtWidgets.QMessageBox.critical(self, "Error", f"Failed to load tasks: {e}")

    def add_task(self):
        name = self.taskInput.text().strip()
        if not name:
            QtWidgets.QMessageBox.warning(self, "Missing", "Task name required"); return
        try:
            api_post("/tasks", json={"name": name}); self.taskInput.clear(); self.load_tasks()
        except Exception as e:
            QtWidgets.QMessageBox.critical(self, "Add task failed", str(e))

    # ---- screenshot preview handlers ----
    def on_show_preview(self, png_bytes: bytes):
        self.popup = PreviewPopup(png_bytes, countdown_sec=10)
        self.popup.show()

    def on_upload_now(self, png_bytes: bytes, session_id: int, auto_accept: bool):
        try:
            files = {"screenshot": (f"ss_{int(time.time())}.png", png_bytes, "image/png")}
            data = {"session_id": str(session_id), "key_count": "0", "mouse_count": "0",
                    "is_idle": "false", "note": "accepted_by_user" if not auto_accept else "auto_accepted"}
            api_post("/heartbeats", data=data, files=files)
        except Exception as e:
            QtWidgets.QMessageBox.critical(self, "Upload failed", str(e))
        finally:
            state.last_screenshot_ts = time.time()
            state.preview_pending = False

    def on_rejected(self):
        state.last_screenshot_ts = time.time()
        state.preview_pending = False

    def on_session_started(self, manual: bool):
        # not used further, but kept for extensibility
        pass

# ---------------- Boot ----------------
def main() -> None:
    """Wire up global input listeners, start the heartbeat worker, and launch the Qt app.

    Blocks until the login dialog and (if accepted) the main window close.
    """
    # global listeners
    kl = keyboard.Listener(on_press=on_key)
    ml = mouse.Listener(on_move=on_move, on_click=lambda *a: on_move(), on_scroll=lambda *a: on_move())
    kl.start(); ml.start()

    # worker thread
    threading.Thread(target=heartbeat_worker, daemon=True).start()

    app = QtWidgets.QApplication(sys.argv)
    global sound
    sound = SoundManager(app)

    app.setWindowIcon(QtGui.QIcon("app.ico"))  # optional window icon
    dlg = LoginDialog()
    if dlg.exec() == QtWidgets.QDialog.DialogCode.Accepted:
        win = MainWindow(); win.show()
        sys.exit(app.exec())

if __name__ == "__main__":
    main()


def clamp_percent(value: float) -> float:
    """Clamp a percentage value to the 0-100 range."""
    return max(0.0, min(100.0, value))


def hours_to_seconds(hours: float) -> int:
    """Convert a duration in (possibly fractional) hours to whole seconds."""
    return max(0, int(round(hours * 3600)))


def format_percent_label(value: float) -> str:
    """Format a 0-100 percentage value as a rounded display string like "42%"."""
    return f"{round(max(0.0, min(100.0, value)))}%"


# this is the top tracker
# and use for self-hosted tracking

def days_to_seconds(days: float) -> int:
    """Convert a (possibly fractional) duration in days to whole seconds.

    Inverse of the backend's seconds_to_days(), for code that tracks
    long-running totals in days but needs seconds for storage/display.
    """
    return max(0, int(round(days * 86400)))



def seconds_to_days(total_seconds: int) -> float:
    """Convert a duration in seconds to days, rounded to two decimal places.

    Inverse of days_to_seconds(); mirrors the backend's seconds_to_days()
    for UI code that reports very long tracked durations in whole days.
    """
    return round(max(0, int(total_seconds)) / 86400, 2)


def minutes_to_hours(minutes: float) -> float:
    """Convert a duration in minutes to fractional hours, rounded to 2 decimals.

    Inverse of the backend's minutes_to_hours(); kept here so UI code can
    convert tracked minutes to hours without round-tripping through the API.
    """
    return round(max(0.0, minutes) / 60, 2)


def hours_to_minutes(hours: float) -> float:
    """Convert a duration in (possibly fractional) hours to minutes.

    Complement to minutes_to_hours(); handy for UI code that needs to
    go the other direction without round-tripping through seconds.
    """
    return round(max(0.0, float(hours)) * 60, 2)


def seconds_to_weeks(total_seconds: int) -> float:
    """Convert a duration in seconds to weeks, rounded to two decimal places.

    Companion to seconds_to_days(); for UI code reporting very long
    tracked totals in whole weeks instead of days.
    """
    return round(max(0, int(total_seconds)) / 604800, 2)


def weeks_to_seconds(weeks: float) -> int:
    """Convert a (possibly fractional) duration in weeks to whole seconds.

    Inverse of seconds_to_weeks(); lets UI code accept a duration in
    weeks and store/compare it as seconds like the rest of the app.
    """
    return max(0, int(round(weeks * 604800)))


def minutes_to_seconds(minutes: float) -> int:
    """Convert a (possibly fractional) duration in minutes to whole seconds.

    Inverse of seconds_to_minutes(); lets UI code accept a duration in
    minutes and store/compare it as seconds like the rest of the app.
    """
    return max(0, int(round(minutes * 60)))


def minutes_to_days(minutes: float) -> float:
    """Convert a duration in minutes to fractional days, rounded to two decimals.

    Companion to days_to_seconds()/seconds_to_days(); lets UI code convert
    tracked minutes straight to days without round-tripping through seconds.
    """
    return round(max(0.0, minutes) / 1440, 2)


def days_to_hours(days: float) -> float:
    """Convert a (possibly fractional) duration in days to hours.

    Companion to hours_to_minutes()/minutes_to_hours(); lets UI code
    report a tracked day-count directly in hours without round-tripping
    through seconds.
    """
    return round(max(0.0, float(days)) * 24, 2)


def hours_to_days(hours: float) -> float:
    """Convert a (possibly fractional) duration in hours to fractional days.

    Companion to days_to_hours()/minutes_to_days(); completes the
    hours<->days conversion pair used by the duration-formatting helpers.
    """
    return round(max(0.0, float(hours)) / 24, 2)


def weeks_to_days(weeks: float) -> float:
    """Convert a (possibly fractional) duration in weeks to fractional days.

    Companion to days_to_hours()/hours_to_days(); completes the
    weeks<->days conversion pair used by the duration-formatting helpers.
    """
    return round(max(0.0, float(weeks)) * 7, 2)


def weeks_to_minutes(weeks: float) -> float:
    """Convert a (possibly fractional) duration in weeks to minutes.

    Companion to weeks_to_days()/weeks_to_seconds(); lets UI code report
    a tracked week-count directly in minutes without round-tripping
    through seconds.
    """
    return round(max(0.0, float(weeks)) * 10080, 2)


def seconds_to_percent_of_day(seconds: int) -> float:
    """Convert a duration in whole seconds to the percentage of a 24-hour day it represents."""
    return round((max(0, int(seconds)) / 86400) * 100, 2)


def minutes_to_weeks(minutes: float) -> float:
    """Convert a (possibly fractional) duration in minutes to fractional weeks.

    Companion to weeks_to_minutes()/seconds_to_weeks(); completes the
    minutes<->weeks conversion pair used by the duration-formatting helpers.
    """
    return round(max(0.0, float(minutes)) / 10080, 2)


def days_to_weeks(days: float) -> float:
    """Convert a (possibly fractional) duration in days to fractional weeks.

    Companion to weeks_to_days()/minutes_to_weeks(); completes the
    days<->weeks conversion pair used by the duration-formatting helpers.
    """
    return round(max(0.0, float(days)) / 7, 2)


def hours_to_weeks(hours: float) -> float:
    """Convert a (possibly fractional) duration in hours to fractional weeks.

    Companion to weeks_to_minutes()/days_to_weeks(); completes the
    hours<->weeks conversion pair used by the duration-formatting helpers.
    """
    return round(max(0.0, float(hours)) / 168, 2)

def weeks_to_hours(weeks: float) -> float:
    """Convert a (possibly fractional) duration in weeks to fractional hours.

    Companion to hours_to_weeks()/weeks_to_days(); completes the
    weeks<->hours conversion pair used by the duration-formatting helpers.
    """
    return round(max(0.0, float(weeks)) * 168, 2)

def days_to_minutes(days: float) -> float:
    """Convert a (possibly fractional) duration in days to fractional minutes.

    Companion to minutes_to_days()/days_to_hours(); completes the
    days<->minutes conversion pair used by the duration-formatting helpers.
    """
    return round(max(0.0, float(days)) * 1440, 2)


def minutes_to_business_days(minutes: float, hours_per_day: float = 8.0) -> float:
    """Convert a (possibly fractional) duration in minutes to fractional business days.

    Companion to days_to_minutes()/hours_to_days(); uses an 8-hour workday
    by default so elapsed tracked time can be expressed in work-day units.
    """
    return round(max(0.0, float(minutes)) / (max(0.1, float(hours_per_day)) * 60), 2)

def business_days_to_minutes(days: float, hours_per_day: float = 8.0) -> float:
    """Convert a (possibly fractional) count of business days to minutes.

    Companion to minutes_to_business_days(); uses an 8-hour workday by
    default so planned work-day estimates can be expressed as minutes.
    """
    return round(max(0.0, float(days)) * max(0.1, float(hours_per_day)) * 60, 2)


def business_days_to_hours(days: float, hours_per_day: float = 8.0) -> float:
    """Convert a (possibly fractional) count of business days to hours.

    Companion to business_days_to_minutes(); uses an 8-hour workday by
    default so planned work-day estimates can be expressed as hours.
    """
    return round(max(0.0, float(days)) * max(0.1, float(hours_per_day)), 2)

