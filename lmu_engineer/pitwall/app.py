"""Virtual Pit Wall: live pit wall, race planner and session analysis for Le Mans Ultimate.

Three workspaces: Live (telemetry and pit wall), Plan (race setup, stint plan, car setup) and
Analysis (past sessions from LMU's own telemetry files and the tool's recordings).

Run on the PC running the game (engineer slot or driving), on a second monitor:

    python app.py                     live data from LMU's own shared memory (LMU_Data)
    python app.py --mock              simulated three class race, no game needed
    python app.py --mock --engineer   simulation as an engineer (no player car)
    python app.py --mock --dead       ...and with remote telemetry channels zeroed
    python app.py --shots DIR         headless: run the simulation and save screenshots
"""
import argparse
import json
import math
import os
import sys
import tempfile
import threading
import time

import numpy as np
import pyqtgraph as pg
from pyqtgraph.Qt import QtCore, QtGui, QtWidgets

from pitwall.live import pit_analysis as analysis
from pitwall import paths
from pitwall.game import channels
from pitwall.live import live_timing as LT
from pitwall.analysis import lmu_files
from pitwall.plan import planner as P
from pitwall.plan import race_data as RD
from pitwall.analysis import results_xml as RX
from pitwall.analysis import session_analysis as SA
from pitwall.game import sources
from pitwall.analysis.analysis_ui import AnalysisWorkspace, channel_menu, distance_axis
from pitwall.live.excel_link import ExcelLink
from pitwall.analysis.library import Library, norm_track
from pitwall.game.recorder import SessionRecorder
from pitwall.game.telemetry_file import TelemetryWriter
from pitwall.plan.planner_ui import CarSetupTab, PlannerHub, RaceSetupTab, StintPlanTab
from pitwall.live.live_ui import LiveMap, RaceControlTab, TimingTab, WeatherTab
from pitwall.live.ring import GHOST, Ring
from pitwall.live.track import TrackModel
from pitwall.watchdog import Watchdog

# what the app writes lives in userdata/ (beside the .exe when built); what it ships with in resources/
HERE = paths.USER
APP_NAME = "Virtual Pit Wall"
ICON = paths.resource("icon.png")
SETTINGS = os.path.join(HERE, "settings.json")

SESSION_COL = {"practice": ("#1f5f8b", "#ffffff"), "qualifying": ("#7a3fa8", "#ffffff"),   # (background, text)
               "warm-up": ("#5b6672", "#ffffff"), "race": ("#2f8f4e", "#ffffff")}
PHASES = {0: "Before session", 1: "Recon laps", 2: "Grid walk", 3: "Formation", 4: "Countdown",
          5: "Green", 6: "Full course yellow", 7: "Stopped", 8: "Session over", 9: "Paused"}
CLASS_COLOURS = {"Hypercar": "#e5484d", "LMP2": "#3e63dd", "LMGT3": "#30a46c", "LMP3": "#ab4aba",
                 "GTE": "#f5a524"}
SPARE_COLOURS = ["#12a594", "#f76b15", "#d6409f", "#8e4ec6"]
BG, PANEL, FG, DIM = "#0f1318", "#171c23", "#d5dbe3", "#7d8794"
# car panel accents
P_ACC, P_LINE, P_TRACK = "#4cc2ff", "#2a313b", "#232a33"
P_GREEN, P_RED, P_AMBER, P_BLUE, P_PURPLE = "#30a46c", "#e5484d", "#f5a524", "#4cc2ff", "#c77dff"

DEFAULTS = {"mode": "observed", "lane_loss": 25.0, "service": 35.0, "assume_due": True,
            "default_stint": 0, "t_ref": 0.0, "window": 12.0, "other_classes": True,
            "plots": channels.DEFAULT_PLOTS, "ref_mode": analysis.REF_DRIVER, "team": "",
            "ring_all": False, "last_call_s": 5.0, "marker_s": 30.0, "use_fuel": True,
            "excel_live": True, "excel_book": "", "lmu_dir": lmu_files.DEFAULT_DIR,
            "pit_view": "ring", "pit_opts": False}



def fmt_time(t):
    if t is None or t <= 0 or (isinstance(t, float) and math.isnan(t)):
        return "-"
    m, s = divmod(t, 60)
    return f"{int(m)}:{s:06.3f}"


def fmt_hms(t):
    t = max(0, int(t))
    return f"{t // 3600}:{t % 3600 // 60:02d}:{t % 60:02d}"


def fnum(v, fmt="{:.1f}"):
    return "-" if v is None or (isinstance(v, float) and math.isnan(v)) else fmt.format(v)


def load_json(path):
    try:
        with open(path) as f:
            return json.load(f)
    except Exception:
        return {}


class MainWindow(QtWidgets.QMainWindow):
    def __init__(self, source, settings, log_enabled=True, headless=False, root=None, user_dir=HERE):
        """user_dir: where race files, setups, track profiles and references are written (userdata/, or a
        scratch folder for headless runs); root: the folder holding sessions/ (default user_dir)."""
        super().__init__()
        root = root or user_dir
        self.user_dir = user_dir
        self.profiles_path = os.path.join(user_dir, "tracks.json")
        self.refdir = os.path.join(user_dir, "refs")
        self.source = source
        self.s = dict(DEFAULTS, **settings)
        if not settings.get("plots_all"):      # once: every trace the game sends of another driver's car
            self.s["plots"] = list(self.s["plots"]) + [k for k in channels.ENGINEER_PLOTS if k not in self.s["plots"]]
            self.s["plots_all"] = True
        if "pit_opts" not in settings:         # settings from before the table could show traffic
            self.s["other_classes"] = True
        self.headless = headless
        self.hub = PlannerHub(user_dir, headless=headless)
        self.hub.entry_models = lambda: RD.entry_models(RX.folder_from_telemetry(self.s.get("lmu_dir")))
        self.lib = Library(root, self.s.get("lmu_dir"))
        self.rec = SessionRecorder(self.lib.dirs["recorded"])
        # never from or into the saved settings: a run started with recording off used to turn it off for good
        self.rec.enabled = bool(log_enabled)
        # the engineered car's telemetry as a .duckdb in LMU's telemetry folder: never of a simulated race
        self.tel_rec = None
        if log_enabled and not headless and isinstance(source, sources.LmuSource):
            self.tel_rec = TelemetryWriter(os.path.join(self.lib.root, "live"), lambda: self.lib.lmu_dir,
                                           self.lib.dirs["imported"], self.lib.venue)
        self._t0 = time.time()
        self._ws_decided = False
        self._live_seen = 0.0
        self._teams = None
        self._setups_key = None
        self.tracker = analysis.StintTracker()
        self.tracker.use_fuel = bool(self.s["use_fuel"])
        self.laps = analysis.LapRecorder()
        self.laps.ref_mode = self.s["ref_mode"]
        self.line = analysis.LineLogger()
        self.trackm = TrackModel(os.path.join(user_dir, "tracks"))
        self.health = channels.ChannelHealth()
        self.board = LT.TimingBoard()             # live timing: sectors, laps, bests per class
        self.rc = LT.RaceControl()                # race events read from the timing data
        self.weather = LT.WeatherLog()
        self._ses_id = None
        self.excel = ExcelLink()
        self.snap = None
        self.me = None
        self.own = None
        self.tick = 0
        self.class_order = []
        self.car_choice = None            # None = automatic
        self._choice = None               # the chosen car's (driver, vehicle): ids are not for life
        self._choice_lost = False
        self._moved = False
        self.track = None
        self.model = ""
        self.n_losses = 0
        self.profiles = load_json(self.profiles_path)
        self._plot_sig = None
        self.setWindowTitle(APP_NAME)
        self.resize(1600, 980)
        self.setStyleSheet(f"""
            QMainWindow, QWidget {{ background: {BG}; color: {FG}; font-size: 13px; }}
            QTabWidget::pane {{ border: 1px solid #222a33; }}
            QTabBar::tab {{ background: {PANEL}; padding: 8px 18px; border: 1px solid #222a33; }}
            QTabBar::tab:selected {{ background: #232b36; }}
            QTabWidget#ws > QTabBar::tab {{ font-size: 14px; font-weight: bold; padding: 9px 30px;
                                            min-width: 90px; }}
            QTabWidget#ws > QTabBar::tab:selected {{ background: #1d3a52; color: #ffffff; }}
            QTableWidget, QListWidget {{ background: {PANEL}; gridline-color: #222a33; }}
            QHeaderView::section {{ background: #1f2630; padding: 4px; border: 0; }}
            QGroupBox {{ border: 1px solid #222a33; margin-top: 12px; padding-top: 8px; }}
            QGroupBox::title {{ subcontrol-origin: margin; left: 8px; color: {DIM}; }}
            QDoubleSpinBox, QSpinBox, QComboBox, QLineEdit {{ background: #1f2630; padding: 3px; border: 1px solid #2b3340; }}
            QPushButton {{ background: #232b36; border: 1px solid #2b3340; padding: 5px 10px; }}
            QPushButton:hover {{ background: #2b3540; }}
            QRadioButton::indicator, QCheckBox::indicator {{ width: 12px; height: 12px; border: 1px solid {DIM}; background: #1f2630; }}
            QRadioButton::indicator {{ border-radius: 7px; }}
            QRadioButton::indicator:checked, QCheckBox::indicator:checked {{ background: #4cc2ff; }}
            QToolTip {{ background: #232b36; color: {FG}; border: 1px solid #3b4550; }}
        """)
        pg.setConfigOption("background", PANEL)
        pg.setConfigOption("foreground", FG)
        pg.setConfigOptions(antialias=False)

        top = QtWidgets.QHBoxLayout()
        self.ses_badge = QtWidgets.QLabel("")        # which session is running
        self.ses_badge.setAlignment(QtCore.Qt.AlignCenter)
        self.ses_badge.hide()
        top.addWidget(self.ses_badge)
        self.status = QtWidgets.QLabel("Starting")
        self.status.setStyleSheet(f"padding:6px; background:{PANEL}; font-size:14px;")
        top.addWidget(self.status, 1)
        self.live_opts = QtWidgets.QWidget()        # car choice and team name: only used live, only shown on LIVE
        lo = QtWidgets.QHBoxLayout(self.live_opts)
        lo.setContentsMargins(0, 0, 0, 0)
        lo.addWidget(QtWidgets.QLabel("Car"))
        self.car_combo = QtWidgets.QComboBox()
        self.car_combo.setMinimumWidth(320)
        self.car_combo.addItem("Automatic", None)
        self.car_combo.currentIndexChanged.connect(lambda _i: self._choose_car(self.car_combo.currentData()))
        lo.addWidget(self.car_combo)
        self.rec_tick = QtWidgets.QCheckBox("Record")
        self.rec_tick.setEnabled(False)
        self.rec_tick.setVisible(self.tel_rec is not None)
        self.rec_tick.clicked.connect(self._record_ticked)
        lo.addWidget(self.rec_tick)
        lo.addWidget(QtWidgets.QLabel("Team name contains"))
        self.team_edit = QtWidgets.QLineEdit(self.s["team"])
        self.team_edit.setMaximumWidth(200)
        self.team_edit.setPlaceholderText("e.g. DKR Engineering")
        self.team_edit.textChanged.connect(lambda t: self._set("team", t.strip()))
        lo.addWidget(self.team_edit)
        top.addWidget(self.live_opts)
        self.live_flag = QtWidgets.QPushButton("")
        self.live_flag.setStyleSheet("background:#5a1d1f; color:#ffd7d7; font-weight:bold; padding:5px 12px;")
        self.live_flag.setToolTip("A live session is running: click to go to the Live workspace")
        self.live_flag.clicked.connect(lambda: self.ws.setCurrentWidget(self.live_ws))
        self.live_flag.hide()
        top.addWidget(self.live_flag)

        # three workspaces: Live, Plan and Analysis, each with its own tabs
        self.live_ws = QtWidgets.QTabWidget()
        self.live_ws.addTab(self._build_telemetry(), "Telemetry")
        self.live_ws.addTab(self._build_pit(), "Pit wall")
        self.timing_tab = TimingTab(self.colour)
        self.rc_tab = RaceControlTab()
        self.live_ws.addTab(self.timing_tab, "Timing")
        self.live_ws.addTab(self.rc_tab, "Race control")
        self.weather_tab = WeatherTab()
        self.live_ws.addTab(self.weather_tab, "Weather")
        self.plan_ws = QtWidgets.QTabWidget()
        self.race_tab = RaceSetupTab(self.hub, self._build_excel_box(), self._build_stint_box())
        self.plan_tab = StintPlanTab(self.hub)
        self.setup_tab = CarSetupTab(self.hub)
        self.plan_ws.addTab(self.race_tab, "Race setup")
        self.plan_ws.addTab(self.plan_tab, "Stint plan")
        self.plan_ws.addTab(self.setup_tab, "Car setup")
        self.an_ws = AnalysisWorkspace(root, self.lib, self.s, self._set_lmu_dir, self._send_reference,
                                       self._copy_setup)
        self.ws = QtWidgets.QTabWidget()
        self.ws.setObjectName("ws")
        self.ws.addTab(self.live_ws, "LIVE")
        self.ws.addTab(self.plan_ws, "PLAN")
        self.ws.addTab(self.an_ws, "ANALYSIS")
        self.ws.currentChanged.connect(lambda _i: self._live_flag())
        st = self.an_ws.st
        st.tags_changed.connect(lambda: self._send_reference(True, auto=True))
        st.tags_changed.connect(self._sd_fill)
        st.entries_changed.connect(self._sd_fill)
        self.hub.changed.connect(self._sd_fill)
        self._sd_fill()
        st.entries_changed.connect(self._session_setups)
        self.hub.changed.connect(self._session_setups)
        box = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(box)
        lay.setContentsMargins(6, 6, 6, 6)
        lay.addLayout(top)
        lay.addWidget(self.ws, 1)
        self.setCentralWidget(box)
        self.timer = QtCore.QTimer(self)
        self.timer.timeout.connect(self.step)
        self.timer.start(33)
        self.watchdog = None if headless else Watchdog(os.path.join(user_dir, "freezes.log"))
        self.tracker.default_stint["*"] = int(self.s["default_stint"]) or 0

    # ================================================================== building
    def _spin(self, key, lo, hi, step=1.0, dec=1, suffix=""):
        sp = QtWidgets.QDoubleSpinBox()
        sp.setRange(lo, hi)
        sp.setSingleStep(step)
        sp.setDecimals(dec)
        sp.setSuffix(suffix)
        sp.setValue(float(self.s[key]))
        sp.valueChanged.connect(lambda v, k=key: self._set(k, v))
        return sp

    def _check(self, key, text):
        cb = QtWidgets.QCheckBox(text)
        cb.setChecked(bool(self.s[key]))
        cb.toggled.connect(lambda v, k=key: self._set(k, v))
        return cb

    def _set(self, k, v):
        self.s[k] = v
        if k == "default_stint":
            self.tracker.default_stint["*"] = int(v) or 0
        elif k == "use_fuel":
            self.tracker.use_fuel = bool(v)

    # ------------------------------------------------------------------ telemetry tab
    AXIS_W = 46
    # share of the height each trace takes: what is read off needs more than what only steps
    PLOT_H = {"gear": 6, "steer": 8, "rpm": 8, "vert_g": 6}
    NON_NEGATIVE = {"speed", "rpm", "fuel", "ve", "hybrid", "tyre_t", "tyre_p", "tyre_w", "brake_t", "temps",
                    "aids", "tc_detail", "lico", "tl"}

    def _build_telemetry(self):
        w = QtWidgets.QWidget()
        lay = QtWidgets.QHBoxLayout(w)
        self.gl = pg.GraphicsLayoutWidget()
        lay.addWidget(self.gl, 1)
        side = QtWidgets.QVBoxLayout()
        row = QtWidgets.QHBoxLayout()
        row.addWidget(QtWidgets.QLabel("Reference"))
        self.ref_combo = QtWidgets.QComboBox()
        for lab, val in (("Driver's best lap", analysis.REF_DRIVER), ("Car's best lap (any driver)", analysis.REF_CAR),
                         ("Saved reference", analysis.REF_SAVED)):
            self.ref_combo.addItem(lab, val)
        self.ref_combo.setCurrentIndex(max(0, self.ref_combo.findData(self.s["ref_mode"])))
        self.ref_combo.currentIndexChanged.connect(self._ref_mode)
        row.addWidget(self.ref_combo, 1)
        side.addLayout(row)
        row = QtWidgets.QHBoxLayout()
        b = QtWidgets.QPushButton("Save reference")
        b.setToolTip("Save the current reference lap (or the car's best) for this track, car and class")
        b.clicked.connect(self._save_ref)
        row.addWidget(b)
        self.ch_btn = QtWidgets.QPushButton("Channels")
        menu, self.plot_actions = channel_menu(self, channels.LIVE_PLOTS, self.s["plots"], self._plots_changed)
        self.ch_btn.setMenu(menu)
        row.addWidget(self.ch_btn)
        side.addLayout(row)
        self.ref_lbl = QtWidgets.QLabel("-")
        self.ref_lbl.setStyleSheet(f"color:{DIM};")
        self.ref_lbl.setWordWrap(True)
        side.addWidget(self.ref_lbl)
        self.num = QtWidgets.QLabel("-")
        self.num.setStyleSheet(f"background:{PANEL}; border:1px solid {P_LINE}; border-radius:6px; padding:8px 10px;")
        self.num.setAlignment(QtCore.Qt.AlignTop)
        self.num.setTextFormat(QtCore.Qt.RichText)
        self.live_lbl = QtWidgets.QLabel("-")      # what the car is doing this instant
        self.live_lbl.setStyleSheet(f"background:{PANEL}; border:1px solid {P_LINE}; border-radius:6px; "
                                    "padding:4px 10px;")
        self.live_lbl.setTextFormat(QtCore.Qt.RichText)
        side.addWidget(self.live_lbl)
        side.addWidget(self.num)
        self.lap_table = QtWidgets.QTableWidget(0, 6)
        self.lap_table.setHorizontalHeaderLabels(["Lap", "Time", "Driver", "Fuel", "VE", "Clean"])
        self.lap_table.horizontalHeader().setSectionResizeMode(QtWidgets.QHeaderView.Stretch)
        self.lap_table.verticalHeader().hide()
        side.addWidget(self.lap_table, 1)
        holder = QtWidgets.QWidget()
        holder.setLayout(side)
        holder.setFixedWidth(430)
        lay.addWidget(holder)
        self._rebuild_plots(force=True)
        return w

    def _ref_mode(self):
        self.s["ref_mode"] = self.ref_combo.currentData()
        self.laps.ref_mode = self.s["ref_mode"]

    def _plots_changed(self):
        self.s["plots"] = [pid for pid in channels.LIVE_PLOT_IDS if self.plot_actions[pid].isChecked()]
        self._rebuild_plots(force=True)

    def _sent(self, k):
        """Whether the game sends this channel for the car on show."""
        o = self.own
        if o is None or o.source != "telemetry":
            return self.health.alive(k)
        return (o.ch.get(k) is not None or k in self.health.lo) and self.health.alive(k)

    def _sync_channels(self):
        """The Channels menu offers only what the game sends for this car."""
        sent = {pid: any(self._sent(k) for k, _c in chans) for pid, _t, _u, chans, *_ in channels.LIVE_PLOTS}
        for pid, a in self.plot_actions.items():
            a.setVisible(sent[pid])
        for head, sep, pids in self.ch_btn.menu().heads:
            some = any(sent[p] for p in pids)
            head.setVisible(some)
            if sep is not None:
                sep.setVisible(some)

    def _visible_plots(self):
        out = []
        for pid, title, unit, chans, step, yr, _ in channels.LIVE_PLOTS:
            if pid not in self.s["plots"]:
                continue
            live = [(k, c) for k, c in chans if self._sent(k)]
            if live:
                out.append((pid, title, unit, live, step, yr))
        return out

    def _rebuild_plots(self, force=False):
        vis = self._visible_plots()
        sig = tuple((v[0], tuple(k for k, _ in v[3])) for v in vis)
        if sig == self._plot_sig and not force:
            return
        self._plot_sig = sig
        self.gl.clear()
        self.gl.ci.layout.setSpacing(2)
        self.gl.ci.setContentsMargins(2, 2, 2, 2)
        self.curves, self.ref_curves, self.cursors = {}, {}, []
        self.plots = []
        # thin strip on top holding the corner numbers, so they never sit on a trace
        strip = self.gl.addPlot(row=0, col=0)
        strip.setMenuEnabled(False)
        strip.setMouseEnabled(x=True, y=False)
        strip.hideAxis("bottom")
        strip.getAxis("left").setStyle(showValues=False)
        strip.getAxis("left").setPen(pg.mkPen(None))
        strip.getAxis("left").setWidth(self.AXIS_W)
        strip.setYRange(0, 1, padding=0)
        strip.setMinimumHeight(22)
        strip.setMaximumHeight(22)
        self.corner_strip = strip
        rows = [("delta", "Delta to reference", "s, + is slower", [("delta", "#ffd60a")], False, None)] + vis
        self._plot_yr, self._plot_vals = [], []
        for i, (pid, title, unit, chans, step, yr) in enumerate(rows):
            # value-axis floor/ceiling: the plot's fixed range, or a zero floor for non-negative channels
            self._plot_yr.append(yr or ((0, None) if pid in self.NON_NEGATIVE else None))
            p = self.gl.addPlot(row=i + 1, col=0)
            names = ""
            self._plot_vals.append((p, f"<span style='color:{DIM}'>{title}" + (f" ({unit})" if unit else "")
                                    + "</span>", chans))
            p.setTitle(f"<span style='color:{DIM}'>{title}" + (f" ({unit})" if unit else "") + f"</span>{names}",
                       size="9pt", justify="left")
            p.titleLabel.setMaximumHeight(18)                 # pyqtgraph keeps 30 px: the traces need it more
            p.layout.setRowFixedHeight(0, 18)
            p.showGrid(x=True, y=True, alpha=0.15)
            p.setMenuEnabled(False)
            p.setMouseEnabled(x=True, y=False)    # zoom and pan along the lap only; values scale themselves
            p.hideButtons()
            ax = p.getAxis("left")
            ax.setWidth(self.AXIS_W)
            ax.enableAutoSIPrefix(False)
            p.getAxis("bottom").enableAutoSIPrefix(False)
            p.setXLink(strip)
            if yr:
                p.setYRange(*yr)
            p.getAxis("bottom").setStyle(showValues=False)     # one shared distance scale, in its own row
            p.getAxis("bottom").setHeight(4)
            self.gl.ci.layout.setRowStretchFactor(i + 1, self.PLOT_H.get(pid, 10))
            if pid == "delta":
                p.addLine(y=0, pen=pg.mkPen("#7d8794", style=QtCore.Qt.DashLine))
                p.enableAutoRange(axis="y", enable=False)
                p.setYRange(-1, 1)
            for k, col in chans:
                self.curves[k] = p.plot(pen=pg.mkPen(col, width=2), stepMode=None)
                if k != "delta":
                    c = QtGui.QColor(col)
                    c.setAlpha(150)
                    self.ref_curves[k] = p.plot(pen=pg.mkPen(c, width=1, style=QtCore.Qt.DashLine))
            cur = pg.InfiniteLine(angle=90, pen=pg.mkPen("#ffffff", width=1))
            p.addItem(cur)
            self.cursors.append(cur)
            self.plots.append(p)
        self.gl.ci.layout.setRowStretchFactor(0, 0)
        distance_axis(self.gl, len(rows) + 1, strip, self.AXIS_W)
        self.delta_plot = self.plots[0]
        self._xr = None
        self._lock_axes(self.laps.L)
        self._corner_items = []
        self._draw_corners()

    def _lock_axes(self, L):
        """Distance is held to 0..lap length: zoom in and pan within the lap, never past either end."""
        for p in [self.corner_strip] + self.plots:
            p.getViewBox().setLimits(xMin=0, xMax=L, minXRange=50, maxXRange=L)
            p.setXRange(0, L, padding=0)
        # fixed ranges (pedals, gear, steering) cannot be panned or zoomed off either
        # channels that cannot go below zero never show a negative scale either
        for p, yr in zip(self.plots, self._plot_yr):
            if yr:
                p.getViewBox().setLimits(yMin=yr[0], yMax=yr[1])

    def _draw_corners(self):
        self.rc.corners = list(self.trackm.corners)       # race control names the corner a car went off at
        if not getattr(self, "plots", None):
            return
        for p, it in self._corner_items:
            p.removeItem(it)
        self._corner_items = []
        for d, lab in self.trackm.corners:
            for p in self.plots:
                ln = pg.InfiniteLine(pos=d, angle=90, pen=pg.mkPen((90, 100, 115, 90), width=1))
                p.addItem(ln)
                self._corner_items.append((p, ln))
            t = pg.TextItem(lab, color="#c9d1da", anchor=(0.5, 0.5))
            t.setPos(d, 0.5)
            self.corner_strip.addItem(t)
            self._corner_items.append((self.corner_strip, t))
        self._corner_sig = len(self.trackm.corners)

    # ------------------------------------------------------------------ pit tab
    def _build_pit(self):
        w = QtWidgets.QWidget()
        lay = QtWidgets.QHBoxLayout(w)
        left = QtWidgets.QVBoxLayout()
        self.headline = QtWidgets.QLabel("-")
        self.headline.setStyleSheet("font-size:16px; padding:4px;")
        self.headline.setWordWrap(True)
        left.addWidget(self.headline)
        row = QtWidgets.QHBoxLayout()
        row.addWidget(QtWidgets.QLabel("View"))
        self.view_btns = QtWidgets.QButtonGroup(w)
        self.view_btns.setExclusive(True)
        for key, name, tip in (("ring", "Ring", "The pit window ring"),
                               ("map", "Track map", "The live track map with every car at its position"),
                               ("both", "Both", "Ring and track map side by side")):
            b = QtWidgets.QPushButton(name)
            b.setMinimumWidth(96)
            b.setCheckable(True)
            b.setToolTip(tip)
            b.setStyleSheet("QPushButton { padding:4px 14px; } "
                            "QPushButton:checked { background:#1d3a52; color:#ffffff; font-weight:bold; }")
            b.setChecked(self.s["pit_view"] == key)
            b.setProperty("view", key)
            self.view_btns.addButton(b)
            row.addWidget(b)
        self.view_btns.buttonClicked.connect(lambda b: self._set_pit_view(b.property("view")))
        row.addStretch(1)
        left.addLayout(row)
        views = QtWidgets.QHBoxLayout()
        self.ring = Ring()
        self.live_map = LiveMap()
        views.addWidget(self.ring, 1)
        views.addWidget(self.live_map, 1)
        left.addLayout(views, 1)
        self._set_pit_view(self.s["pit_view"])
        lay.addLayout(left, 3)
        right = QtWidgets.QVBoxLayout()
        self.pit_opts = QtWidgets.QWidget()      # the settings, tucked away to give the tables the room
        opts = QtWidgets.QVBoxLayout(self.pit_opts)
        opts.setContentsMargins(0, 0, 0, 0)
        self.opts_btn = QtWidgets.QPushButton("Pit settings")
        self.opts_btn.setCheckable(True)
        self.opts_btn.setChecked(bool(self.s["pit_opts"]))
        self.opts_btn.setToolTip("Show or hide the stop loss and display settings")
        self.opts_btn.toggled.connect(self._show_pit_opts)
        right.addWidget(self.opts_btn)
        right.addWidget(self.pit_opts)
        box = QtWidgets.QGroupBox("Stop time loss")
        form = QtWidgets.QFormLayout(box)
        self.mode_manual = QtWidgets.QRadioButton("Manual: pit lane loss + service")
        self.mode_obs = QtWidgets.QRadioButton("Auto: observed from the field, saved per track")
        (self.mode_obs if self.s["mode"] == "observed" else self.mode_manual).setChecked(True)
        self.mode_manual.toggled.connect(lambda on: self._set("mode", "manual" if on else "observed"))
        form.addRow(self.mode_manual)
        form.addRow("Pit lane loss", self._spin("lane_loss", 0, 120, 0.5, 1, " s"))
        form.addRow("Service time", self._spin("service", 0, 300, 1, 1, " s"))
        form.addRow(self.mode_obs)
        self.obs_lbl = QtWidgets.QLabel("none yet")
        form.addRow("Observed", self.obs_lbl)
        opts.addWidget(box)
        box = QtWidgets.QGroupBox("Prediction and display")
        form = QtWidgets.QFormLayout(box)
        form.addRow("Reference lap (0 = auto)", self._spin("t_ref", 0, 600, 0.5, 1, " s"))
        form.addRow("Rivals' stint if unseen (0 = auto)", self._spin("default_stint", 0, 80, 1, 0, " laps"))
        form.addRow("Traffic window", self._spin("window", 3, 40, 1, 0, " s"))
        form.addRow("Last call before pit entry", self._spin("last_call_s", 0, 30, 0.5, 1, " s"))
        form.addRow("Markers either side of rejoin", self._spin("marker_s", 0, 90, 5, 0, " s"))
        form.addRow(self._check("assume_due", "Rivals due in also stop (estimate)"))
        form.addRow(self._check("use_fuel", "Use rivals' fuel level for their stop windows"))
        form.addRow(self._check("ring_all", "Ring: show all classes"))
        form.addRow(self._check("other_classes", "Table: show other classes"))
        row = QtWidgets.QHBoxLayout()
        b = QtWidgets.QPushButton("Save track file")
        b.setToolTip("Writes tracks/<track>.json with the detected corners so the labels can be "
                     "corrected against the circuit map")
        b.clicked.connect(self._save_track)
        row.addWidget(b)
        self.track_lbl = QtWidgets.QLabel("-")
        self.track_lbl.setStyleSheet(f"color:{DIM};")
        self.track_lbl.setWordWrap(True)
        row.addWidget(self.track_lbl, 1)
        form.addRow(row)
        opts.addWidget(box)
        self.pit_opts.setVisible(bool(self.s["pit_opts"]))

        def table(title, heads, tip):
            lab = QtWidgets.QLabel(title)
            lab.setStyleSheet(f"color:{P_ACC}; font-weight:bold; padding-top:4px;")
            right.addWidget(lab)
            t = QtWidgets.QTableWidget(0, len(heads))
            t.setHorizontalHeaderLabels(heads)
            t.verticalHeader().hide()
            t.verticalHeader().setDefaultSectionSize(26)
            t.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
            t.setSelectionMode(QtWidgets.QAbstractItemView.NoSelection)
            hh = t.horizontalHeader()
            hh.setSectionResizeMode(QtWidgets.QHeaderView.Stretch)
            t.setToolTip(tip)
            right.addWidget(t, 1)
            return t
        self.rel_table = table("RELATIVE: cars around you on the road now",
                               ["Gap", "Car", "Driver", "Class", "Pos", "Last lap", "Laps"],
                               "Seconds ahead (+) or behind (-) of you on the road, every class.\n"
                               "Laps: +1 is a lap ahead of you (red, let them by), -1 a lap behind (blue).")
        self.pit_table = table("AFTER YOUR STOP: where you rejoin",
                               ["After", "Car", "Driver", "Gap after", "Gap now", "Stint", "Stop in"],
                                  "Gap after: seconds ahead (+) or behind (-) once you rejoin. Your class is on race "
                                  "position, the other classes on the road. P in pit lane, "
                                  "D expected to stop before you rejoin, d due soon.\nStop in: f from fuel level, "
                                  "* from the field or plan, h from past results.")
        holder = QtWidgets.QWidget()
        holder.setLayout(right)
        holder.setMaximumWidth(620)
        lay.addWidget(holder, 2)
        return w

    def _show_pit_opts(self, on):
        self._set("pit_opts", bool(on))
        self.pit_opts.setVisible(bool(on))

    def _fill_relative(self, me, cars, L, t_ref, team):
        ahead, behind = analysis.relative(me, cars, L, t_ref)
        # five rows either side, so that your own row never moves
        rows = [None] * (5 - len(ahead)) + ahead + [(me, 0.0, 0)] + behind + [None] * (5 - len(behind))
        t = self.rel_table
        t.setRowCount(len(rows))
        for i, r in enumerate(rows):
            vals, col, bg = [""] * 7, FG, None
            if r is not None:
                c, g, lap = r
                mine = c.id == me.id
                pos = 1 + sum(1 for x in cars if x.klass == c.klass and x.place < c.place)
                vals = ["-" if mine else f"{g:+.1f}", f"{c.label}" + ("  P" if c.in_lane else ""), c.code, c.klass,
                        f"P{pos}", fmt_time(c.last_lap if c.last_lap > 0 else None),
                        "" if mine or lap == 0 else f"{lap:+d}"]
                col = "#0b0e12" if mine else ("#ffffff" if c.id in team else self.colour(c.klass))
                bg = "#ffd60a" if mine else None
            for j, v in enumerate(vals):
                it = QtWidgets.QTableWidgetItem(v)
                shade = col
                if j == 6 and v:
                    shade = "#ff6b6b" if v.startswith("+") else "#4cc2ff"
                it.setForeground(QtGui.QColor(shade))
                if bg:
                    it.setBackground(QtGui.QColor(bg))
                if r is not None:
                    it.setToolTip(f"{r[0].driver}, {r[0].team}")
                t.setItem(i, j, it)

    def _set_pit_view(self, key):
        """Ring, live track map or both on the Pit wall tab."""
        key = key if key in ("ring", "map", "both") else "ring"
        self._set("pit_view", key)
        for b in self.view_btns.buttons():
            b.setChecked(b.property("view") == key)
        self.ring.setVisible(key in ("ring", "both"))
        self.live_map.setVisible(key in ("map", "both"))

    # ------------------------------------------------------------------ Excel live write (backup)
    def _build_excel_box(self):
        """Live write into an open planner workbook, kept as a backup while the merged planner proves itself."""
        box = QtWidgets.QGroupBox("Excel backup: live write into an open planner")
        lay = QtWidgets.QVBoxLayout(box)
        box.setToolTip("Writes each lap into the open workbook: Laptimes B (stint), E (lap time), G (fuel), H (VE), "
                       "P (IN/OUT note) and the driver into Stints C. Only empty rows are written.")
        row = QtWidgets.QHBoxLayout()
        self.book_combo = QtWidgets.QComboBox()
        self.book_combo.setMinimumWidth(240)
        self.book_combo.setPlaceholderText("Open the planner in Excel, then Refresh")
        row.addWidget(self.book_combo, 1)
        b = QtWidgets.QPushButton("Refresh")
        b.clicked.connect(self._books)
        row.addWidget(b)
        self.conn_btn = QtWidgets.QPushButton("Connect")
        self.conn_btn.clicked.connect(self._connect_book)
        row.addWidget(self.conn_btn)
        lay.addLayout(row)
        lay.addWidget(self._check("excel_live", "Write laps live while connected"))
        self.xl_status = QtWidgets.QLabel("Not connected")
        self.xl_status.setWordWrap(True)
        lay.addWidget(self.xl_status)
        self.events = []
        self.xl_log = QtWidgets.QListWidget()
        self.xl_log.setMaximumHeight(90)
        lay.addWidget(self.xl_log)
        return box

    def _name_teams(self, snap):
        """Custom teams by the name their owner gave them, from the results of the sessions before this one."""
        if self._teams is None or self._teams[0] != (snap.session.track, snap.session.session):
            teams = self._teams = ((snap.session.track, snap.session.session), {})
            folder = RX.folder_from_telemetry(self.s.get("lmu_dir"))

            def read():                              # in the background: these files can be large
                try:
                    teams[1].update(RX.custom_teams(folder))
                except Exception as e:
                    print("custom team names:", e)
            threading.Thread(target=read, daemon=True).start()
        for c in snap.cars:
            if c.custom:
                c.team = self._teams[1].get(c.driver, c.team)

    def _add_event(self, ev):
        self.hub.place_lap(ev)
        live = self.excel.connected and self.s["excel_live"]
        ev.status = "queued" if live else ("not written" if not self.excel.connected else "live write off")
        if live:
            self.excel.push(ev)
        self.events.append(ev)
        self.hub.on_lap_event(ev)

    def _refresh_events(self):
        n = len(self.events)
        written = sum(1 for e in self.events if e.row)
        head = f"Connected to {self.excel.name}" if self.excel.connected else "Not connected"
        self.xl_status.setText(f"{head}   |   {n} laps seen, {written} written"
                               + (f", {len(self.excel.queue)} queued" if self.excel.queue else "")
                               + (f"   |   {self.excel.error}" if self.excel.error else ""))
        self.hub.sync_excel_status()

    def _books(self):
        cur = self.book_combo.currentText() or self.s.get("excel_book", "")
        self.book_combo.clear()
        books = ExcelLink.open_workbooks()
        self.book_combo.addItems(books)
        if cur in books:
            self.book_combo.setCurrentText(cur)
        if not books:
            self.book_combo.setPlaceholderText("No planner open: open it in Excel, then Refresh")
            self.xl_log.addItem("No open workbook with Stints and Laptimes sheets found. Open the planner in Excel, then Refresh.")

    def _connect_book(self):
        if self.excel.connected:
            self.excel.disconnect()
            self.conn_btn.setText("Connect")
            self.xl_status.setText("Disconnected")
            return
        name = self.book_combo.currentText()
        if name and self.excel.connect(name):
            self.s["excel_book"] = name
            self.conn_btn.setText("Disconnect")
            self.xl_status.setText(f"Connected to {self.excel.name}")
        else:
            self.xl_log.addItem(self.excel.error or "Pick a workbook first")

    # ================================================================== data loop
    def colour(self, klass):
        if klass in CLASS_COLOURS:
            return CLASS_COLOURS[klass]
        if klass not in self.class_order:
            self.class_order.append(klass)
        return SPARE_COLOURS[self.class_order.index(klass) % len(SPARE_COLOURS)]

    def _team_ids(self, snap):
        t = (self.s["team"] or "").lower()
        if not t:
            return set()
        return {c.id for c in snap.cars if t in c.team.lower() or t in c.vehicle.lower()}

    def _choose_car(self, cid):
        self.car_choice = cid
        self._choice = None                          # its driver and vehicle are read at the next snapshot
        self._choice_lost = False
        self._moved = False

    def _chosen(self, snap):
        """The car picked by hand. LMU can hand out new ids between sessions or when a car joins again, so the
        driver decides first; the same id and vehicle under another name is a driver change."""
        here = next((c for c in snap.cars if c.id == self.car_choice), None)
        if self._choice is None:
            c = here
        else:
            driver, vehicle = self._choice
            same = [c for c in snap.cars if driver and c.driver == driver]
            c = (here if here in same else same[0] if len(same) == 1 else None)
            if c is None and here is not None and here.vehicle == vehicle:
                c = here
        if c is not None:
            if c.id != self.car_choice:
                self.car_choice = c.id
                self._moved = True
            self._choice = (c.driver, c.vehicle)
        return c

    def _resolve_car(self, snap):
        """Engineered car: manual pick, else the player car, else telemetry's player, else team match."""
        by_id = {c.id: c for c in snap.cars}
        if self.car_choice is not None:
            c = self._chosen(snap)
            self._choice_lost = c is None
            if c is not None:
                return c, "manual"
            if not any(x.is_player for x in snap.cars):
                return None, "the car you chose is not here"     # better no car than somebody else's data
        pl = next((c for c in snap.cars if c.is_player), None)
        if pl is not None:
            return pl, "player car"
        if snap.player_tel_id in by_id:
            return by_id[snap.player_tel_id], "telemetry player"
        team = [by_id[i] for i in self._team_ids(snap)]
        if team:
            # with two team cars, the one whose telemetry reaches this client is the useful one
            return min(team, key=lambda c: (snap.telem(c.id) is None, c.place)), "team match"
        return None, "none"

    def step(self):
        if self.watchdog is not None:
            self.watchdog.beat()
        snap = self.source.poll()
        self.tick += 1
        if not self._ws_decided:
            # start in Live when a session is running, else in Analysis; never switch by ourselves later
            if snap is not None or time.time() - self._t0 > 2.0:
                self._ws_decided = True
                self.ws.setCurrentWidget(self.live_ws if snap is not None else self.an_ws)
        if snap is None:
            self.status.setText(f"{self.source.name}: {self.source.status}")
            self.ses_badge.hide()
            if self.tel_rec is not None:
                self.tel_rec.update(None)
            if self.tick % 30 == 0:
                self._live_flag()
                self._telemetry_saved()
            return
        self._live_seen = time.time()
        self.snap = snap
        self._name_teams(snap)
        if snap.session.track != self.track:
            self._track_changed(snap)
        if snap.session.session != self._ses_id:
            self._ses_id = snap.session.session      # a new session: timing and race control start again
            self.board.reset()
            self.rc.reset()
            self.weather.reset()
            self.tracker.new_session()
            self.line.reset()
        if snap.session.before_green:            # driving from the garage to the grid is not a stop
            self.tracker.new_session()
            self.line.reset()
        self.tracker.update(snap)
        self.trackm.update(snap)
        if self.tick % 3 == 0:
            self.board.update(snap)
            self.rc.update(snap, self.board)
            self.weather.update(snap.session)
        n = sum(len(v) for v in self.tracker.losses.values())
        if n != self.n_losses:
            self.n_losses = n
            self._save_profile()
        me, how = self._resolve_car(snap)
        if me is not None and (self.me is None or self.me.id != me.id or self._moved):
            self._moved = False
            self.health.reset()
            self.line.reset()
        self.me, self.how = me, how
        own = None
        if me is not None:
            own = snap.telem(me.id) or sources.own_from_scoring(me, snap.session.et)
            self.hub.estimate_fuel(own)
            self.health.update(own.et, own.ch, me.speed > 8 and not me.in_lane)
            self.laps.update(snap.session.et, me, own)
            events = self.line.update(time.time(), me, own)
            for ev in events:
                self._add_event(ev)
            self.hub.on_snapshot(snap, me, own, self.laps, self.tracker, self._t_ref(me), self.line)
            self.rec.update(snap, me, own, events)
        else:
            self.rec.update(snap)
        if self.tel_rec is not None:
            self.tel_rec.update(snap, *self._record_target(snap, me, own))
        self.own = own
        if self.tick % 3 == 0:
            self._update_status(snap, me, own)
            self._update_cursor()
            self._update_live_values(me, own)
        if self.tick % 6 == 0:
            self._update_pit(snap, me)
        if self.tick % 15 == 0 and self.ws.currentWidget() is self.live_ws:
            cur = self.live_ws.currentWidget()
            team = self._team_ids(snap) | ({me.id} if me is not None else set())
            if cur is self.timing_tab:
                self.timing_tab.refresh(self.board, snap, me, team)
            elif cur is self.rc_tab:
                self.rc_tab.refresh(self.rc, snap, me, team)
            elif cur is self.weather_tab:
                self.weather_tab.refresh(self.weather, snap.session)
        if self.tick % 9 == 0:
            self._update_telemetry(me, own)
        if self.tick % 30 == 0:
            self._update_combo(snap)
            self._telemetry_saved()
            self.excel.flush()
            self._refresh_events()
            self._live_flag()
            cur = self.plan_ws.currentWidget() if self.ws.currentWidget() is self.plan_ws else None
            if cur is self.plan_tab:
                self.plan_tab.refresh()        # "now" row, suggestion and actuals follow the car
            elif cur is self.race_tab:
                self.race_tab.refresh()
            while self.excel.log:
                self.xl_log.addItem(self.excel.log.popleft())
                self.xl_log.scrollToBottom()
        if self.tick % 150 == 0 and len(self.trackm.corners) != getattr(self, "_corner_sig", -1):
            self._draw_corners()

    def _track_changed(self, snap):
        self.track = snap.session.track
        L = snap.session.track_len
        prof = self.profiles.get(self.track, {})
        self.tracker.reset()
        self.board.reset()
        self.rc.reset()
        self.weather.reset()
        self.laps.reset(L)
        if getattr(self, "plots", None):
            self._xr = (L, self._plot_sig)
            self._lock_axes(L)             # distance axis = this circuit's length (scoring mLapDist range)
        self.line.reset()
        self.health.reset()
        self.tracker.prior_loss = dict(prof.get("loss", {}))
        self.trackm.load(self.track, L)
        self._z_meta = None
        channels.reset_scales()                     # VE and SoC scales are found again for each session
        self.tracker.class_prior = {}
        if not self.headless:
            track, folder = self.track, RX.folder_from_telemetry(self.s.get("lmu_dir"))

            def read():                              # in the background: there can be a hundred of these files
                try:
                    found = RX.priors_for(track, L, folder)
                except Exception as e:                # the results folder is optional
                    print("results files:", e)
                    return
                if self.track == track:
                    self.tracker.class_prior = found
            threading.Thread(target=read, daemon=True).start()
        self.n_losses = 0
        self._ref_loaded_for = None
        self._draw_corners()

    def _save_profile(self):
        if not self.track or self.headless:
            return
        prof = self.profiles.setdefault(self.track, {})
        loss = prof.setdefault("loss", {})
        for k, v in self.tracker.losses.items():
            if v:
                loss[k] = round(float(np.median(v)), 2)
        prof["track_len"] = self.snap.session.track_len
        try:
            with open(self.profiles_path, "w") as f:
                json.dump(self.profiles, f, indent=2)
        except Exception:
            pass

    def _save_track(self):
        if self.trackm.name is None:
            return
        if not self.trackm.corners:
            self.trackm.detect_corners()
        path = self.trackm.save()
        self.track_lbl.setText(f"Saved {os.path.basename(path)}: edit the turn labels to match the circuit map" if path else "Nothing to save yet")

    def _car_key(self, me):
        return (self.track, me.vehicle.split("#")[0].strip() or me.vehicle, me.klass)

    def _save_ref(self):
        if self.me is None or not self.track:
            return
        t, model, k = self._car_key(self.me)
        path = self.laps.save_reference(self.refdir, t, model, k)
        self.ref_lbl.setText(f"Saved {os.path.basename(path)}" if path else "No clean lap to save yet")
        self.laps.load_reference(self.refdir, t, model, k)

    # -- telemetry recording: only drivers ticked Record, who stay ticked from one session to the next
    def _record_this(self, me):
        """Whether the Record tick stands for this car: its driver is ticked, or it is being recorded and has
        changed driver since."""
        return me is not None and not me.is_player and (
            me.driver in self.s.get("record_drivers", []) or self.tel_rec.is_recording(me))

    def _record_target(self, snap, me, own):
        """(car, telemetry) to record. A recording goes on while another car is looked at, unless that one is
        ticked too."""
        if me is not None and self._record_this(me):
            return me, own
        for c in snap.cars:
            if self.tel_rec.is_recording(c, snap.session):
                return c, snap.telem(c.id)
        return None, None

    def _record_ticked(self, on):
        me = self.me
        if me is None or self.tel_rec is None:
            return
        names = [n for n in self.s.get("record_drivers", []) if n != me.driver]
        self.s["record_drivers"] = names + [me.driver] if on else names
        if not on and self.tel_rec.is_recording(me):
            self.tel_rec.finish()

    def _sync_record(self, me):
        if self.tel_rec is None:
            return
        can = me is not None and not me.is_player and bool(me.driver)
        self.rec_tick.setEnabled(can)
        self.rec_tick.setChecked(can and self._record_this(me))
        self.rec_tick.setToolTip(
            f"Record {me.driver}'s telemetry to your LMU telemetry folder, now and whenever this car is picked.\n"
            "It carries on while you look at other cars." if can else
            "LMU records your own car itself." if me is not None and me.is_player else "Pick a car to record.")

    def _telemetry_saved(self):
        """What the telemetry recorder has to say, and its new files on the Sessions tab."""
        if self.tel_rec is None:
            return
        while not self.tel_rec.messages.empty():
            self.hub.message.emit(self.tel_rec.messages.get())
        new = False
        while not self.tel_rec.saved.empty():
            self.tel_rec.saved.get()
            new = True
        if new:
            self.an_ws.sessions.rescan()

    def _update_combo(self, snap):
        items = sorted(((c.klass, int(c.number) if c.number.isdigit() else 999, c.id,
                         f"{c.label} {c.team} ({c.klass}) {c.driver}") for c in snap.cars))
        if self._choice_lost and self._choice:          # keep the pick on show, so that it is clear it still stands
            items.append(("", 0, self.car_choice, f"{self._choice[0]} (not in this session)"))
        if self.car_combo.currentData() == self.car_choice and self.car_combo.count() - 1 == len(items) and all(
                self.car_combo.itemData(i + 1) == it[2] and self.car_combo.itemText(i + 1) == it[3]
                for i, it in enumerate(items)):
            return
        if self.car_combo.view().isVisible():           # not under the user's mouse
            return
        cur = self.car_choice
        self.car_combo.blockSignals(True)
        self.car_combo.clear()
        self.car_combo.addItem("Automatic", None)
        for *_, cid, lab in items:
            self.car_combo.addItem(lab, cid)
        self.car_combo.setCurrentIndex(max(0, self.car_combo.findData(cur)))
        self.car_combo.blockSignals(False)

    def _update_status(self, snap, me, own):
        s = snap.session
        self._show_session(s.kind)
        self._sync_record(me)
        txt = [self.source.name, s.track, PHASES.get(s.phase, str(s.phase))]
        left = s.time_remaining if s.time_remaining > 0 else max(0, s.end_et - s.et)
        if left > 0:
            txt.append(f"remaining {fmt_hms(left)}")
        txt.append(f"track {s.track_temp:.0f} C" + (f", rain {s.rain * 100:.0f}%" if s.rain > 0.02 else ""))
        if me is None:
            txt.append("no car selected: pick one, or set the team name")
        else:
            txt.append(f"{me.label} {me.driver} P{me.place} lap {me.laps + 1} ({self.how})")
            if own is not None and own.source == "telemetry":
                if own.fuel is not None:
                    txt.append(f"fuel {own.fuel:.1f} L" + (" est." if own.fuel_est else ""))
                if own.ve:
                    txt.append(f"VE {own.ve:.0f} %")
            if self.tel_rec is not None and self.tel_rec.recording:
                txt.append(f"REC {self.tel_rec.driver}")
            if me.n_penalties:
                txt.append(f"{me.n_penalties} PENALT{'Y' if me.n_penalties == 1 else 'IES'} TO SERVE")
            if own is not None and own.source != "telemetry":
                txt.append("no telemetry for this car: reduced view")
        self.status.setText("   |   ".join(txt))

    def _show_session(self, kind):
        self.ses_badge.show()
        if self.ses_badge.text() != kind.upper():
            self.ses_badge.setText(kind.upper())
            bg, fg = SESSION_COL[kind]
            self.ses_badge.setStyleSheet(f"background:{bg}; color:{fg}; font-size:15px; font-weight:bold; "
                                         "padding:6px 16px; border-radius:3px;")

    @staticmethod
    def _live_txt(key, v):
        if v is None or v != v:
            return "-"
        if key == "delta":
            return f"{v:+.2f}"
        return f"{v:.0f}" if key in ("gear", "rpm", "throttle", "brake", "speed") or abs(v) >= 100 else f"{v:.1f}"

    def _update_live_values(self, me, own):
        """The car's figures this instant: over each trace, and large at the top of the panel."""
        if me is None or own is None or self.ws.currentWidget() is not self.live_ws \
                or self.live_ws.currentIndex() != 0:
            return
        ch = dict(own.ch, delta=self.laps.delta)
        if own.source != "telemetry":
            ch.setdefault("speed", own.speed * 3.6)
        for p, head, chans in self._plot_vals:
            vals = "".join(
                f"&nbsp;&nbsp;&nbsp;<span style='color:{col}'>"
                + (f"{channels.CHANNELS[k][0]} " if len(chans) > 1 else "")
                + f"<b style='font-size:10pt'>{self._live_txt(k, ch.get(k))}</b></span>" for k, col in chans)
            p.titleLabel.item.setHtml(f"<span style='font-size:9pt'>{head}{vals}</span>")
        gear = ch.get("gear")
        items = [("SPEED", self._live_txt("speed", ch.get("speed")), FG),
                 ("GEAR", "-" if gear is None else {0: "N", -1: "R"}.get(int(gear), str(int(gear))), P_PURPLE),
                 ("RPM", self._live_txt("rpm", ch.get("rpm")), P_AMBER),
                 ("THROTTLE", self._live_txt("throttle", ch.get("throttle")), P_GREEN),
                 ("BRAKE", self._live_txt("brake", ch.get("brake")), P_RED)]
        small = [(n, self._live_txt(k, ch.get(k)) + u, FG) for n, k, u in
                 (("STEERING", "steer", " %"), ("LATERAL", "lat_g", " g"), ("LONG.", "long_g", " g"),
                  ("VERTICAL", "vert_g", " g"), ("BRAKE BIAS", "bias", " %")) if ch.get(k) is not None]

        def cells(of, size):
            return "<tr>" + "".join(
                f"<td width='20%'><span style='color:{DIM}; font-size:10px;'>{n}</span><br><span style='"
                f"font-family:Consolas,monospace; font-size:{size}px; font-weight:bold; color:{c};'>{v}</span></td>"
                for n, v, c in of) + "</tr>"
        self.live_lbl.setText("<table width='100%' cellspacing='0' cellpadding='0'>" + cells(items, 22)
                              + (cells(small, 15) if small else "") + "</table>")

    def _update_cursor(self):
        for c in getattr(self, "cursors", []):
            c.setPos(self.laps.dist)

    # ------------------------------------------------------------------ telemetry tab
    def _update_telemetry(self, me, own):
        if me is None or own is None:
            self.num.setText("No car selected.")
            return
        if self.track and getattr(self, "_ref_loaded_for", None) != me.id:
            self._ref_loaded_for = me.id
            self.laps.load_reference(self.refdir, *self._car_key(me))
        self._rebuild_plots()
        self._sync_channels()
        lr = self.laps
        if getattr(self, "_xr", None) != (lr.L, self._plot_sig):
            self._xr = (lr.L, self._plot_sig)      # whole lap in view, whatever the track length
            self._lock_axes(lr.L)
        if lr.cd:
            self.curves["delta"].setData(lr.cd, lr.cdl)
            # robust range: ignore the odd spike as the lap starts, keep zero in view
            a = np.array(lr.cdl, float)
            a = a[np.isfinite(a)]
            if len(a) > 10:
                lo, hi = np.percentile(a, [2, 98])
                span = max(hi - lo, 0.2)
                self.delta_plot.setYRange(min(lo, 0) - 0.15 * span, max(hi, 0) + 0.15 * span, padding=0)
            for k, crv in self.curves.items():
                if k != "delta" and k in lr.cch:
                    crv.setData(lr.cd, lr.cch[k], connect="finite")
        ref = lr.reference()
        for k, crv in self.ref_curves.items():
            if ref is not None and k in ref:
                crv.setData(ref["d"], ref[k])
            else:
                crv.setData([], [])
        mode = {analysis.REF_DRIVER: "driver's best", analysis.REF_CAR: "car's best", analysis.REF_SAVED: "saved"}[lr.ref_mode]
        self.ref_lbl.setText(f"Reference ({mode}): " + (f"{fmt_time(ref['time'])} by {ref.get('driver', '?')}"
                                                        + (f", saved {ref.get('saved')}" if ref.get("saved") else "")
                                                        if ref is not None else "none yet (needs a clean lap)"))
        self._numbers(me, own)
        self._lap_rows()

    def _numbers(self, me, own):
        """The car panel beside the traces: driver, fuel and energy, aids, tyres and engine as cards."""
        lr, o = self.laps, own
        ch = o.ch
        alive = self.health.alive
        out = []
        num = "font-family:Consolas,monospace;"

        def section(title, extra=""):
            out.append(f"<tr><td colspan='5' style='padding-top:10px; color:{P_ACC}; font-size:12px; "
                       f"font-weight:bold;'>{title}<span style='color:{DIM}; font-weight:normal;'>{extra}</span>"
                       f"</td></tr><tr><td colspan='5' bgcolor='{P_LINE}' style='font-size:1px;'>&nbsp;</td></tr>")

        def cap(t):
            return f"<span style='color:{DIM}; font-size:11px;'>{t}</span>"

        def val(t, col=FG, size=16, bold=True):
            return (f"<span style='{num} color:{col}; font-size:{size}px; "
                    f"{'font-weight:bold;' if bold else ''}'>{t}</span>")

        def strip(items):
            """Caption over value, side by side across the panel."""
            cells = "".join(f"<td style='padding:3px 16px 3px 0;'>{cap(c)}<br>{v}</td>" for c, v in items)
            out.append(f"<tr><td colspan='5'><table cellspacing='0' cellpadding='0'><tr>{cells}</tr></table></td></tr>")

        def bar(frac, col):
            p = int(round(max(0.0, min(1.0, frac)) * 100)) if frac is not None else 0
            cells = ((f"<td width='{p}%' bgcolor='{col}' style='font-size:5px;'>&nbsp;</td>" if p > 0 else "")
                     + (f"<td width='{100 - p}%' bgcolor='{P_TRACK}' style='font-size:5px;'>&nbsp;</td>"
                        if p < 100 else ""))
            return f"<table width='100%' cellspacing='0' cellpadding='0'><tr>{cells}</tr></table>"

        def gauge(name, big, unit, frac, col, rate, rate_unit, laps, prev):
            out.append(f"<tr><td colspan='5' style='padding-top:4px;'>{cap(name)}&nbsp;&nbsp;{val(big, size=20)}"
                       f"{val(unit, DIM, 13, False)}</td></tr>")
            out.append(f"<tr><td colspan='5'>{bar(frac, col)}</td></tr>")
            out.append(f"<tr><td colspan='5'>{val(rate, FG, 14, False)}{val(' ' + rate_unit, DIM, 12, False)}"
                       f"&nbsp;&nbsp;&nbsp;{val(laps, FG, 14, True)}{val(' laps left', DIM, 12, False)}"
                       + (cap("&nbsp;&nbsp;(previous stint)") if prev else "") + "</td></tr>")

        best = lr.best_for(me.driver)
        dl = lr.delta
        dcol = P_GREEN if (dl is not None and dl < 0) else (P_RED if dl is not None else DIM)
        out.append(f"<tr><td colspan='5'><span style='color:{P_ACC}; font-size:22px; font-weight:bold;'>{me.code}"
                   f"</span>&nbsp;&nbsp;<span style='font-size:16px;'>{me.driver[:26]}</span></td></tr>")
        if best:
            best_txt = val(fmt_time(best["time"]), P_PURPLE)
        else:
            cb = lr.best_for(None)
            best_txt = (val(fmt_time(cb["time"]), P_PURPLE) + cap(f" car, {sources.driver_code(cb['driver'])}")
                        if cb else val("-", DIM))
        strip([("LAP", val(me.laps + 1)),
               ("STINT", val(lr.laps[-1]["stint"] if lr.laps else max(0, me.n_stops - self.hub.plan.pen_ticks()) + 1)),
               ("LAST", val(fmt_time(me.last_lap if me.last_lap > 0 else None))),
               ("BEST", best_txt),
               ("DELTA", val(fnum(dl, "{:+.2f}"), dcol))])
        if o.source != "telemetry":
            section("REDUCED VIEW", "  no telemetry for this car")
            ff = me.fuel_frac
            gauge("FUEL", fnum(ff * 100 if ff is not None else None, "{:.0f}"), " %", ff, P_ACC,
                  "-", "", "-", False)
            self.num.setText(f"<table width='100%' cellspacing='0' cellpadding='1'>{''.join(out)}</table>")
            return
        (fpl, fcur), (vpl, vcur) = lr.per_lap("fuel_used"), lr.per_lap("ve_used")
        section("FUEL AND ENERGY")
        f_frac = (o.fuel / o.fuel_cap) if (o.fuel is not None and o.fuel_cap) else None
        if o.fuel is not None:
            gauge("FUEL (EST.)" if o.fuel_est else "FUEL", fnum(o.fuel, "{:.1f}"), f" / {fnum(o.fuel_cap, '{:.0f}')} L", f_frac,
              P_AMBER if (f_frac is not None and f_frac < 0.15) else P_ACC,
              fnum(fpl, "{:.2f}"), "L/lap", fnum(o.fuel / fpl if (fpl and o.fuel) else None, "{:.1f}"), not fcur)
        if o.ve is not None and alive("ve"):
            v_frac = o.ve / 100.0
            gauge("VIRTUAL ENERGY", fnum(o.ve, "{:.1f}"), " %", v_frac,
                  P_AMBER if v_frac < 0.15 else P_GREEN,
                  fnum(vpl, "{:.2f}"), "%/lap", fnum(o.ve / vpl if vpl else None, "{:.1f}"), not vcur)
        if self._sent("soc") and o.soc is not None:
            out.append(f"<tr><td colspan='5' style='padding-top:4px;'>{cap('BATTERY')}&nbsp;&nbsp;"
                       f"{val(fnum(o.soc, '{:.1f}'), size=18)}{val(' %', DIM, 11, False)}</td></tr>")
            out.append(f"<tr><td colspan='5'>{bar(o.soc / 100.0, P_PURPLE)}</td></tr>")
        section("DRIVER AIDS")
        lamp = lambda k, col: val("ON", col) if ch.get(k) else val("off", DIM, 15, False)
        if "tc" in ch:
            strip([("TC", val(f"{ch.get('tc', 0):.0f}")), ("SLIP", val(f"{ch.get('tc_slip', 0):.0f}")),
                   ("CUT", val(f"{ch.get('tc_cut', 0):.0f}")), ("ABS", val(f"{ch.get('abs', 0):.0f}")),
                   ("MAP", val(f"{ch.get('motor_map', 0):.0f}"))])
            strip([("BRAKE BIAS", val(fnum(ch.get("bias"), "{:.1f}")) + val(" % front", DIM, 11, False)),
                   ("MIGRATION", val(f"{ch.get('migration', 0):.0f}")),
                   ("TC NOW", lamp("tc_active", P_AMBER)), ("ABS NOW", lamp("abs_active", P_RED))])
            more = [(cap_, val(fnum(ch.get(k), "{:.0f}"))) for cap_, k in
                    (("ARB FRONT", "arb_f"), ("ARB REAR", "arb_r"), ("REGEN", "regen"),
                     ("TRACK LIMIT STEPS", "track_limits")) if ch.get(k)]
            if more:
                strip(more)
        else:
            # another driver's car: what the game sends of it. ABS shows once it has been seen working.
            strip([("TC NOW", lamp("tc_active", P_AMBER))]
                  + ([("ABS NOW", lamp("abs_active", P_RED))] if self.health.hi.get("abs_active") else [])
                  + ([("BRAKE BIAS", val(fnum(ch.get("bias"), "{:.1f}")) + val(" % front", DIM, 11, False))]
                     if ch.get("bias") is not None else [])
                  + ([("TRACK LIMIT STEPS", val(f"{ch['track_limits']:.0f}"))]
                     if ch.get("track_limits") is not None else []))
        if o.tyre_t or o.tyre_p:
            section("TYRES", f"   {o.compound_f} / {o.compound_r}")
            hdr = "".join(f"<td align='right' style='color:{DIM}; font-size:11px; font-weight:bold;'>{w}</td>"
                          for w in ("FL", "FR", "RL", "RR"))
            out.append(f"<tr><td></td>{hdr}</tr>")

            def tyre_row(name, vals, fmt, colour=lambda v: FG):
                cells = "".join(f"<td align='right' style='padding-left:6px;'>{val(fmt.format(v), colour(v), 15)}</td>"
                                for v in vals)
                out.append(f"<tr><td>{cap(name)}</td>{cells}</tr>")
            if o.tyre_t:
                tyre_row("Temp &deg;C", [t[1] for t in o.tyre_t], "{:.1f}",
                         lambda v: P_BLUE if v < 65 else (P_RED if v > 105 else P_GREEN))
            if o.tyre_p:
                tyre_row("Press kPa", o.tyre_p, "{:.1f}")
            if o.tyre_wear:
                tyre_row("Life %", [w * 100 for w in o.tyre_wear], "{:.1f}",
                         lambda v: P_RED if v < 40 else (P_AMBER if v < 70 else FG))
            if o.brake_t:
                tyre_row("Brake &deg;C", o.brake_t, "{:.0f}",
                         lambda v: P_BLUE if v < 200 else (P_RED if v > 900 else FG))
        if self._sent("water") or self._sent("oil"):
            section("ENGINE")
            strip([("WATER", val(fnum(ch.get("water"))) + val(" &deg;C", DIM, 11, False)),
                   ("OIL", val(fnum(ch.get("oil"))) + val(" &deg;C", DIM, 11, False))])
        self.num.setText(f"<table width='100%' cellspacing='0' cellpadding='1'>{''.join(out)}</table>")

    def _lap_rows(self):
        lr = self.laps
        rows = lr.laps[-16:][::-1]
        key = (len(lr.laps), id(lr.reference()))
        if getattr(self, "_lap_key", None) == key:
            return
        self._lap_key = key
        self.lap_table.setRowCount(len(rows))
        ref = lr.reference()
        for i, r in enumerate(rows):
            vals = [str(r["n"]), fmt_time(r["time"]), sources.driver_code(r["driver"]),
                    fnum(r["fuel_used"], "{:.2f}"), fnum(r["ve_used"], "{:.1f}"), "yes" if r["valid"] else "pit/inc"]
            for j, v in enumerate(vals):
                it = QtWidgets.QTableWidgetItem(v)
                if ref is not None and r is ref:
                    it.setForeground(QtGui.QColor("#c77dff"))
                self.lap_table.setItem(i, j, it)

    # ------------------------------------------------------------------ pit window
    def _pit_loss(self, klass):
        obs, n = self.tracker.observed_loss(klass)
        self.obs_lbl.setText((f"{obs:.1f} s from {n} stops" if n else f"{obs:.1f} s saved from an earlier session") if obs else "none yet")
        if self.s["mode"] == "observed" and obs:
            return obs
        return self.s["lane_loss"] + self.s["service"]

    def _t_ref(self, me):
        t = self.s["t_ref"] or self.laps.ref_lap_time()
        if not t:
            hist = self.tracker.hist.get(me.id)
            t = (hist.ref_lap() if hist else None) or (me.est_lap if me.est_lap > 20 else None) or 100.0
        return t

    def _update_pit(self, snap, me):
        tm = self.trackm
        self.track_lbl.setText(f"Outline {tm.coverage() * 100:.0f}%, {len(tm.corners)} corners"
                               + (" (from track file)" if tm.corners_from_file else " (auto)")
                               + (f", pit entry {tm.pit_entry():.0f} m" if tm.pit_entry() is not None else ""))
        n_seen = float(tm.n.sum())
        if getattr(self, "_outline", None) is None or self._outline[0] != (tm.name, n_seen, tm.z_sign_found()):
            self._outline = ((tm.name, n_seen, tm.z_sign_found()), tm.outline())
        ox, oz, _ok = self._outline[1]
        cars = [c for c in snap.cars if (me is not None and c.id == me.id) or not analysis.retired(c)]
        flags = LT.sector_flags(snap, tm.corners)
        mapkw = dict(L=snap.session.track_len, outline_x=ox, outline_z=oz, coverage=tm.coverage(), cars=cars, flags=flags,
                     colour=self.colour, team_ids=self._team_ids(snap), all_classes=self.s["ring_all"],
                     sectors=tm.sectors(), corners=tm.corners, pit_entry=tm.pit_entry(), pit_exit=tm.pit_exit(),
                     z_sign=tm.z_sign)
        zs = tm.z_sign_found()
        if zs is not None and zs != getattr(self, "_z_meta", None):
            self._z_meta = zs
            self.rec.set_meta("z_sign", zs)
        if me is None:
            self.headline.setText("No car selected. Pick one at the top, or type your team name.")
            self.ring.set_state()
            if self.live_map.isVisible():
                self.live_map.set_state(**mapkw, me=None)
            return
        L = snap.session.track_len
        t_ref = self._t_ref(me)
        P = self._pit_loss(me.klass)
        in_stop = me.in_lane
        if in_stop:
            # the stop is under way: only the part of the loss still to come counts, so the
            # rejoin point closes in on the car through the lane and the box
            spent = self.tracker.pit_loss_so_far(me, snap.session.et, L, t_ref)
            P_left = max(0.0, P - spent)
        else:
            spent, P_left = 0.0, P
        rj = analysis.predict_rejoin(me, cars, L, t_ref, P_left, self.tracker, self.s["assume_due"],
                                     snap.session.et, self.s["window"], p_full=P)
        pe = tm.pit_entry()
        if pe is None and me.pit_lap_dist > 0:
            pe = None
        last_call = (pe - self.s["last_call_s"] / t_ref * L) % L if pe is not None else None
        bp = self.hub.box_plan(me)              # (box lap, laps to go) from the stint plan
        if bp is not None and bp[1] > 0:
            last_call = None                    # Last Call only on the planned in lap
        team = self._team_ids(snap) | {me.id}
        self.ring.set_state(L=L, me=me, rj=rj, t_ref=t_ref, cars=cars, flags=flags, colour=self.colour, team_ids=team,
                            all_classes=self.s["ring_all"], window=self.s["window"], marker_s=self.s["marker_s"],
                            sectors=tm.sectors(), corners=tm.corners, pit_entry=pe, pit_exit=tm.pit_exit(),
                            last_call=None if in_stop else last_call, in_stop=in_stop)
        if self.live_map.isVisible():
            mapkw["team_ids"] = team
            if self.ring.isVisible():
                mapkw["flag_boxes"] = False       # already on the ring beside it
            self.live_map.set_state(**mapkw, me=me, rj=rj, t_ref=t_ref, window=self.s["window"],
                                    last_call=None if in_stop else last_call)
        d = rj.lost
        if in_stop:
            self.headline.setText(
                f"<b>{me.label} {me.driver}</b>: <span style='color:#f5a524'><b>IN PIT</b></span>, "
                f"rejoins <b>P{rj.place_class_after}</b> in class, P{rj.place_overall_after} overall. "
                f"{P_left:.1f} s of the {P:.1f} s stop still to come ({spent:.1f} s lost so far)")
        else:
            to_call = ((last_call - me.lap_dist) % L) / L * t_ref if last_call is not None else None
            if bp is None:
                lead = "box this lap and rejoin"
            elif bp[1] <= 0:
                lead = f"<span style='color:#f5a524'><b>BOX THIS LAP</b></span> (plan lap {bp[0]}), rejoin"
            else:
                lead = f"plan: box lap {bp[0]}, in {bp[1]} lap{'s' if bp[1] != 1 else ''}. Boxing now would rejoin"
            self.headline.setText(
                f"<b>{me.label} {me.driver}</b>: {lead} <b>P{rj.place_class_after}</b> in class "
                f"({'no change' if d == 0 else f'{d:+d}'}), P{rj.place_overall_after} overall. "
                f"Stop loss {P:.1f} s, ref lap {fmt_time(t_ref)}"
                + (f", last call in {to_call:.0f} s" if to_call is not None else ""))
        if in_stop and me.in_garage:
            self.headline.setText(f"<b>{me.label} {me.driver}</b>: in the garage")
        self._fill_relative(me, cars, L, t_ref, team)
        # your class by race position; the other classes, whole laps away in the race, by where they are on the road
        road = [(c, analysis.road_gap(c, rj.ghost_dist, L, t_ref), analysis.road_gap(c, me.lap_dist, L, t_ref),
                 "P" if c.in_lane else "") for c in cars if c.klass != me.klass]
        near = sorted((r for r in road if self.s["other_classes"] and abs(r[1]) <= 20.0), key=lambda r: abs(r[1]))[:8]
        rows = sorted([r for r in rj.all_rows if r[0].klass == me.klass] + near, key=lambda r: -r[1])
        # everything inside the window, and always the nearest four either side
        ahead = [r for r in rows if r[1] > 0]
        behind = [r for r in rows if r[1] <= 0]
        lim = self.s["window"] * 2.5
        mine = [[r for r in s if r[0].klass == me.klass] for s in (ahead, behind)]
        keep = {r[0].id for r in near} | {r[0].id for r in mine[0][-4:] + mine[1][:4]}
        rows = [r for r in ahead + behind if abs(r[1]) <= lim or r[0].id in keep]
        you = (None, 0.0, 0.0, "")
        out, placed = [], False
        for r in rows:
            if not placed and r[1] <= 0:
                out.append(you)
                placed = True
            out.append(r)
        if not placed:
            out.append(you)
        order = sorted([(r[1], r[0].id) for r in rj.all_rows if r[0].klass == me.klass] + [(0.0, me.id)], reverse=True)
        pos_after = {cid: i + 1 for i, (_, cid) in enumerate(order)}
        self.pit_table.setRowCount(len(out))
        for i, r in enumerate(out):
            c = r[0]
            if c is None:
                vals = [f"P{rj.place_class_after}", f"{me.label} YOU", me.code, "rejoin", f"{r[2]:+.1f}", "-", "-"]
                col = GHOST
            else:
                pos = pos_after.get(c.id)
                stn = self.tracker.stint_laps(c)
                wdw = self.tracker.window(c, L)
                if wdw is None:
                    stop = "?"
                else:
                    stop = f"{wdw[1]:+.1f} laps" + (" f" if wdw[2] == "fuel" else (" *" if wdw[2] in ("default", "field", "field first") else (" h" if wdw[2] == "history" else "")))
                vals = [f"P{pos}" if pos else {"Hypercar": "HY"}.get(c.klass, c.klass.replace("LM", "", 1) if c.klass == "LMGT3" else c.klass), f"{c.label}" + (f"  {r[3]}" if r[3] else ""), c.code,
                        f"{r[1]:+.1f}", f"{r[2]:+.1f}", "-" if stn is None else str(stn), stop]
                col = self.colour(c.klass)
                if c.id in team:
                    col = "#ffffff"
            for j, v in enumerate(vals):
                it = QtWidgets.QTableWidgetItem(v)
                it.setForeground(QtGui.QColor(col))
                if c is not None:
                    it.setToolTip(f"{c.driver}, {c.team}")
                self.pit_table.setItem(i, j, it)

    # ------------------------------------------------------------------ workspaces and the library
    def _live_flag(self):
        live = self.snap is not None and time.time() - self._live_seen < 5.0
        away = self.ws.currentWidget() is not self.live_ws
        self.live_opts.setVisible(not away)
        if live and away:
            self.live_flag.setText(f"LIVE SESSION: {self.snap.session.track}")
            self.live_flag.show()
        else:
            self.live_flag.hide()

    def _set_lmu_dir(self, d):
        self.s["lmu_dir"] = d
        self.lib.lmu_dir = d

    # ------------------------------------------------------------------ stint data for Race setup
    def _build_stint_box(self):
        """Stint data: a session at the plan's layout, in its class and car, whose runs fill the start
        lap, fuel, VE and tyre trend (the 104% lap time stays as the fallback)."""
        box = QtWidgets.QGroupBox("Stint data")
        box.setToolTip("Runs from a session at this track layout, in this class and car, fill the start average "
                       "lap, fuel and VE use and the tyre trend. They take priority over the 104% lap time and "
                       "practice laps; values you type are kept. Clear goes back to the 104% lap time.\n"
                       "The car is matched through LMU's results files; sessions whose car cannot be told are "
                       "listed with '(car not known)'.")
        lay = QtWidgets.QVBoxLayout(box)
        row = QtWidgets.QHBoxLayout()
        self.sd_combo = QtWidgets.QComboBox()
        self.sd_combo.setMinimumWidth(200)
        self.sd_combo.view().setMinimumWidth(480)       # the list shows whole session names
        row.addWidget(self.sd_combo, 1)
        b = QtWidgets.QPushButton("Use")
        b.setToolTip("Use this session's runs (those with three or more clean laps) as stint data")
        b.clicked.connect(self._use_stint)
        row.addWidget(b)
        b = QtWidgets.QPushButton("Clear")
        b.setToolTip("Stop using stint data at this layout and class: back to the 104% lap time")
        b.clicked.connect(self._clear_stint)
        row.addWidget(b)
        lay.addLayout(row)
        self.sd_status = QtWidgets.QLabel("")
        self.sd_status.setWordWrap(True)
        self.sd_status.setStyleSheet("color:#8b95a1;")
        lay.addWidget(self.sd_status)
        self._sd_key = None
        return box

    def _sd_match(self, e):
        """How a session fits the plan: None (other layout, class or car), "car" (same car) or "unknown"."""
        plan, m = self.hub.plan, e.main
        if not (plan.track or plan.layout):
            return None
        lay = RD.layout_for(m.get("layout") or "") or RD.layout_for(m["track"])
        if not RD.same_layout(plan.track, plan.layout, m["track"], lay):
            return None
        if plan.klass and RD.class_name(m.get("klass", "")) != RD.class_name(plan.klass):
            return None
        if not plan.car or m.get("car") == plan.car:
            return "car"
        model = RD.entry_models(RX.folder_from_telemetry(self.s.get("lmu_dir"))).get(m.get("car", ""), "")
        car = RD.sheet_car(model, m.get("klass", ""))
        if not car:
            return "unknown"
        return "car" if car == plan.car else None

    def _sd_fill(self):
        if not hasattr(self, "an_ws"):
            return
        plan = self.hub.plan
        refs = {e.id: tuple(self.lib.tags.get(e.id, {}).get("ref_runs", [])) for e in self.lib.entries}
        key = (plan.path, plan.track, plan.layout, plan.klass, plan.car, len(self.lib.entries), str(sorted(refs.items())))
        if key == self._sd_key:
            return
        moved = self._sd_key is not None and self._sd_key[:5] != key[:5]
        self._sd_key = key
        keep = self.sd_combo.currentData()
        self.sd_combo.clear()
        rows = []
        for e in self.lib.entries:
            fit = self._sd_match(e) if any(x["time"] for x in e.main["laps"]) else None
            if fit:
                rows.append((fit != "car", e.main["start"], e, fit))
        rows.sort(key=lambda r: (r[0], [-ord(c) for c in r[1]]))
        for _u, _t, e, fit in rows:
            m = e.main
            laps = sum(1 for x in m["laps"] if x["time"])
            text = (f"{m['start'][:10]}  {m.get('type_name', m['type'])}  {m.get('car', '')}  "
                    f"{len(m['runs'])} runs, {laps} laps" + ("  (car not known)" if fit == "unknown" else "")
                    + ("  [in use]" if refs.get(e.id) else ""))
            self.sd_combo.addItem(text, e.id)
        if not rows:
            self.sd_combo.addItem("No sessions at this layout in this class and car" if (plan.track or plan.layout)
                                  else "Pick a track layout first", None)
        i = self.sd_combo.findData(keep)
        self.sd_combo.setCurrentIndex(max(i, 0))
        if moved:
            self._send_reference(True, auto=True)      # another layout, class or car: its own stint data
        self.sd_status.setText(self._sd_text())

    def _sd_text(self):
        plan = self.hub.plan
        line = self._send_reference(False, note=False) if (plan.track or plan.layout) else ""
        lap = RD.lap_104(plan.layout or RD.layout_for(plan.track), plan.klass)
        return (line + "\n" if line else "") + (f"Fallback: 104% lap time {P.fmt_lap(lap)}." if lap else
                                                "No 104% lap time for this layout and class.")

    def _use_stint(self):
        eid = self.sd_combo.currentData()
        e = self.lib.entry(eid) if eid else None
        if e is None:
            return
        st = self.an_ws.st
        eff = st.effect(e.main.get("klass"))
        stats = [SA.run_stats(e.main, r["run"], eff, False, st.s["an_slow_pct"]) for r in e.main["runs"]]
        use = [r["run"] for r in stats if r["clean"] >= 3] or [r["run"] for r in stats if r["clean"]]
        for run in use:
            self.lib.set_reference(e.id, run, True)
        st.tags_changed.emit()

    def _clear_stint(self):
        for e, run in self.lib.reference_runs():
            if self._sd_match(e) is not None:
                self.lib.set_reference(e.id, run, False)
        self.an_ws.st.tags_changed.emit()

    def _drop_reference(self, keys=("fuel_per_lap", "ve_per_lap", "start_lap_s"), deg=True):
        """Stint data no longer covers these: back to the fallback (the 104% lap time, practice laps)."""
        plan, changed = self.hub.plan, False
        for k in keys:
            if plan.sources.get(k) == P.SRC_REFERENCE:
                plan.reset_source(k)
                plan.settings[k] = 0.0
                changed = True
        if deg:
            d, src = plan.settings.get("deg") or {}, plan.settings.get("deg_src") or {}
            for comp in [c for c, s_ in src.items() if s_ == P.SRC_REFERENCE]:
                d.pop(comp, None)
                src.pop(comp, None)
                changed = True
        if changed:
            self.hub._offer_lap()
            self.hub.edited()
        return changed

    def _reference_runs(self, track):
        st = self.an_ws.st
        out = []
        plan = self.hub.plan
        for e, run in self.lib.reference_runs(None if (plan.track or plan.layout) else track):
            if (plan.track or plan.layout) and self._sd_match(e) is None:
                continue
            rs = SA.run_stats(e.main, run, st.effect(e.main.get("klass")), False, st.s["an_slow_pct"])
            if rs["laps"]:
                out.append((e.main, rs))
        return out

    def _send_reference(self, push, auto=False, note=True):
        """Race reference runs at the plan's track into Race setup. Returns a line saying what was (or would be) sent."""
        plan = self.hub.plan
        cur = self.an_ws.st.current
        track = plan.track or (cur.main["track"] if cur else "")
        if not track:
            return "Tag runs as race reference in Sessions; they fill Race setup for a plan at that track."
        runs = self._reference_runs(track)
        if not runs:
            if push and (plan.track or plan.layout):
                self._drop_reference()
            return f"No stint data at {track} for this class and car: pick a session in Race setup, or tick Ref on runs in Sessions."
        figs = SA.reference_figures(runs)
        if auto and not plan.track:
            push = False
        if push:
            changed = False
            for key in ("fuel_per_lap", "ve_per_lap", "start_lap_s"):
                v = figs[key]
                if v:
                    changed |= plan.offer(key, round(v, 3), P.SRC_REFERENCE)
                else:
                    changed |= self._drop_reference((key,), deg=False)
            for comp, d in figs["deg"].items():
                changed |= plan.offer_deg(comp, d, P.SRC_REFERENCE)
            if changed:
                self.hub.edited()
        parts = [f"{figs['source']} at {track}:"]
        if figs["fuel_per_lap"]:
            parts.append(f"fuel {figs['fuel_per_lap']:.2f} L/lap")
        if figs["ve_per_lap"]:
            parts.append(f"VE {figs['ve_per_lap']:.2f} %/lap")
        if figs["start_lap_s"]:
            parts.append(f"start lap {P.fmt_lap(figs['start_lap_s'])}")
        for comp, d in figs["deg"].items():
            parts.append(f"{comp} trend {d:+.3f} s/lap")
        verb = "sent to the race plan" if push else ("go to the race plan" if plan.track else
                                                     "go to the race plan once it has a track")
        if not note:
            return "In use: " + " ".join(parts) + ". Values you typed are kept."
        return " ".join(parts) + f" ({verb}; values you typed are kept)."

    def _session_setups(self):
        """Setups LMU recorded at the plan's track, offered read-only in Plan > Car setup."""
        track = self.hub.plan.track
        key = (norm_track(track), len(self.lib.entries))
        if key == self._setups_key:
            return
        self._setups_key = key
        out = {}
        if track:
            from pitwall.plan import planner_xlsx as X
            layout = X.setup_layout(self.hub.template)
            for e in self.lib.entries:
                if e.lmu and e.lmu.get("setup") and norm_track(e.main["track"]) == norm_track(track):
                    m = e.main
                    lab = f"Session: {m.get('start', '')[:16].replace('T', ' ')} {m['type']} {m.get('car', '')[:24]}"
                    out[lab] = lmu_files.setup_to_sheet(m["setup"], layout, m["laps"])
                    if len(out) >= 30:
                        break
        self.hub.session_setups = out
        self.setup_tab.refresh()

    def _copy_setup(self, entry):
        from pitwall.plan import planner_xlsx as X
        m = entry.main
        cells = lmu_files.setup_to_sheet(m["setup"], X.setup_layout(self.hub.template), m["laps"])
        name = f"{m.get('start', '')[:10]} {m['type']} {m.get('car', '')[:20]}".strip()
        self.hub.setups[name] = cells
        self.hub.save_setups()
        self.hub.edited()
        warn = "" if norm_track(self.hub.plan.track) == norm_track(m["track"]) else \
            f" Note: the open race plan is at {self.hub.plan.track or 'no track yet'}, not {m['track']}."
        return f"Copied as '{name}' into Plan > Car setup.{warn}"

    def closeEvent(self, e):
        try:
            self.hub._autosave()
            self.rec.close()
            if self.tel_rec is not None:
                if self.watchdog is not None:
                    self.watchdog.stop()             # waiting for the file to be saved is not a freeze
                self.tel_rec.close()
            self.lib.close()
            if not self.headless:
                if self.trackm.name and self.trackm.coverage() > 0.6:
                    self.trackm.save()
                with open(SETTINGS, "w") as f:
                    json.dump(self.s, f, indent=2)
        except Exception:
            pass
        if hasattr(self.source, "close"):
            self.source.close()
        super().closeEvent(e)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--mock", action="store_true", help="use the simulated race instead of the game")
    ap.add_argument("--engineer", action="store_true", help="simulation: no car is the player's")
    ap.add_argument("--dead", action="store_true", help="simulation: remote telemetry channels zeroed")
    ap.add_argument("--timescale", type=float, default=4.0, help="simulation speed multiple")
    ap.add_argument("--no-log", action="store_true", help="do not record sessions")
    ap.add_argument("--sessions", help="folder holding sessions/ (library and recordings); default: userdata/")
    ap.add_argument("--shots", help="headless: run the simulation, save screenshots into this folder and exit")
    ap.add_argument("--shot-seconds", type=float, default=450.0, help="headless: simulated seconds before the shots")
    args = ap.parse_args()
    if args.shots:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        os.environ.setdefault("QT_QPA_FONTDIR", os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts"))
    if sys.platform == "win32":                 # the taskbar shows this app's icon, not Python's
        try:
            import ctypes
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("VirtualPitWall")
        except Exception:
            pass
    app = QtWidgets.QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setWindowIcon(QtGui.QIcon(ICON))
    mock = args.mock or args.shots
    src = sources.MockSource(timescale=args.timescale, engineer=args.engineer, dead_remote=args.dead) if mock         else sources.LmuSource()
    moved = [] if args.shots else paths.migrate_old_layout()
    if not args.shots:
        os.makedirs(HERE, exist_ok=True)
    settings = {} if args.shots else load_json(SETTINGS)
    if mock and args.engineer:
        settings["team"] = sources.MockSource.TEAM
    # headless screenshot runs write their race files and track profiles into a scratch folder
    user_dir = tempfile.mkdtemp(prefix="vpw_shots_") if args.shots else HERE
    log = not args.no_log and (not args.shots or bool(args.sessions))
    win = MainWindow(src, settings, log_enabled=log, headless=bool(args.shots), root=args.sessions,
                     user_dir=user_dir)
    if moved:
        win.hub.message.emit("Moved your data into userdata/: " + ", ".join(moved))
    win.show()
    if args.shots:
        os.makedirs(args.shots, exist_ok=True)
        win.timer.stop()
        src.advance(900)
        for _ in range(int(args.shot_seconds * 20)):         # 20 Hz of simulated race
            src.advance(0.05)
            win.step()
        win.trackm.detect_corners()
        win._draw_corners()
        shots = [(win.live_ws, 0, "telemetry"), (win.live_ws, 1, "pit"), (win.live_ws, 1, "pit_both"),
                 (win.live_ws, 1, "pit_map"), (win.live_ws, 2, "timing"), (win.live_ws, 3, "race_control"),
                 (win.live_ws, 4, "weather"), (win.plan_ws, 0, "race_setup"), (win.plan_ws, 1, "stint_plan"), (win.plan_ws, 2, "car_setup")]
        for ws, i, name in shots:
            win.ws.setCurrentWidget(ws)
            ws.setCurrentIndex(i)
            if ws is win.live_ws and i == 1:
                win._set_pit_view({"pit": "ring", "pit_both": "both", "pit_map": "map"}[name])
            for _ in range(16):                       # the LIVE side tabs refresh every 15 ticks
                src.advance(0.05)
                win.step()
            app.processEvents()
            win.grab().save(os.path.join(args.shots, f"{name}.png"))
        win.close()
        return
    sys.exit(app.exec_())


if __name__ == "__main__":
    main()
