"""Analysis workspace: past sessions for analysis and race preparation.

Tabs: Sessions (library, runs, laps, tags), Stints (degradation, fuel, tyres, race reference),
Laps (traces of laps from any sessions overlaid, a draggable cursor bar with the values at it, and
the map with every car at the bar), Track map (racing lines, quickest lap per mini-sector or a
channel, the cars at a lap distance, corner figures), Setups
(two sessions' setups side by side) and Race summary (stops, stints, gaps after each stop).
"""
import json
import math
import os
import re
from typing import Dict, List, Optional, Tuple

import numpy as np
import pyqtgraph as pg
from pyqtgraph.Qt import QtCore, QtGui, QtWidgets

from pitwall import paths
from pitwall.game import channels
from pitwall.analysis import lmu_files
from pitwall.live import live_timing as LT
from pitwall.game import recorder
from pitwall.analysis import results_xml as RX
from pitwall.analysis import session_analysis as SA
from pitwall.analysis import track_geometry as TG
from pitwall.analysis.library import Entry, Library, norm_track
from pitwall.plan import planner_xlsx as X
from pitwall.plan.planner_ui import AMBER, BLUE, DIM, FG, GREEN, RED, SetupSheet, _item

LAP_COLOURS = ["#e5484d", "#4cc2ff", "#30a46c", "#ffd60a", "#c77dff", "#f76b15"]   # 1 red, 2 blue, 3 green
PURPLE = "#b45cff"            # session best, as on timing screens
RUN_COLOURS = ["#4cc2ff", "#f5a524", "#30a46c", "#e5484d", "#c77dff", "#12a594", "#d6409f", "#8e4ec6"]
W_COL = channels.W_COL
MAX_LAPS = 6
EXTRA_PLOTS = [("lateral", "Distance from track centre", "m, + is right", [("lateral", "#d5dbe3")], False, None, False)]


def distance_axis(gl, row, link, axis_w):
    """The shared lap-distance scale in a row of its own, so the last trace is no shorter than the others."""
    ax = gl.addPlot(row=row, col=0)
    ax.hideButtons()
    ax.setMenuEnabled(False)
    ax.setMouseEnabled(x=False, y=False)
    left = ax.getAxis("left")
    left.setStyle(showValues=False)
    left.setPen(pg.mkPen(None))
    left.setWidth(axis_w)
    ax.getAxis("bottom").enableAutoSIPrefix(False)
    ax.setLabel("bottom", "lap distance (m)")
    ax.getViewBox().setMaximumHeight(0)
    ax.setMaximumHeight(46)
    ax.setXLink(link)
    gl.ci.layout.setRowStretchFactor(row, 0)
    return ax


def channel_menu(parent, plots, checked, on_toggle):
    """A Channels menu with the plots under headings (Driver inputs, Tyres, Brakes...). Returns the menu and
    {plot id: checkable action}; on_toggle runs when any is ticked or unticked."""
    menu = QtWidgets.QMenu(parent)
    menu.heads = []                # [(heading, separator or None, [plot ids])]
    actions = {}
    for i, (head, items) in enumerate(channels.grouped(plots)):
        sep = menu.addSeparator() if i else None
        lab = QtWidgets.QLabel(head.upper())
        lab.setStyleSheet("color:#4cc2ff; font-weight:bold; font-size:8pt; padding:5px 10px 2px 10px;")
        wa = QtWidgets.QWidgetAction(menu)
        wa.setDefaultWidget(lab)
        wa.setEnabled(False)
        menu.addAction(wa)
        menu.heads.append((wa, sep, [p[0] for p in items]))
        for p in items:
            a = menu.addAction(p[1])
            a.setCheckable(True)
            a.setChecked(p[0] in checked)
            a.toggled.connect(on_toggle)
            actions[p[0]] = a
    return menu, actions


def _split_pedals(plots):
    """Laps are told apart by colour here, so throttle and brake each get their own graph."""
    out = []
    for p in plots:
        if p[0] == "pedals":
            out += [("throttle", "Throttle", "%", [("throttle", "#30a46c")], False, (0, 105), True),
                    ("brake", "Brake", "%", [("brake", "#e5484d")], False, (0, 105), True)]
        else:
            out.append(p)
    return out


AN_PLOTS = _split_pedals(channels.PLOTS) + EXTRA_PLOTS
COLOUR_BY = [("speed", "Speed"), ("throttle", "Throttle"), ("brake", "Brake"), ("gear", "Gear"),
             ("lat_g", "Lateral g"), ("long_g", "Longitudinal g"), ("delta", "Delta to reference"),
             ("tc_active", "TC active"), ("abs_active", "ABS active"), ("steer", "Steering"),
             ("tyre_t_FL", "Tyre temperature FL"), ("tyre_t_FR", "Tyre temperature FR"),
             ("tyre_t_RL", "Tyre temperature RL"), ("tyre_t_RR", "Tyre temperature RR"),
             ("ride_f", "Front ride height"), ("ride_r", "Rear ride height")]
CMAP = pg.ColorMap([0.0, 0.5, 1.0], [(62, 99, 221), (245, 165, 36), (229, 72, 77)])
DELTA_MAP = pg.ColorMap([0.0, 0.5, 1.0], [(48, 164, 108), (90, 100, 115), (229, 72, 77)])


def fmt_lap(t):
    if t is None or (isinstance(t, float) and math.isnan(t)) or t <= 0:
        return "-"
    m, s = divmod(t, 60)
    return f"{int(m)}:{s:06.3f}"


def fnum(v, fmt="{:.2f}"):
    return "-" if v is None or (isinstance(v, float) and math.isnan(v)) else fmt.format(v)


def _code(name):
    parts = [p for p in (name or "").replace(".", " ").split() if p]
    return (parts[-1][:3] if parts else "?").upper()


def _table(cols, stretch=False):
    t = QtWidgets.QTableWidget(0, len(cols))
    t.setHorizontalHeaderLabels(cols)
    t.verticalHeader().hide()
    t.verticalHeader().setDefaultSectionSize(22)
    t.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectRows)
    t.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
    t.horizontalHeader().setSectionResizeMode(
        QtWidgets.QHeaderView.Stretch if stretch else QtWidgets.QHeaderView.Interactive)
    return t


SESSION_KINDS = {"R": ("Race", RED), "Q": ("Qualifying", AMBER), "P": ("Practice", BLUE)}


def _heading(text):
    lab = QtWidgets.QLabel(text.upper())
    lab.setStyleSheet(f"color:{BLUE}; font-weight:bold; font-size:8pt; padding-top:6px;")
    return lab


def _fit_stretch(t, stretch):
    """Columns sized to their contents, except the given ones, which share the rest of the width (and cut
    long text short), so every column stays in view without scrolling sideways."""
    h = t.horizontalHeader()
    for c in range(t.columnCount()):
        h.setSectionResizeMode(c, QtWidgets.QHeaderView.Stretch if c in stretch
                               else QtWidgets.QHeaderView.ResizeToContents)
    t.setTextElideMode(QtCore.Qt.ElideRight)


def _fit(t, pad=8):
    t.resizeColumnsToContents()
    for c in range(t.columnCount()):
        t.setColumnWidth(c, min(t.columnWidth(c) + pad, 260))


def _plot(title, unit=""):
    p = pg.PlotItem()
    p.setTitle(f"<span style='color:{DIM}'>{title}" + (f" ({unit})" if unit else "") + "</span>",
               size="9pt", justify="left")
    p.showGrid(x=True, y=True, alpha=0.15)
    p.setMenuEnabled(False)
    p.hideButtons()
    p.getAxis("left").setWidth(46)
    p.getAxis("left").enableAutoSIPrefix(False)
    p.getAxis("bottom").enableAutoSIPrefix(False)
    return p


def track_file_corners(root, track, L):
    """Corner labels saved by the live tool (tracks/<track>.json), if the layout matches."""
    safe = "".join(c if c.isalnum() or c in "-_ " else "_" for c in track or "").strip()
    try:
        with open(os.path.join(root, "tracks", f"{safe}.json")) as f:
            j = json.load(f)
    except Exception:
        return []
    if abs(float(j.get("track_len", L)) - L) > 60:
        return []
    return [(float(t["dist"]), str(t["label"])) for t in j.get("turns", []) if t.get("label")]


def turn_number(label: str) -> str:
    """T11 -> 11; any other label as it is."""
    m = re.fullmatch(r"[Tt](\d+)", label or "")
    return m.group(1) if m else (label or "")


_CIRCUITS: Optional[list] = None


def circuit_info(main: dict) -> Optional[dict]:
    """The circuits.json record (official turns, sector lines) for a session's layout, if there is one."""
    global _CIRCUITS
    if _CIRCUITS is None:
        try:
            with open(paths.resource("circuits.json"), encoding="utf-8") as f:
                _CIRCUITS = json.load(f).get("circuits", [])
        except Exception:
            _CIRCUITS = []
    names = {norm_track(main.get("layout")), norm_track(main.get("track"))} - {""}
    L = float(main.get("L") or 0)
    for c in _CIRCUITS:
        if names & {norm_track(n) for n in c.get("names", [])} and abs(float(c.get("L", 0)) - L) < 150:
            return c
    return None


# ====================================================================== shared state
class AnalysisState(QtCore.QObject):
    entries_changed = QtCore.pyqtSignal()
    session_changed = QtCore.pyqtSignal()
    laps_changed = QtCore.pyqtSignal()
    tags_changed = QtCore.pyqtSignal()
    cursor = QtCore.pyqtSignal(float)
    names_changed = QtCore.pyqtSignal()

    def __init__(self, root, library: Library, settings: dict):
        super().__init__()
        self.root = root
        self.lib = library
        self.s = settings
        self.s.setdefault("an_correct", True)
        self.s.setdefault("an_effect", {})
        self.s.setdefault("an_slow_pct", 3.0)
        self.s.setdefault("an_corner_names", False)
        self.s.setdefault("an_hide_invalid", True)
        self.s.setdefault("an_types", "PQR")            # Laps tab session list: practice, qualifying, race
        self.current: Optional[Entry] = None
        self.laps: List[Tuple[str, int]] = []
        self._traces: Dict[tuple, Optional[dict]] = {}
        self._corners: Dict[str, list] = {}
        self._geo: Dict[str, Optional[dict]] = {}   # track geometry per layout, from LMU's own files
        self.cursor_d = 0.0                       # lap distance of the cursor, shared by every tab
        self.cursor.connect(self._keep_cursor)

    def _keep_cursor(self, d):
        self.cursor_d = float(d)

    # -- lookups
    def entry(self, eid) -> Optional[Entry]:
        return self.lib.entry(eid)

    def lap(self, eid, n) -> Optional[dict]:
        e = self.entry(eid)
        if e is None:
            return None
        return next((x for x in e.main["laps"] if x["n"] == n), None)

    def trace(self, eid, n) -> Optional[dict]:
        key = (eid, n)
        if key not in self._traces:
            e, lap = self.entry(eid), self.lap(eid, n)
            tr = None
            if e is not None and lap is not None:
                try:
                    tr = self.lib.trace(e, lap)
                except Exception as ex:
                    self.lib.errors[eid] = repr(ex)
            self._traces[key] = tr
            if len(self._traces) > 40:
                self._traces.pop(next(iter(self._traces)))
        return self._traces[key]

    def label(self, eid, n, short=False):
        e, lap = self.entry(eid), self.lap(eid, n)
        if e is None or lap is None:
            return f"{eid} lap {n}"
        m = e.main
        day = m.get("start", "")[5:16].replace("T", " ")
        head = f"{m['type']} {day}"
        if short:
            return f"{head} L{n} {fmt_lap(lap['time'])}"
        return f"{head} {m['track'][:18]} L{n} {fmt_lap(lap['time'])} {_code(lap['driver'])}"

    def effect(self, klass) -> float:
        return float(self.s["an_effect"].get(klass or "?", SA.fuel_effect_default(klass)))

    def _layout_key(self, entry: Entry):
        m = entry.main
        return norm_track(m.get("layout") or m["track"]) + f"/{round(float(m['L'] or 0) / 100)}"

    def corners(self, entry: Entry, tr: Optional[dict] = None):
        """[(distance, label)]: circuits.json first, then the live tool's track file, then detection."""
        m = entry.main
        key = self._layout_key(entry)
        if key in self._corners:
            return self._corners[key]
        c = circuit_info(m)
        cs = [(float(t[0]), str(t[1])) for t in c["turns"]] if c else []
        geo = self.geometry(entry) if cs else None
        if geo is not None:
            cs = TG.snap(cs, geo)                 # each turn onto its bend's apex on the real centre line
        if not cs:
            cs = track_file_corners(self.root, m["track"], m["L"])
        if not cs and tr is not None and "x" in tr:
            cs = SA.detect_corners(tr["x"], tr["y"], m["L"])
        if cs:
            self._corners[key] = cs
        return cs

    GEO_LAPS = 24                                 # clean laps used for a layout's centre line and edges

    def geometry(self, entry: Optional[Entry]) -> Optional[dict]:
        """The layout's centre line, edges and curvature from LMU's Path Lateral and Track Edge channels (see
        track_geometry), built from up to GEO_LAPS clean laps of the layout's LMU sessions, newest first.
        Kept per layout in sessions/geometry and rebuilt when the layout has a session it has not used.
        None for the tool's own recordings, which use other map coordinates."""
        if entry is None or entry.lmu is None:
            return None
        key = self._layout_key(entry)
        if key in self._geo:
            return self._geo[key]
        ents = sorted((e for e in self.lib.entries if e.lmu and self._layout_key(e) == key),
                      key=lambda e: -float(e.lmu.get("mtime") or 0))
        sources = sorted(os.path.basename(e.lmu["path"]) for e in ents)
        path = os.path.join(self.lib.root, "geometry", re.sub(r"[^A-Za-z0-9]+", "_", key) + ".json")
        geo = None
        try:
            with open(path, encoding="utf-8") as f:
                js = json.load(f)
            if js.get("sources") == sources:
                geo = TG.from_json(js)
        except (OSError, ValueError):
            pass
        if geo is None:
            trs = []
            for e in ents:
                for lap in SA.clean_laps(e.lmu["laps"])[:3]:
                    try:
                        tr = self.lib.trace(e, lap)
                    except Exception as ex:
                        self.lib.errors[e.id] = repr(ex)
                        tr = None
                    if tr is not None:
                        trs.append(tr)
                if len(trs) >= self.GEO_LAPS:
                    break
            geo = TG.build(trs, float(entry.lmu["L"]))
            if geo is not None:
                try:
                    os.makedirs(os.path.dirname(path), exist_ok=True)
                    with open(path, "w", encoding="utf-8") as f:
                        json.dump(dict(TG.to_json(geo), sources=sources), f)
                except OSError:
                    pass
        self._geo[key] = geo
        return geo

    def corner_name(self, entry: Entry, label: str) -> str:
        c = circuit_info(entry.main)
        return next((str(t[2]) for t in c["turns"] if len(t) > 2 and t[1] == label), "") if c else ""

    def corner_labels(self, entry: Entry, tr: Optional[dict] = None):
        """corners() as shown: the turn number alone (11, not T11), or the corner's name where known when
        Corner names is on."""
        out = []
        for d, lab in self.corners(entry, tr):
            name = self.corner_name(entry, lab) if self.s["an_corner_names"] else ""
            out.append((d, name or turn_number(lab)))
        return out

    def set_names(self, on: bool):
        if bool(on) != bool(self.s["an_corner_names"]):
            self.s["an_corner_names"] = bool(on)
            self.names_changed.emit()

    def sectors(self, entry: Entry) -> List[float]:
        """Sector line distances: from LMU's own sector events in this session, another session of the
        same layout, or circuits.json. The start/finish line is distance 0."""
        sd = (entry.lmu or {}).get("sector_d") or []
        if not sd:
            key = self._layout_key(entry)
            sd = next((e.lmu["sector_d"] for e in self.lib.entries
                       if e.lmu and e.lmu.get("sector_d") and self._layout_key(e) == key), [])
        if not sd:
            c = circuit_info(entry.main)
            sd = c.get("sectors", []) if c else []
        return [float(x) for x in sd]

    # -- selection
    def set_current(self, entry: Optional[Entry]):
        self.current = entry
        self.session_changed.emit()

    def add_lap(self, eid, n) -> bool:
        """Add a lap to the compared laps (selection order kept); False when MAX_LAPS are already chosen."""
        if (eid, n) in self.laps:
            return True
        if len(self.laps) >= MAX_LAPS:
            return False
        self.laps.append((eid, n))
        self.laps_changed.emit()
        return True

    def drop_lap(self, eid, n):
        if (eid, n) in self.laps:
            self.remove_lap(self.laps.index((eid, n)))

    def remove_lap(self, i):
        if 0 <= i < len(self.laps):
            self.laps.pop(i)
            self.laps_changed.emit()

    def make_reference(self, i):
        if 0 < i < len(self.laps):
            self.laps.insert(0, self.laps.pop(i))
            self.laps_changed.emit()

    def clear_laps(self):
        self.laps = []
        self.laps_changed.emit()

    def lap_traces(self):
        """[(colour, eid, n, trace)] for the compared laps that have a trace."""
        out = []
        for i, (eid, n) in enumerate(self.laps):
            tr = self.trace(eid, n)
            if tr is not None:
                out.append((LAP_COLOURS[i % len(LAP_COLOURS)], eid, n, tr))
        return out


# ====================================================================== sessions tab
class SessionsTab(QtWidgets.QWidget):
    def __init__(self, st: AnalysisState, set_lmu_dir):
        super().__init__()
        self.st = st
        self.set_lmu_dir = set_lmu_dir
        self._loading = False
        self._todo: List[str] = []
        self._done = 0
        lay = QtWidgets.QVBoxLayout(self)
        top = QtWidgets.QHBoxLayout()
        self.dir_lbl = QtWidgets.QLabel("")
        self.dir_lbl.setStyleSheet(f"color:{DIM};")
        top.addWidget(self.dir_lbl, 1)
        for text, fn in (("LMU telemetry folder...", self._pick_dir), ("Rescan", self.rescan),
                         ("Import team-mate files...", self._import)):
            b = QtWidgets.QPushButton(text)
            b.clicked.connect(fn)
            top.addWidget(b)
        lay.addLayout(top)
        flt = QtWidgets.QHBoxLayout()
        flt.addWidget(QtWidgets.QLabel("Track"))
        self.f_track = QtWidgets.QComboBox()
        self.f_track.setMinimumWidth(220)
        self.f_track.currentIndexChanged.connect(self._fill)
        flt.addWidget(self.f_track)
        flt.addWidget(QtWidgets.QLabel("Class"))
        self.f_class = QtWidgets.QComboBox()
        self.f_class.setMinimumWidth(110)
        self.f_class.currentIndexChanged.connect(self._fill)
        flt.addWidget(self.f_class)
        flt.addWidget(QtWidgets.QLabel("Session"))
        self.f_type = QtWidgets.QComboBox()
        self.f_type.addItems(["All", "Practice", "Qualifying", "Race"])
        self.f_type.currentIndexChanged.connect(self._fill)
        flt.addWidget(self.f_type)
        self.f_text = QtWidgets.QLineEdit()
        self.f_text.setPlaceholderText("Car or driver contains")
        self.f_text.textChanged.connect(self._fill)
        flt.addWidget(self.f_text, 1)
        self.f_laps = QtWidgets.QCheckBox("Hide sessions without a timed lap")
        self.f_laps.setChecked(True)
        self.f_laps.toggled.connect(self._fill)
        flt.addWidget(self.f_laps)
        self.progress = QtWidgets.QLabel("")
        flt.addWidget(self.progress)
        lay.addLayout(flt)

        split = QtWidgets.QSplitter(QtCore.Qt.Horizontal)
        self.table = _table(["When (UTC)", "Session", "Track", "Car", "Class", "Driver", "Laps", "Best",
                             "Keep", "Ref"])
        self.table.setAlternatingRowColors(True)
        self.table.setShowGrid(False)
        self.table.verticalHeader().setDefaultSectionSize(26)
        self.table.setStyleSheet(f"QTableWidget {{ alternate-background-color: #141920; }} "
                                 f"QTableWidget::item {{ padding: 0px 6px; }}")
        self.table.setToolTip("Keep: copied into the tool's folder. Ref: runs ticked as race reference.")
        self.table.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarAlwaysOff)
        self.table.itemSelectionChanged.connect(self._picked)
        split.addWidget(self.table)
        right = QtWidgets.QWidget()
        rv = QtWidgets.QVBoxLayout(right)
        rv.setContentsMargins(8, 0, 0, 0)
        rv.setSpacing(6)
        self.head = QtWidgets.QLabel("Pick a session")
        self.head.setTextFormat(QtCore.Qt.RichText)
        self.head.setWordWrap(True)
        self.head.setStyleSheet(f"background:#171c23; border:1px solid #2a313b; border-radius:6px; "
                                f"padding:10px 12px;")
        rv.addWidget(self.head)
        row = QtWidgets.QHBoxLayout()
        self.keep = QtWidgets.QCheckBox("Keep (copy into the tool's folder)")
        self.keep.toggled.connect(self._keep)
        row.addWidget(self.keep)
        row.addStretch(1)
        rv.addLayout(row)
        rv.addWidget(_heading("Runs"))
        self.runs = _table(["Run", "Laps", "Clean", "Tyre", "Driver", "Best", "Average", "Trend",
                            "Fuel/lap", "VE/lap", "Ref"])
        self.runs.setToolTip("Laps between pit visits. Trend: lap time change per lap (s). "
                             "Tick Ref to use the run as race reference in the race plan.")
        self.runs.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarAlwaysOff)
        self.runs.setAlternatingRowColors(True)
        self.runs.setShowGrid(False)
        self.runs.verticalHeader().setDefaultSectionSize(26)
        self.runs.setVerticalScrollBarPolicy(QtCore.Qt.ScrollBarAlwaysOff)
        self.runs.itemChanged.connect(self._ref_ticked)
        rv.addWidget(self.runs)
        self.runs.setStyleSheet(TICK_STYLE + " QTableWidget { alternate-background-color: #141920; } "
                                "QTableWidget::item { padding: 0px 6px; }")
        rv.addWidget(_heading("Notes"))
        self.notes = QtWidgets.QPlainTextEdit()
        self.notes.setPlaceholderText("Anything worth remembering about this session")
        self.notes.setMinimumHeight(70)
        self.notes.setMaximumHeight(140)
        self.notes.textChanged.connect(self._notes)
        rv.addWidget(self.notes)
        rv.addStretch(1)
        split.addWidget(right)
        split.setStretchFactor(0, 3)
        split.setStretchFactor(1, 2)
        split.setSizes([980, 680])
        lay.addWidget(split, 1)
        self.timer = QtCore.QTimer(self)
        self.timer.timeout.connect(self._index_step)
        st.session_changed.connect(self._session_changed)
        self.rescan()

    # -- library
    def _pick_dir(self):
        d = QtWidgets.QFileDialog.getExistingDirectory(self, "LMU telemetry folder (UserData/Telemetry)",
                                                       self.st.lib.lmu_dir)
        if d:
            self.set_lmu_dir(d)
            self.rescan()

    def _import(self):
        paths, _ = QtWidgets.QFileDialog.getOpenFileNames(self, "Team-mate's LMU telemetry files", "",
                                                          "LMU telemetry (*.duckdb)")
        if paths:
            self.st.lib.import_files(paths)
            self.rescan()

    def rescan(self):
        lib = self.st.lib
        ok = lmu_files.available()
        self.dir_lbl.setText(("LMU telemetry: " + lib.lmu_dir + ("" if os.path.isdir(lib.lmu_dir) else "  (not found)"))
                             if ok else "duckdb is not installed (pip install duckdb): only the tool's own "
                                        "recordings can be read")
        self._todo = lib.pending()
        self._done = 0
        if self._todo:
            self.timer.start(15)
        else:
            self._finish()

    def _index_step(self):
        if not self._todo:
            self.timer.stop()
            self._finish()
            return
        self.st.lib.index_one(self._todo.pop(0))
        self._done += 1
        self.progress.setText(f"Reading sessions {self._done}/{self._done + len(self._todo)}")

    def _finish(self):
        self.progress.setText(f"{len(self.st.lib.summaries)} files" +
                              (f", {len(self.st.lib.errors)} unreadable" if self.st.lib.errors else ""))
        self.st.lib.rebuild()
        self._tracks()
        self._fill()
        self.st.entries_changed.emit()

    def _tracks(self):
        cur = self.f_track.currentText()
        names = sorted({e.main["track"] for e in self.st.lib.entries})
        self.f_track.blockSignals(True)
        self.f_track.clear()
        self.f_track.addItems(["All tracks"] + names)
        self.f_track.setCurrentText(cur if cur in names else "All tracks")
        self.f_track.blockSignals(False)
        cur = self.f_class.currentText()
        names = sorted({e.main.get("klass", "") for e in self.st.lib.entries} - {""})
        self.f_class.blockSignals(True)
        self.f_class.clear()
        self.f_class.addItems(["All classes"] + names)
        self.f_class.setCurrentText(cur if cur in names else "All classes")
        self.f_class.blockSignals(False)

    def visible_entries(self):
        tr = self.f_track.currentText()
        kl = self.f_class.currentText()
        ty = self.f_type.currentText()[:1]
        txt = self.f_text.text().strip().lower()
        out = []
        for e in self.st.lib.entries:
            m = e.main
            if tr and tr != "All tracks" and m["track"] != tr:
                continue
            if kl and kl != "All classes" and m.get("klass", "") != kl:
                continue
            if ty != "A" and m["type"] != ty:
                continue
            if txt and txt not in (m.get("car", "") + " " + m.get("driver", "")).lower():
                continue
            if self.f_laps.isChecked() and not any(x["time"] for x in m["laps"] if not x["kind"].endswith("PART")):
                continue
            out.append(e)
        return out

    def _fill(self):
        es = self.visible_entries()
        self._entries = es
        t = self.table
        t.blockSignals(True)
        t.setRowCount(len(es))
        cur = self.st.current.id if self.st.current else None
        centre = QtCore.Qt.AlignCenter
        for i, e in enumerate(es):
            m = e.main
            stt = SA.session_stats(m)
            tag = self.st.lib.tags.get(e.id, {})
            kind, kcol = SESSION_KINDS.get(m["type"], (m["type"], FG))
            vals = [(m.get("start", "")[:16].replace("T", "  "), DIM, None), (kind, kcol, None),
                    (m["track"], FG, None), (m.get("car", ""), FG, None), (m.get("klass", ""), DIM, None),
                    (m.get("driver", ""), FG, None), (str(stt["laps"]), FG, centre),
                    (fmt_lap(stt["best"]), FG, None), ("\u2713" if tag.get("keep") else "", GREEN, centre),
                    (str(len(tag["ref_runs"])) if tag.get("ref_runs") else "", GREEN, centre)]
            for j, (v, col, al) in enumerate(vals):
                it = _item(v, colour=col, align=al)
                if j == 1:
                    f = it.font()
                    f.setBold(True)
                    it.setFont(f)
                t.setItem(i, j, it)
            if e.id == cur:
                t.selectRow(i)
        t.blockSignals(False)
        _fit_stretch(t, (2, 3))

    def _picked(self):
        rows = {i.row() for i in self.table.selectedItems()}
        if not rows:
            return
        e = self._entries[min(rows)]
        if e is not self.st.current:
            self.st.set_current(e)

    def _session_changed(self):
        """The current session changed here or on the Laps tab: follow it in the table and the details."""
        cur = self.st.current
        i = next((k for k, e in enumerate(getattr(self, "_entries", [])) if e is cur), None)
        if i is not None and not any(it.row() == i for it in self.table.selectedItems()):
            self.table.blockSignals(True)
            self.table.selectRow(i)
            self.table.blockSignals(False)
        self.show_entry()

    # -- details
    def show_entry(self):
        e = self.st.current
        if e is None:
            return
        m = e.main
        stt = SA.session_stats(m, self.st.s["an_slow_pct"])
        tag = self.st.lib.tags.get(e.id, {})
        bs = stt["best_sectors"]
        kind, kcol = SESSION_KINDS.get(m["type"], (m.get("type_name", ""), FG))

        def tile(cap, val, col=FG, size=17):
            return (f"<td style='padding:2px 18px 2px 0px;'><span style='color:{DIM}; font-size:8pt;'>{cap}</span>"
                    f"<br><span style='color:{col}; font-size:{size}px; font-weight:bold;'>{val}</span></td>")

        def row(cells):
            return "<table cellspacing='0' cellpadding='0' style='margin-top:8px;'><tr>" + "".join(cells) + \
                "</tr></table>"

        when = m.get("start", "")[:16].replace("T", "  ")
        sub = "  \u00b7  ".join(x for x in (m.get("car", ""), m.get("klass", ""), m.get("driver", ""),
                                            m.get("weather", "")) if x)
        src = f"Source: {e.sources()}" + (", field recorded" if e.rec and e.rec.get("has_field") else "")
        self.head.setText(
            f"<span style='color:{BLUE}; font-size:19px; font-weight:bold;'>{m['track']}</span><br>"
            f"<span style='color:{kcol}; font-weight:bold;'>{m.get('type_name', '') or kind}</span>"
            f"<span style='color:{DIM};'>  \u00b7  {when} UTC</span><br>"
            f"<span>{sub}</span>"
            + row([tile("BEST", fmt_lap(stt["best"]), PURPLE), tile("THEORETICAL", fmt_lap(stt["theoretical"])),
                   tile("AVERAGE", fmt_lap(stt["avg"])), tile("SPREAD", fnum(stt["spread"], "{:.3f}") + " s")])
            + row([tile("S1", fnum(bs[0], "{:.3f}"), size=14), tile("S2", fnum(bs[1], "{:.3f}"), size=14),
                   tile("S3", fnum(bs[2], "{:.3f}"), size=14), tile("CLEAN LAPS", f"{stt['clean']} / {stt['laps']}", size=14),
                   tile("RUNS", str(stt["runs"]), size=14), tile("PIT VISITS", str(stt["stops"]), size=14)])
            + f"<div style='color:{DIM}; font-size:8pt; margin-top:8px;'>{src}</div>")
        self._loading = True
        try:
            self.keep.setEnabled(e.lmu is not None)
            self.keep.setChecked(bool(tag.get("keep")))
            self.notes.setPlainText(tag.get("notes", ""))
            refs = set(tag.get("ref_runs", []))
            eff = self.st.effect(m.get("klass"))
            self.runs.setRowCount(len(m["runs"]))
            for i, r in enumerate(m["runs"]):
                rs = SA.run_stats(m, r["run"], eff, self.st.s["an_correct"], self.st.s["an_slow_pct"])
                vals = [str(r["run"]), str(rs["laps"]), str(rs["clean"]), rs["compound"], rs["driver"],
                        fmt_lap(rs["best"]), fmt_lap(rs["avg"]), fnum(rs["trend"], "{:+.3f}"),
                        fnum(rs["fuel_per_lap"]), fnum(rs["ve_per_lap"])]
                for j, v in enumerate(vals):
                    self.runs.setItem(i, j, _item(v))
                it = QtWidgets.QTableWidgetItem("")
                it.setFlags(QtCore.Qt.ItemIsUserCheckable | QtCore.Qt.ItemIsEnabled)
                it.setCheckState(QtCore.Qt.Checked if r["run"] in refs else QtCore.Qt.Unchecked)
                it.setData(QtCore.Qt.UserRole, r["run"])
                self.runs.setItem(i, 10, it)
            _fit_stretch(self.runs, (4,))
            self.runs.setFixedHeight(self.runs.horizontalHeader().height() + 26 * max(len(m["runs"]), 1)
                                     + 2 * self.runs.frameWidth())
        finally:
            self._loading = False

    def _keep(self, on):
        if self._loading or self.st.current is None:
            return
        try:
            self.st.lib.keep(self.st.current.id, on)
        except OSError as ex:
            QtWidgets.QMessageBox.warning(self, "Keep", f"Could not copy the file: {ex}")
        self._fill()

    def _notes(self):
        if self._loading or self.st.current is None:
            return
        self.st.lib.tag(self.st.current.id)["notes"] = self.notes.toPlainText()
        self.st.lib.save_tags()

    def _ref_ticked(self, it):
        if self._loading or self.st.current is None or it.column() != 10:
            return
        self.st.lib.set_reference(self.st.current.id, it.data(QtCore.Qt.UserRole),
                                  it.checkState() == QtCore.Qt.Checked)
        self._fill()
        self.st.tags_changed.emit()


# ====================================================================== stints tab
class StintsTab(QtWidgets.QWidget):
    def __init__(self, st: AnalysisState, send_reference):
        super().__init__()
        self.st = st
        self.send_reference = send_reference
        self._loading = False
        lay = QtWidgets.QHBoxLayout(self)
        left = QtWidgets.QVBoxLayout()
        lab = QtWidgets.QLabel("Runs")
        lab.setStyleSheet(f"color:{DIM};")
        left.addWidget(lab)
        self.list = QtWidgets.QListWidget()
        self.list.setToolTip("This session's runs, plus every race reference run at this track")
        self.list.itemChanged.connect(lambda _i: None if self._loading else self.redraw())
        left.addWidget(self.list, 1)
        box = QtWidgets.QGroupBox("Fuel correction")
        form = QtWidgets.QFormLayout(box)
        self.corr = QtWidgets.QCheckBox("Take the fuel load out of lap times")
        self.corr.setChecked(bool(st.s["an_correct"]))
        self.corr.toggled.connect(self._corr)
        form.addRow(self.corr)
        self.effect = QtWidgets.QDoubleSpinBox()
        self.effect.setRange(0.0, 0.2)
        self.effect.setDecimals(3)
        self.effect.setSingleStep(0.005)
        self.effect.setSuffix(" s per kg per lap")
        self.effect.valueChanged.connect(self._effect)
        form.addRow("Fuel effect", self.effect)
        self.slow = QtWidgets.QDoubleSpinBox()
        self.slow.setRange(0.5, 20)
        self.slow.setSuffix(" % slower than median")
        self.slow.setValue(float(st.s["an_slow_pct"]))
        self.slow.valueChanged.connect(self._slow)
        form.addRow("Leave out laps", self.slow)
        box.setToolTip(f"Fuel at {SA.FUEL_DENSITY} kg/L. Deg is the corrected trend (tyres alone); "
                       "trend is raw (tyres and fuel burn, what a stint really does).")
        left.addWidget(box)
        b = QtWidgets.QPushButton("Send race reference runs to the race plan")
        b.clicked.connect(lambda: self.send_reference(True))
        left.addWidget(b)
        self.ref_lbl = QtWidgets.QLabel("")
        self.ref_lbl.setWordWrap(True)
        left.addWidget(self.ref_lbl)
        holder = QtWidgets.QWidget()
        holder.setLayout(left)
        holder.setFixedWidth(360)
        lay.addWidget(holder)
        right = QtWidgets.QVBoxLayout()
        self.gl = pg.GraphicsLayoutWidget()
        self.p_time = _plot("Lap time against lap of the run", "s")
        self.p_wear = _plot("Tyre life used per lap, average of four", "%")
        self.p_fuel = _plot("Fuel used per lap", "L")
        self.p_ve = _plot("Virtual energy used per lap", "%")
        self.gl.addItem(self.p_time, 0, 0, 1, 2)
        self.gl.addItem(self.p_wear, 1, 0)
        self.gl.addItem(self.p_fuel, 1, 1)
        self.gl.addItem(self.p_ve, 2, 0)
        self.p_temp = _plot("Tyre temperature (centre), average of four", "C")
        self.gl.addItem(self.p_temp, 2, 1)
        for p in (self.p_wear, self.p_fuel, self.p_ve, self.p_temp, self.p_time):
            p.setLabel("bottom", "lap of the run")
        right.addWidget(self.gl, 3)
        self.table = _table(["Session", "Run", "Compound", "Driver", "Clean laps", "Best", "Average", "Spread",
                             "Deg s/lap", "Trend s/lap", "Fuel/lap", "VE/lap", "Wear/lap FL", "FR", "RL", "RR",
                             "Temp FL", "FR", "RL", "RR", "Press FL", "FR", "RL", "RR", "Ref"])
        right.addWidget(self.table, 2)
        self.comp = QtWidgets.QLabel("")
        self.comp.setWordWrap(True)
        right.addWidget(self.comp)
        lay.addLayout(right, 1)
        st.session_changed.connect(self.reload)
        st.tags_changed.connect(self.reload)
        st.entries_changed.connect(self.reload)

    def _corr(self, on):
        self.st.s["an_correct"] = bool(on)
        self.redraw()

    def _klass(self):
        return self.st.current.main.get("klass") if self.st.current else "?"

    def _effect(self, v):
        if not self._loading:
            self.st.s["an_effect"][self._klass() or "?"] = round(float(v), 4)
            self.redraw()

    def _slow(self, v):
        self.st.s["an_slow_pct"] = float(v)
        self.redraw()

    def reload(self):
        e = self.st.current
        self._loading = True
        try:
            self.effect.setValue(self.st.effect(self._klass()))
            self.list.clear()
            items = []
            if e is not None:
                for r in e.main["runs"]:
                    items.append((e, r["run"], True))
                for re_, run in self.st.lib.reference_runs(e.main["track"]):
                    if not (re_.id == e.id):
                        items.append((re_, run, True))
            for ent, run, on in items:
                rs = SA.run_stats(ent.main, run)
                if rs["laps"] == 0:
                    continue
                ref = run in self.st.lib.tags.get(ent.id, {}).get("ref_runs", [])
                lab = (f"{ent.main['type']} {ent.main.get('start', '')[5:16].replace('T', ' ')} run {run}: "
                       f"{rs['laps']} laps, {rs['compound']}" + ("  [reference]" if ref else ""))
                it = QtWidgets.QListWidgetItem(lab)
                it.setFlags(it.flags() | QtCore.Qt.ItemIsUserCheckable)
                it.setCheckState(QtCore.Qt.Checked if (on and rs["clean"] >= 2) else QtCore.Qt.Unchecked)
                it.setData(QtCore.Qt.UserRole, (ent.id, run))
                self.list.addItem(it)
        finally:
            self._loading = False
        self.redraw()

    def chosen(self):
        out = []
        for i in range(self.list.count()):
            it = self.list.item(i)
            if it.checkState() == QtCore.Qt.Checked:
                eid, run = it.data(QtCore.Qt.UserRole)
                e = self.st.entry(eid)
                if e is not None:
                    out.append((e, run))
        return out

    def redraw(self):
        for p in (self.p_time, self.p_wear, self.p_fuel, self.p_ve, self.p_temp):
            p.clear()
        rows = []
        slow = self.st.s["an_slow_pct"]
        corr = self.st.s["an_correct"]
        for k, (e, run) in enumerate(self.chosen()):
            m = e.main
            col = RUN_COLOURS[k % len(RUN_COLOURS)]
            rs = SA.run_stats(m, run, self.st.effect(m.get("klass")), corr, slow)
            rows.append((e, rs, col))
            if rs["xs"]:
                self.p_time.plot(rs["xs"], rs["ys"], pen=None, symbol="o", symbolSize=7, symbolBrush=col, symbolPen=None)
                if rs["deg"] is not None:
                    xs = np.array([min(rs["xs"]), max(rs["xs"])], float)
                    self.p_time.plot(xs, rs["intercept"] + rs["deg"] * xs, pen=pg.mkPen(col, width=2))
            laps = [x for x in m["laps"] if x["run"] == run and not x["kind"]]
            first = rs["first_lap"]
            xs = [x["n"] - first for x in laps]

            def series(fn):
                pts = [(xx, fn(x)) for xx, x in zip(xs, laps) if fn(x) is not None]
                return [a for a, _b in pts], [b for _a, b in pts]
            for plot, fn in ((self.p_wear, lambda x: _mean(x["wear_used"])),
                             (self.p_fuel, lambda x: x["fuel_used"]), (self.p_ve, lambda x: x["ve_used"]),
                             (self.p_temp, lambda x: _mean([w[1] for w in x["tyre_lcr"]]))):
                a, b = series(fn)
                if a:
                    plot.plot(a, b, pen=pg.mkPen(col, width=2), symbol="o", symbolSize=5, symbolBrush=col)
        self.p_time.setLabel("left", "fuel-corrected s" if corr else "s")
        t = self.table
        t.setRowCount(len(rows))
        by_comp: Dict[str, list] = {}
        for i, (e, rs, col) in enumerate(rows):
            ref = rs["run"] in self.st.lib.tags.get(e.id, {}).get("ref_runs", [])
            vals = [f"{e.main['type']} {e.main.get('start', '')[5:16].replace('T', ' ')}", str(rs["run"]), rs["compound"],
                    rs["driver"], str(rs["clean"]), fmt_lap(rs["best"]), fmt_lap(rs["avg"]), fnum(rs["spread"], "{:.3f}"),
                    fnum(rs["deg"], "{:+.3f}"), fnum(rs["trend"], "{:+.3f}"), fnum(rs["fuel_per_lap"]),
                    fnum(rs["ve_per_lap"])] + [fnum(w, "{:.2f}") for w in rs["wear_per_lap"]] + \
                   [fnum(w, "{:.0f}") for w in rs["tyre_t"]] + [fnum(w, "{:.1f}") for w in rs["tyre_p"]] + \
                   ["yes" if ref else ""]
            for j, v in enumerate(vals):
                t.setItem(i, j, _item(v, colour=col if j == 0 else (GREEN if (j == 24 and v) else FG)))
            if rs["deg"] is not None and rs["compound"]:
                by_comp.setdefault(rs["compound"], []).append(rs["deg"])
        _fit(t)
        self.comp.setText("Degradation by compound (" + ("fuel-corrected" if corr else "raw") + "): " + (
            ", ".join(f"<b>{c}</b> {sum(v) / len(v):+.3f} s/lap over {len(v)} run{'s' if len(v) != 1 else ''}"
                      for c, v in by_comp.items()) if by_comp else "needs runs with three or more clean laps"))
        self.ref_lbl.setText(self.send_reference(False) or "")


def _mean(v):
    v = [x for x in v if x is not None]
    return sum(v) / len(v) if v else None


# ====================================================================== lap selector (Laps tab)
TICK_STYLE = ("QTableWidget::indicator { width: 13px; height: 13px; border: 1px solid #8b95a3; "
              "background: #0e1116; } QTableWidget::indicator:checked { background: #4cc2ff; "
              "border: 1px solid #ffffff; }")


class LapSelector(QtWidgets.QWidget):
    """A session's laps with sectors, lap time and delta to the fastest lap; tick Selected to compare a lap.
    The number in Selected is the order ticked: 1 is the baseline (red), 2 blue, 3 green."""
    width_changed = QtCore.pyqtSignal(int)

    def __init__(self, st: AnalysisState, extra: Optional[QtWidgets.QWidget] = None):
        super().__init__()
        self.st = st
        self._loading = False
        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        row = QtWidgets.QHBoxLayout()
        self.session = QtWidgets.QComboBox()
        self.session.setToolTip("The session whose laps are listed; laps from several sessions can be compared")
        self.session.setSizeAdjustPolicy(QtWidgets.QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.session.setMinimumContentsLength(8)
        self.session.currentIndexChanged.connect(self._session_picked)
        row.addWidget(self.session, 1)
        if extra is not None:
            row.addWidget(extra)
        lay.addLayout(row)
        row_t = QtWidgets.QHBoxLayout()
        self.types = {}
        for k, tip in (("R", "race"), ("Q", "qualifying"), ("P", "practice")):
            cb = QtWidgets.QCheckBox(k)
            cb.setToolTip(f"List {tip} sessions")
            cb.setChecked(k in st.s["an_types"])
            cb.toggled.connect(self._types_toggled)
            row_t.addWidget(cb)
            self.types[k] = cb
        self.match = QtWidgets.QLabel("")
        self.match.setStyleSheet(f"color:{DIM};")
        self.match.setToolTip("With a reference lap ticked, only sessions at the same track layout in the same "
                              "class are listed")
        row_t.addWidget(self.match, 1)
        lay.addLayout(row_t)
        row2 = QtWidgets.QHBoxLayout()
        self.hide_invalid = QtWidgets.QCheckBox("Hide invalid laps")
        self.hide_invalid.setToolTip("Hide out, in, part and invalid laps")
        self.hide_invalid.setChecked(bool(st.s["an_hide_invalid"]))
        self.hide_invalid.toggled.connect(self._hide_toggled)
        row2.addWidget(self.hide_invalid)
        self.names = QtWidgets.QCheckBox("Corner names")
        self.names.setToolTip("Show corner names instead of turn numbers where the names are known")
        self.names.setChecked(bool(st.s["an_corner_names"]))
        self.names.toggled.connect(st.set_names)
        st.names_changed.connect(lambda: self.names.setChecked(bool(st.s["an_corner_names"])))
        row2.addWidget(self.names)
        row2.addStretch(1)
        self.clear_btn = QtWidgets.QPushButton("✕  Clear selection")
        self.clear_btn.setToolTip("Untick every selected lap, in this session and any other")
        self.clear_btn.setStyleSheet("QPushButton { padding: 2px 8px; } "
                                     "QPushButton:enabled { color: #ff8a8a; border: 1px solid #5a2a2e; }")
        self.clear_btn.clicked.connect(self._clear)
        row2.addWidget(self.clear_btn)
        lay.addLayout(row2)
        self.laps = _table(["Lap #", "Sector 1", "Sector 2", "Sector 3", "Laptime", "Delta to FL", "Selected"])
        self.laps.itemChanged.connect(self._lap_ticked)
        self.laps.setStyleSheet(TICK_STYLE + " QHeaderView::section { padding: 2px 3px; } "
                                "QTableWidget::item { padding: 0px 2px; }")
        self.laps.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarAlwaysOff)
        _fit(self.laps, 2)
        lay.addWidget(self.laps, 1)
        self.lap_note = QtWidgets.QLabel("")
        self.lap_note.setStyleSheet(f"color:{AMBER};")
        self.lap_note.hide()
        lay.addWidget(self.lap_note)
        st.entries_changed.connect(self._sessions)
        st.session_changed.connect(self._session_changed)
        st.laps_changed.connect(self._laps_changed)
        st.laps_changed.connect(self._clear_state)
        self._sessions()
        self._clear_state()

    def showEvent(self, ev):
        super().showEvent(ev)
        _fit(self.laps, 2)                      # column widths measured while hidden run wide
        self._fit_width()

    def _fit_width(self):
        """Tell the Laps tab how wide the lap table is, so the left column is exactly that wide."""
        t = self.laps
        t.setColumnWidth(t.columnCount() - 1, 62)
        sb = 14                                               # the theme's scroll bar, when there is one
        w = sum(t.columnWidth(c) for c in range(t.columnCount())) + sb + 2 * t.frameWidth()
        self.width_changed.emit(max(w, self.layout().itemAt(0).minimumSize().width()))

    def _clear_state(self):
        """The X button shows how many laps are selected, including those in sessions not on screen."""
        n = len(self.st.laps)
        self.clear_btn.setEnabled(n > 0)
        self.clear_btn.setText(f"✕  Clear {n} lap{'s' if n != 1 else ''}" if n else "✕  Clear selection")

    def _clear(self):
        self._note("")
        self.st.clear_laps()

    def _hide_toggled(self, on):
        self.st.s["an_hide_invalid"] = bool(on)
        self._fill_laps()

    def _note(self, text):
        self.lap_note.setText(text)
        self.lap_note.setVisible(bool(text))

    # -- the session
    @staticmethod
    def _kind(e):
        """Sessions whose laps can be compared: the same track layout and class."""
        m = e.main
        return norm_track(m.get("layout") or m["track"]), m.get("klass", "")

    def _types_toggled(self):
        self.st.s["an_types"] = "".join(k for k, cb in self.types.items() if cb.isChecked())
        self._sessions()

    def _laps_changed(self):
        ref = self.st.entry(self.st.laps[0][0]) if self.st.laps else None
        key = self._kind(ref) if ref is not None else None
        if key != getattr(self, "_ref_kind", None):
            self._sessions()                    # the reference lap changed: the list follows it
        else:
            self._fill_laps()

    def _sessions(self):
        """Sessions with a timed lap, of the ticked types; once a reference lap is ticked, only those at the
        same track layout in the same class. The session on screen is always listed."""
        ref = self.st.entry(self.st.laps[0][0]) if self.st.laps else None
        self._ref_kind = self._kind(ref) if ref is not None else None
        types = self.st.s["an_types"]
        self._entries = [e for e in self.st.lib.entries if any(x["time"] for x in e.main["laps"])
                         and (e is self.st.current or (e.main["type"] in types
                              and (self._ref_kind is None or self._kind(e) == self._ref_kind)))]
        if ref is not None:
            m = ref.main
            self.match.setText(f"{m['track'][:26]}, {m.get('klass', '')}")
        else:
            self.match.setText("all tracks")
        self.session.blockSignals(True)
        self.session.clear()
        for e in self._entries:
            m = e.main
            best = min((x["time"] for x in m["laps"] if x["valid"] and x["time"]), default=None)
            self.session.addItem(f"{m.get('start', '')[5:16].replace('T', ' ')}  {m['type']}  {m['track'][:24]}  "
                                 f"{m.get('car', '')[:22]}  {fmt_lap(best)}")
        self.session.setCurrentIndex(next((i for i, e in enumerate(self._entries) if e is self.st.current), -1))
        self.session.blockSignals(False)
        self._fill_laps()

    def _session_picked(self, i):
        if 0 <= i < len(self._entries) and self._entries[i] is not self.st.current:
            self.st.set_current(self._entries[i])

    def _session_changed(self):
        i = next((k for k, e in enumerate(self._entries) if e is self.st.current), -1)
        if i < 0 and self.st.current is not None:
            self._sessions()
            return
        self.session.blockSignals(True)
        self.session.setCurrentIndex(i)
        self.session.blockSignals(False)
        self._fill_laps()

    # -- the laps
    def _fill_laps(self):
        """Lap #, sectors, lap time, delta to the session's fastest lap and the selection order.

        Purple: the session's best sector or lap; green: faster than the baseline (selection 1);
        white: slower. Out, in, part and invalid laps are grey and never coloured."""
        e = self.st.current
        if e is None:
            self.laps.setRowCount(0)
            return
        laps = e.main["laps"]
        shown = [x for x in laps if x["valid"] and x["time"]] if self.hide_invalid.isChecked() else laps
        timed = [x for x in laps if x["valid"] and x["time"]]
        fl = min((x["time"] for x in timed), default=None)
        best_sec = [min((x["sectors"][k] for x in timed if x["sectors"][k]), default=None) for k in range(3)]
        base = self.st.lap(*self.st.laps[0]) if self.st.laps else None
        base_vals = (list(base["sectors"]) + [base["time"]]) if base else [None] * 4
        order = {key: i + 1 for i, key in enumerate(self.st.laps)}

        def colour(v, best, ref, timed_lap):
            if not timed_lap or v is None:
                return DIM
            if best is not None and abs(v - best) < 5e-4:
                return PURPLE
            if ref is not None and v < ref - 5e-4:
                return GREEN
            return FG

        self._loading = True
        try:
            self.laps.setRowCount(len(shown))
            for i, x in enumerate(shown):
                ok = bool(x["valid"] and x["time"])
                kind = x["kind"] or ("" if x["valid"] else "invalid")
                self.laps.setItem(i, 0, _item(f"{x['n']}" + (f"  {kind}" if kind else ""), colour=FG if ok else DIM))
                vals = list(x["sectors"]) + [x["time"]]
                bests = best_sec + [fl]
                for k in range(4):
                    v = vals[k]
                    txt = fmt_lap(v) if k == 3 else fnum(v, "{:.3f}")
                    self.laps.setItem(i, k + 1, _item(txt, colour=colour(v, bests[k], base_vals[k], ok)))
                if ok and fl:
                    dl = x["time"] - fl
                    self.laps.setItem(i, 5, _item("FL" if abs(dl) < 5e-4 else f"+{dl:.3f}",
                                                  colour=PURPLE if abs(dl) < 5e-4 else FG))
                else:
                    self.laps.setItem(i, 5, _item("-", colour=DIM))
                pos = order.get((e.id, x["n"]))
                it = QtWidgets.QTableWidgetItem(str(pos) if pos else "")
                it.setFlags(QtCore.Qt.ItemIsUserCheckable | QtCore.Qt.ItemIsEnabled)
                it.setCheckState(QtCore.Qt.Checked if pos else QtCore.Qt.Unchecked)
                it.setData(QtCore.Qt.UserRole, x["n"])
                if pos:
                    it.setForeground(QtGui.QColor(LAP_COLOURS[(pos - 1) % len(LAP_COLOURS)]))
                    f = it.font()
                    f.setBold(True)
                    it.setFont(f)
                self.laps.setItem(i, 6, it)
            _fit(self.laps, 2)
            self._fit_width()
        finally:
            self._loading = False

    def _lap_ticked(self, it):
        e = self.st.current
        if self._loading or e is None or it.column() != 6:
            return
        n = it.data(QtCore.Qt.UserRole)
        self._note("")
        if it.checkState() == QtCore.Qt.Checked:
            if not self.st.add_lap(e.id, n):
                self._note(f"Up to {MAX_LAPS} laps can be compared: untick one first.")
                self._fill_laps()
        else:
            self.st.drop_lap(e.id, n)


# ====================================================================== track map (shared by Laps and Track map)
SHOW_MODES = ([("lines", "Racing lines"), ("fastest", "Quickest lap per mini-sector")]
              + [("ch:" + k, f"Colour by {lab[0].lower() + lab[1:]}") for k, lab in COLOUR_BY])


def _source(entry):
    """LMU's files and the tool's recordings use different map coordinates."""
    return "lmu" if (entry is not None and entry.lmu is not None) else "tool"


def _xy_at(tr, d):
    """Map position at lap distance d, or None where the lap has no position."""
    x = float(np.interp(d, tr["d"], tr["x"]))
    y = float(np.interp(d, tr["d"], tr["y"]))
    return None if (math.isnan(x) or math.isnan(y)) else (x, y)


SECTOR_COL = "#ffd24a"


def _geometry(tr, d):
    """((x, y), left normal, turn sign) at lap distance d: + for a left-hand bend, - for a right."""
    ok = ~(np.isnan(tr["x"]) | np.isnan(tr["y"]))
    if ok.sum() < 3:
        return None
    dv, xv, yv = tr["d"][ok], tr["x"][ok], tr["y"][ok]
    lo, hi = float(dv[0]), float(dv[-1])
    at = lambda q: np.array([np.interp(min(max(q, lo), hi), dv, xv), np.interp(min(max(q, lo), hi), dv, yv)])
    c = at(d)
    t = at(d + 8.0) - at(d - 8.0)
    n = float(np.hypot(*t))
    if n < 1e-6:
        return None
    t = t / n
    a, b = at(d) - at(d - 25.0), at(d + 25.0) - at(d)
    turn = float(a[0] * b[1] - a[1] * b[0])
    return (float(c[0]), float(c[1])), (-float(t[1]), float(t[0])), turn


def _sector_names(sd):
    """[(distance, label)] for the start/finish line and each sector line."""
    return [(0.0, "S/F")] + [(x, f"S{k + 1}") for k, x in enumerate(sd)]


def _fmt_val(v, step=False, unit=""):
    if v is None or math.isnan(v):
        return "-"
    if step:
        return f"{v:.0f}"
    if unit == "%":
        return f"{v:.1f}"
    a = abs(v)
    return f"{v:.2f}" if a < 10 else (f"{v:.1f}" if a < 1000 else f"{v:.0f}")


class MapView(pg.PlotWidget):
    """Equal-scale map of lap paths in metres. Drag to pan, wheel to zoom, click to pick a point."""
    clicked = QtCore.pyqtSignal(float, float)

    def __init__(self):
        super().__init__()
        self.setAspectLocked(True)
        self.hideAxis("left")
        self.hideAxis("bottom")
        self.setMenuEnabled(False)
        self.hideButtons()
        self.scene().sigMouseClicked.connect(self._clicked)

    def _clicked(self, ev):
        if ev.button() != QtCore.Qt.LeftButton:
            return
        pos = ev.scenePos()
        if self.plotItem.sceneBoundingRect().contains(pos):
            p = self.plotItem.vb.mapSceneToView(pos)
            self.clicked.emit(p.x(), p.y())

    def zoom_to(self, xs, ys, margin=40.0):
        xs, ys = np.asarray(xs, float), np.asarray(ys, float)
        ok = ~(np.isnan(xs) | np.isnan(ys))
        if ok.sum() < 2:
            return
        # both ranges in one call: with the aspect locked, setting them one after the other lets the second
        # undo the first and crop a wide track
        self.getViewBox().setRange(xRange=(xs[ok].min() - margin, xs[ok].max() + margin),
                                   yRange=(ys[ok].min() - margin, ys[ok].max() + margin), padding=0)

    def centre_on(self, x, y, half=160.0):
        self.getViewBox().setRange(xRange=(x - half, x + half), yRange=(y - half, y + half), padding=0)


CH_UNIT = {k: unit for _pid, _t, unit, chans, *_r in AN_PLOTS for k, _c in chans}


class ColourScale(QtWidgets.QWidget):
    """The key to a map coloured by a channel: the gradient with its low, middle and high values."""

    def __init__(self):
        super().__init__()
        self.setFixedHeight(40)
        self._cmap, self._lo, self._hi, self._title, self._ends = None, 0.0, 1.0, "", ("", "")

    def set_scale(self, cmap, lo, hi, title, ends=("", ""), fmt="{:.0f}"):
        self._cmap, self._lo, self._hi, self._title, self._ends, self._fmt = cmap, lo, hi, title, ends, fmt
        self.update()

    def paintEvent(self, _ev):
        if self._cmap is None:
            return
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.Antialiasing)
        f = p.font()
        f.setPointSizeF(8.5)
        p.setFont(f)
        fm = QtGui.QFontMetrics(f)
        title_w = fm.horizontalAdvance(self._title) + 16
        x0, x1 = 6 + title_w, self.width() - 12
        if x1 - x0 < 60:
            return
        p.setPen(QtGui.QColor(FG))
        p.drawText(QtCore.QRectF(6, 4, title_w, 14), QtCore.Qt.AlignLeft | QtCore.Qt.AlignVCenter, self._title)
        grad = QtGui.QLinearGradient(x0, 0, x1, 0)
        for pos in np.linspace(0, 1, 11):
            grad.setColorAt(float(pos), self._cmap.map(float(pos), mode="qcolor"))
        p.setPen(QtGui.QPen(QtGui.QColor("#2a313b"), 1))
        p.setBrush(QtGui.QBrush(grad))
        p.drawRoundedRect(QtCore.QRectF(x0, 5, x1 - x0, 12), 3, 3)
        p.setPen(QtGui.QColor(DIM))
        for frac, align in ((0.0, QtCore.Qt.AlignLeft), (0.5, QtCore.Qt.AlignHCenter), (1.0, QtCore.Qt.AlignRight)):
            v = self._lo + frac * (self._hi - self._lo)
            txt = self._fmt.format(v)
            if frac == 0.0 and self._ends[0]:
                txt += "  " + self._ends[0]
            if frac == 1.0 and self._ends[1]:
                txt = self._ends[1] + "  " + txt
            x = x0 + frac * (x1 - x0)
            w = fm.horizontalAdvance(txt) + 4
            left = x if frac == 0.0 else x - w if frac == 1.0 else x - w / 2
            p.drawLine(QtCore.QPointF(x, 17), QtCore.QPointF(x, 21))
            p.drawText(QtCore.QRectF(left, 22, w, 14), align | QtCore.Qt.AlignVCenter, txt)
        p.end()


def _nearest_d(tr, x, y):
    if "x" not in tr:
        return None
    dd = (tr["x"] - x) ** 2 + (tr["y"] - y) ** 2
    if np.all(np.isnan(dd)):
        return None
    i = int(np.nanargmin(dd))
    return float(tr["d"][i]) if dd[i] < 60.0 ** 2 else None


class LapMap(QtWidgets.QWidget):
    """The compared laps on the track map: each lap's racing line, the quickest lap per mini-sector or one
    lap coloured by a channel, and every lap's car where the cursor is."""

    def __init__(self, st: AnalysisState, settings: dict, plain: bool = False):
        super().__init__()
        self.st = st
        self.s = settings
        self.plain = plain                     # Laps tab: only the track and the cars, no controls
        self.s.setdefault("an_map_show", "lines")
        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        row1 = QtWidgets.QHBoxLayout()
        self.show_cb = QtWidgets.QComboBox()
        for k, lab in SHOW_MODES:
            self.show_cb.addItem(lab, k)
        self.show_cb.setCurrentIndex(max(self.show_cb.findData(self.s["an_map_show"]), 0))
        self.show_cb.currentIndexChanged.connect(self._show_changed)
        row1.addWidget(self.show_cb)
        self.lap_cb = QtWidgets.QComboBox()
        self.lap_cb.setToolTip("The lap the channel colours")
        self.lap_cb.setMinimumWidth(170)
        self.lap_cb.currentIndexChanged.connect(self.draw)
        row1.addWidget(self.lap_cb)
        self.seg = QtWidgets.QSpinBox()
        self.seg.setRange(10, 400)
        self.seg.setValue(50)
        self.seg.setSuffix(" m")
        self.seg.setToolTip("Mini-sector length")
        self.seg.valueChanged.connect(self.draw)
        row1.addWidget(self.seg)
        row1.addStretch(1)
        lay.addLayout(row1)
        row2 = QtWidgets.QHBoxLayout()
        self.when = QtWidgets.QComboBox()
        self.when.addItems(["Cars at the same distance", "Cars at the same time"])
        self.when.setToolTip("Same time: where each lap was when the reference lap reached the cursor, "
                             "so the gap shows as track distance")
        self.when.currentIndexChanged.connect(lambda _i: self.set_cursor(self.st.cursor_d))
        row2.addWidget(self.when)
        self.follow = QtWidgets.QCheckBox("Follow")
        self.follow.setToolTip("Keep the map zoomed in on the reference car")
        self.follow.toggled.connect(lambda on: self.set_cursor(self.st.cursor_d) if on else self.whole())
        row2.addWidget(self.follow)
        row2.addStretch(1)
        b = QtWidgets.QPushButton("Whole lap")
        b.clicked.connect(self.whole)
        row2.addWidget(b)
        lay.addLayout(row2)
        if plain:
            for w in (self.show_cb, self.lap_cb, self.seg, self.when, self.follow, b):
                w.hide()
        self.map = MapView()
        self.map.clicked.connect(self._clicked)
        self._labels, self._track_pts = [], np.zeros((0, 2))
        self._relabel = QtCore.QTimer(self)
        self._relabel.setSingleShot(True)
        self._relabel.setInterval(30)
        self._relabel.timeout.connect(self._place_labels)
        self.map.getViewBox().sigRangeChanged.connect(lambda *_a: self._relabel.start())
        lay.addWidget(self.map, 1)
        self.scale = ColourScale()
        self.scale.hide()
        lay.addWidget(self.scale)
        self.info = QtWidgets.QLabel("")
        self.info.setWordWrap(True)
        self.info.setTextFormat(QtCore.Qt.RichText)
        self.info.setStyleSheet(f"color:{DIM};")
        lay.addWidget(self.info)
        self.info.setVisible(not plain)
        self.markers = pg.ScatterPlotItem(pxMode=True)
        self._lt, self._hidden, self._notes = [], [], []
        st.laps_changed.connect(self.reload)
        st.cursor.connect(self.set_cursor)
        st.names_changed.connect(self.draw)
        self.reload()

    # -- drawing
    def reload(self):
        lt = [x for x in self.st.lap_traces() if "x" in x[3]]
        self._hidden = []
        if lt:
            src = _source(self.st.entry(lt[0][1]))
            self._hidden = [x for x in lt if _source(self.st.entry(x[1])) != src]
            lt = [x for x in lt if _source(self.st.entry(x[1])) == src]
        self._lt = lt
        self.lap_cb.blockSignals(True)
        self.lap_cb.clear()
        for col, eid, n, _tr in lt:
            self.lap_cb.addItem(self.st.label(eid, n, True), (eid, n))
        self.lap_cb.blockSignals(False)
        self.draw()
        self.whole()

    def _show_changed(self):
        self.s["an_map_show"] = self.show_cb.currentData()
        self.draw()

    def draw(self):
        self.map.clear()
        self._geo, self._band, self._under = None, None, []
        mode = "track" if self.plain else (self.show_cb.currentData() or "lines")
        self.lap_cb.setVisible(mode.startswith("ch:"))
        self.scale.setVisible(mode.startswith("ch:") and bool(self._lt))
        self.seg.setVisible(mode == "fastest")
        lt = self._lt
        if not lt:
            self._notes = ["Tick laps under Selected on the Laps tab to see them on the map."
                           + (" The laps chosen have no position data." if self.st.laps else "")]
            self.info.setText(self._notes[0])
            return
        ref = lt[0][3]
        e0 = self.st.entry(lt[0][1])
        geo = self._geo = self.st.geometry(e0)
        line = geo if geo is not None else ref     # the track's centre line, else the reference lap's path
        ok = ~(np.isnan(line["x"]) | np.isnan(line["y"]))
        if geo is not None:
            # the real track: filled between its two edges, drawn to scale
            close = lambda v: np.append(v, v[:1])
            c_l = pg.PlotCurveItem(close(geo["lx"]), close(geo["ly"]))
            c_r = pg.PlotCurveItem(close(geo["rx"]), close(geo["ry"]))
            self.map.addItem(pg.FillBetweenItem(c_l, c_r, brush=pg.mkBrush(*self._band_col())))
            edge = pg.mkPen(self._edge_col(), width=1)
            self.map.plot(close(geo["lx"]), close(geo["ly"]), pen=edge)
            self.map.plot(close(geo["rx"]), close(geo["ry"]), pen=edge)
        # zoomed out the band keeps the track visible; with the real edges it shows only when they merge
        self._band = self.map.plot(line["x"][ok], line["y"][ok], pen=pg.mkPen(self._band_col(), width=18))
        self._under = []                       # mini-sector underlay pieces, re-scaled with the track
        notes = []
        if mode == "fastest":
            if len(lt) > 1:
                edges, best = SA.fastest_by_segment([tr for *_x, tr in lt], float(self.seg.value()))
                i0 = 0
                for k in range(1, len(best) + 1):
                    if k == len(best) or best[k] != best[i0]:
                        sel = (line["d"] >= edges[i0]) & (line["d"] <= edges[k])
                        c = QtGui.QColor(lt[best[i0]][0])
                        c.setAlpha(150)
                        self._under.append((self.map.plot(line["x"][sel], line["y"][sel], pen=pg.mkPen(c, width=14),
                                                          connect="finite"), c))
                        i0 = k
                wins = [int((best == j).sum()) for j in range(len(lt))]
                notes.append("Mini-sectors: " + ", ".join(
                    f"<span style='color:{c}'>{self.st.label(eid, n, True)}</span> {w}"
                    for (c, eid, n, _t), w in zip(lt, wins)))
            else:
                notes.append("Add a second lap to compare mini-sectors.")
        chan = None
        if mode.startswith("ch:"):
            pick = self.lap_cb.currentData()
            chan = next((x for x in lt if (x[1], x[2]) == pick), lt[0])
            note = self._colour_by(chan, mode[3:], ref)
            if note:
                notes.append(note)
        for j, (col, eid, n, tr) in reversed(list(enumerate(lt)) if mode != "track" else []):
            if chan is not None and (eid, n) == (chan[1], chan[2]):
                continue
            self.map.plot(tr["x"], tr["y"], pen=pg.mkPen(col, width=2.2 if j == 0 else 1.6), connect="finite")
        self._band_px = 0.0
        self._labels = []
        for d, lab in (_sector_names(self.st.sectors(e0)) if e0 else []):
            g = _geometry(line, d)
            if g is None:
                continue
            col = "#ffffff" if d == 0.0 else SECTOR_COL
            cross = self.map.plot([], [], pen=pg.mkPen(col, width=4))
            t = pg.TextItem(lab, color=col, anchor=(0.5, 0.5))
            self.map.addItem(t)
            self._labels.append({"geo": g, "text": lab, "item": t, "line": cross})
        for d, lab in (self.st.corner_labels(e0, ref) if e0 else []):
            g = _geometry(line, d)
            if g is None:
                continue
            t = pg.TextItem(lab, color="#ffffff", anchor=(0.5, 0.5))
            self.map.addItem(t)
            self._labels.append({"geo": g, "text": lab, "item": t, "line": None})
        self._track_pts = np.column_stack([line["x"][ok], line["y"][ok]])
        self._place_labels()
        self.map.addItem(self.markers)
        if self._hidden:
            notes.append(f"{len(self._hidden)} lap(s) not drawn: LMU's files and the tool's own recordings use "
                         "different map coordinates.")
        self._notes = notes
        self.set_cursor(self.st.cursor_d)

    TRACK_WIDTH_M = 14.0                       # the track drawn at about its real width
    TRACK_MIN_PX = {True: 3.0, False: 6.0}     # thinnest drawn track when zoomed out: plain map, Track map tab

    def _band_col(self):
        return (88, 98, 112) if self.plain else (50, 58, 70)

    def _edge_col(self):
        return (118, 128, 142) if self.plain else (78, 88, 102)

    def _band_half_px(self, mpp):
        """Half the drawn track width in pixels at this zoom. With LMU's track geometry the track is its real
        filled edges, and the band along the centre line only shows once zoomed out so far that the track
        would be thinner than a few pixels. Without it the band is the track, 14 m wide. Either way it never
        goes under a few pixels, and the mini-sector underlay follows the track's width."""
        geo = getattr(self, "_geo", None)
        min_px = self.TRACK_MIN_PX[self.plain]
        if geo is not None:
            real = float(np.median(geo["lw"] + geo["rw"])) / mpp
            px = max(min_px, real)
            half = max(min_px / 2, TG.half_width(geo) / mpp)
            show = bool(real < min_px)
        else:
            px = max(min_px, self.TRACK_WIDTH_M / mpp)
            half, show = px / 2, True
        band = getattr(self, "_band", None)
        if band is not None and (abs(px - getattr(self, "_band_px", 0)) > 0.25 or band.isVisible() != show):
            band.setPen(pg.mkPen(self._band_col(), width=px))
            band.setVisible(show)
            for item, c in getattr(self, "_under", []):
                item.setPen(pg.mkPen(c, width=max(2.0, px * 0.8)))
            self._band_px = px
        return half

    def _place_labels(self):
        """Put every label beside the track, never on it: sector and S/F labels past the end of their line,
        corner numbers on the outside of the corner (inside if that is taken), clear of the track and of
        each other at the current zoom."""
        vb = self.map.getViewBox()
        (x0, x1), (y0, y1) = vb.viewRange()
        mpp = (x1 - x0) / max(vb.width(), 1.0)                    # metres per pixel (aspect locked)
        if not mpp > 0:
            return
        half_px = self._band_half_px(mpp)                          # re-scales the track to this zoom
        if not self._labels or not len(self._track_pts):
            return
        pts = self._track_pts
        vis = ((pts[:, 0] > x0 - 200 * mpp) & (pts[:, 0] < x1 + 200 * mpp))
        pts = pts[vis] if vis.any() else pts
        placed = []                                              # (cx, cy, w, h) in metres
        clear = (half_px + 3.0) * mpp

        def free(cx, cy, w, h):
            if not (x0 + w / 2 < cx < x1 - w / 2 and y0 + h / 2 < cy < y1 - h / 2):
                return False                                     # would be cut off at the map's edge
            dx = np.maximum(np.abs(pts[:, 0] - cx) - w / 2, 0)
            dy = np.maximum(np.abs(pts[:, 1] - cy) - h / 2, 0)
            if len(pts) and float(np.min(dx * dx + dy * dy)) < clear * clear:
                return False
            return all(abs(cx - a) * 2 > w + c + 4 * mpp or abs(cy - b) * 2 > h + e + 4 * mpp
                       for a, b, c, e in placed)

        # sector and S/F labels first, past the end of their line
        for u in [x for x in self._labels if x["line"] is not None]:
            w, h = (len(u["text"]) * 7 + 8) * mpp, 16 * mpp
            (cx, cy), (nx, ny), _turn = u["geo"]
            half = (half_px + 6) * mpp
            u["line"].setData([cx - nx * half, cx + nx * half], [cy - ny * half, cy + ny * half])
            best = None
            for side in (1.0, -1.0):
                for k in (6, 12, 20, 30, 44, 60):
                    r = half_px * mpp + k * mpp + max(abs(nx) * w, abs(ny) * h) / 2
                    pos = (cx + side * nx * r, cy + side * ny * r)
                    if best is None:
                        best = pos
                    if free(pos[0], pos[1], w, h):
                        best = pos
                        break
                else:
                    continue
                break
            u["item"].setPos(*best)
            placed.append((best[0], best[1], w, h))
        # corner numbers one at a time, each as close to its own apex as it fits: the outside of the bend
        # first, then round the apex, then further out. Next to a corner just labelled (a chicane) the
        # side that one took is tried first, so the pair reads together.
        angles = [0, 30, -30, 60, -60, 90, -90, 120, -120, 150, -150, 180]
        prev = None                                         # (apex x, y, direction used)
        for u in [x for x in self._labels if x["line"] is None]:
            w, h = (len(u["text"]) * 7 + 8) * mpp, 16 * mpp
            (cx, cy), (nx, ny), turn = u["geo"]
            side = -1.0 if turn > 0 else 1.0
            ox, oy = side * nx, side * ny                   # towards the outside of the bend
            dirs = []
            if prev is not None and math.hypot(cx - prev[0], cy - prev[1]) / mpp < 50:
                dirs.append(prev[2])
            for a in angles:
                c, s_ = math.cos(math.radians(a)), math.sin(math.radians(a))
                dirs.append((ox * c - oy * s_, ox * s_ + oy * c))
            best = None
            for k in (3, 7, 12, 18, 26, 36, 50, 66):
                for dx, dy in dirs:
                    r = half_px * mpp + k * mpp + (abs(dx) * w + abs(dy) * h) / 2
                    pos = (cx + dx * r, cy + dy * r, (dx, dy))
                    if best is None:
                        best = pos
                    if free(pos[0], pos[1], w, h):
                        best = pos
                        break
                else:
                    continue
                break
            u["item"].setPos(best[0], best[1])
            placed.append((best[0], best[1], w, h))
            prev = (cx, cy, best[2])

    def _colour_by(self, item, key, ref):
        col, eid, n, tr = item
        title = dict(COLOUR_BY).get(key, key)
        if key == "delta":
            vals = SA.delta_trace(tr, ref)
            vals = np.gradient(np.nan_to_num(vals)) / max(tr["d"][1] - tr["d"][0], 1e-6) * 100.0   # s per 100 m
            lo, hi, cmap = -0.05, 0.05, DELTA_MAP
            note = ""
            self.scale.set_scale(cmap, lo, hi, "Time vs reference (s per 100 m)", ("gaining", "losing"), "{:+.2f}")
        elif key in tr:
            vals = tr[key]
            ok = ~np.isnan(vals)
            lo, hi = (float(np.percentile(vals[ok], 2)), float(np.percentile(vals[ok], 98))) if ok.any() else (0, 1)
            if hi - lo < 1e-9:
                hi = lo + 1.0
            cmap = CMAP
            note = ""
            unit = CH_UNIT.get(key, "")
            span = hi - lo
            fmt = "{:.0f}" if span >= 20 else "{:.1f}" if span >= 2 else "{:.2f}"
            self.scale.set_scale(cmap, lo, hi, title + (f" ({unit})" if unit else ""), fmt=fmt)
        else:
            vals, lo, hi, cmap = np.zeros_like(tr["d"]), 0, 1, CMAP
            note = "That channel is not recorded for this lap."
            self.scale.hide()
        norm = np.clip((np.nan_to_num(vals) - lo) / max(hi - lo, 1e-9), 0, 1)
        cols = cmap.map(norm, mode="qcolor")
        ok = ~(np.isnan(tr["x"]) | np.isnan(tr["y"]))
        sc = pg.ScatterPlotItem(tr["x"][ok], tr["y"][ok], size=10, pen=None,
                                brush=[pg.mkBrush(c) for c, o in zip(cols, ok) if o])
        self.map.addItem(sc)
        return note

    # -- cursor
    def set_cursor(self, d):
        lt = self._lt
        if not lt or d is None or not self.isVisible():
            return
        ref = lt[0][3]
        same_time = self.when.currentIndex() == 1
        t_ref = float(np.interp(d, ref["d"], ref["t"])) if same_time else float("nan")
        pts, gaps = [], []
        for j, (col, eid, n, tr) in enumerate(lt):
            dj = d
            if same_time and j > 0:
                ok = ~np.isnan(tr["t"])
                if ok.sum() < 2 or math.isnan(t_ref):
                    continue
                dj = float(np.interp(t_ref, tr["t"][ok], tr["d"][ok]))
                gaps.append(f"<span style='color:{col}'>{self.st.label(eid, n, True)}</span> {dj - d:+.0f} m")
            p = _xy_at(tr, dj)
            if p:
                pts.append((j, col, p))
        pts.sort(key=lambda x: -x[0])                      # the reference car drawn last, on top
        self.markers.setData([p[0] for _j, _c, p in pts], [p[1] for _j, _c, p in pts],
                             brush=[pg.mkBrush(c) for _j, c, _p in pts],
                             size=[(12 if self.plain else 16) if j == 0 else (9 if self.plain else 12)
                                   for j, _c, _p in pts],
                             pen=pg.mkPen("#ffffff", width=1.5))
        if self.follow.isChecked():
            p0 = next((p for j, _c, p in pts if j == 0), None)
            if p0:
                self.map.centre_on(*p0)
        lines = list(self._notes)
        if gaps:
            lines.append("Gap: " + ", ".join(gaps))
        self.info.setText("<br>".join(lines))

    def showEvent(self, ev):
        super().showEvent(ev)
        if self.plain or not self.follow.isChecked():
            QtCore.QTimer.singleShot(0, self.whole)        # fit the lap to the size the map now has
        self.set_cursor(self.st.cursor_d)

    def _clicked(self, x, y):
        if self._lt:
            d = _nearest_d(self._lt[0][3], x, y)
            if d is not None:
                self.st.cursor.emit(d)

    MIN_VIEW_M = 80.0                          # closest zoom: about 80 m across

    def _extent(self):
        """The whole lap with room for labels at the edges: (x0, x1, y0, y1), or None."""
        if not self._lt:
            return None
        x, y = self._lt[0][3]["x"], self._lt[0][3]["y"]
        if np.all(np.isnan(x)) or np.all(np.isnan(y)):
            return None
        span = max(np.nanmax(x) - np.nanmin(x), np.nanmax(y) - np.nanmin(y))
        m = max(60.0, 0.11 * float(span))
        return (float(np.nanmin(x)) - m, float(np.nanmax(x)) + m, float(np.nanmin(y)) - m, float(np.nanmax(y)) + m)

    def _lock_zoom(self):
        """Zoom out no further than the whole lap, in no closer than MIN_VIEW_M, and never pan off the track."""
        ext = self._extent()
        vb = self.map.getViewBox()
        if ext is None or vb.width() < 10 or vb.height() < 10:
            return
        x0, x1, y0, y1 = ext
        aspect = vb.width() / vb.height()
        xr = max(x1 - x0, (y1 - y0) * aspect)               # the whole-lap view at this map's shape
        yr = xr / aspect
        cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
        vb.setLimits(xMin=cx - xr / 2 * 1.001, xMax=cx + xr / 2 * 1.001,
                     yMin=cy - yr / 2 * 1.001, yMax=cy + yr / 2 * 1.001,
                     minXRange=self.MIN_VIEW_M, minYRange=self.MIN_VIEW_M / max(aspect, 1e-3),
                     maxXRange=xr * 1.001, maxYRange=yr * 1.001)

    def resizeEvent(self, ev):
        super().resizeEvent(ev)
        QtCore.QTimer.singleShot(0, self._lock_zoom)

    def whole(self):
        if self._lt:
            if self.follow.isChecked():
                self.follow.blockSignals(True)
                self.follow.setChecked(False)
                self.follow.blockSignals(False)
            ext = self._extent()
            if ext is None:
                return
            self.map.getViewBox().setLimits(xMin=None, xMax=None, yMin=None, yMax=None, minXRange=None,
                                            minYRange=None, maxXRange=None, maxYRange=None)
            x, y = self._lt[0][3]["x"], self._lt[0][3]["y"]
            self.map.zoom_to(x, y, margin=ext[1] - float(np.nanmax(x)))     # room for labels at the edges
            self._lock_zoom()

    def zoom_section(self, a, b, margin=30.0):
        if self._lt:
            ref = self._lt[0][3]
            sel = (ref["d"] >= a) & (ref["d"] <= b)
            self.map.zoom_to(ref["x"][sel], ref["y"][sel], margin=margin)


# ====================================================================== laps tab (overlay)
class LapsTab(QtWidgets.QWidget):
    """Traces of the compared laps against lap distance with a draggable bar across all of them, each lap's
    value at the bar in a box above each trace, and the map beside them with every car where the bar is."""

    def __init__(self, st: AnalysisState, settings):
        super().__init__()
        self.st = st
        self.s = settings
        self.s.setdefault("an_plots", ["speed", "throttle", "brake", "gear", "steer"])
        if "pedals" in self.s["an_plots"]:              # saved before throttle and brake were split
            i = self.s["an_plots"].index("pedals")
            self.s["an_plots"][i:i + 1] = ["throttle", "brake"]
        lay = QtWidgets.QHBoxLayout(self)
        lay.setContentsMargins(4, 4, 4, 4)
        self.ch_btn = QtWidgets.QPushButton("Channels")
        menu, self.actions = channel_menu(self, AN_PLOTS, self.s["an_plots"], self._plots)
        self.ch_btn.setMenu(menu)
        split = QtWidgets.QSplitter(QtCore.Qt.Horizontal)
        left = QtWidgets.QSplitter(QtCore.Qt.Vertical)
        self.selector = LapSelector(st, self.ch_btn)
        left.addWidget(self.selector)
        self.lapmap = LapMap(st, settings, plain=True)
        left.addWidget(self.lapmap)
        left.setSizes([430, 470])
        holder = QtWidgets.QWidget()                # the left column, exactly as wide as the lap table
        hl = QtWidgets.QVBoxLayout(holder)
        hl.setContentsMargins(0, 0, 0, 0)
        hl.addWidget(left)
        self.selector.width_changed.connect(holder.setFixedWidth)
        self.selector._fit_width()
        split.addWidget(holder)
        right = QtWidgets.QWidget()
        rv = QtWidgets.QVBoxLayout(right)
        rv.setContentsMargins(0, 0, 0, 0)
        self.gl = pg.GraphicsLayoutWidget()
        self.gl.installEventFilter(self)
        rv.addWidget(self.gl, 1)
        split.addWidget(right)
        split.setStretchFactor(0, 0)
        split.setStretchFactor(1, 1)
        split.setSizes([520, 1140])
        lay.addWidget(split)
        self.cursors, self.plots, self._rows, self._lt = [], [], [], []
        self.dist_txt = self.strip = None
        self._corner_labels, self._label_items = [], []
        self._quiet = False
        self._L = 1.0
        st.laps_changed.connect(self.redraw)
        st.names_changed.connect(self.redraw)
        st.cursor.connect(self._cursor)
        self.gl.scene().sigMouseClicked.connect(self._clicked)
        self.redraw()

    def _plots(self):
        self.s["an_plots"] = [pid for pid, a in self.actions.items() if a.isChecked()]
        self.redraw()

    def _bar(self):
        line = pg.InfiniteLine(angle=90, movable=True, pen=pg.mkPen("#ffffff", width=1.2),
                               hoverPen=pg.mkPen(AMBER, width=3))
        line.setPos(self.st.cursor_d)
        line.sigPositionChanged.connect(self._dragged)
        self.cursors.append(line)
        return line

    def redraw(self):
        lt = self.st.lap_traces()
        self.gl.clear()
        self.plots, self.cursors, self._rows = [], [], []
        self._lt = lt
        if not lt:
            return
        ref = lt[0][3]
        L = max(tr["d"][-1] for *_x, tr in lt)
        self._L = L
        rows = [("delta", "Delta to reference", "s, + is slower", [("delta", "")], False, None)]
        for pid, title, unit, chans, step, yr, _d in AN_PLOTS:
            if pid in self.s["an_plots"] and any(k in tr for *_x, tr in lt for k, _c in chans):
                rows.append((pid, title, unit, chans, step, yr))
        strip = self.strip = self.gl.addPlot(row=0, col=0)
        strip.setMaximumHeight(38)
        strip.hideAxis("bottom")
        strip.getAxis("left").setStyle(showValues=False)
        strip.getAxis("left").setWidth(46)
        strip.setMouseEnabled(x=True, y=False)
        strip.setMenuEnabled(False)
        strip.hideButtons()
        strip.setYRange(0, 1, padding=0)
        e0 = self.st.entry(lt[0][1])
        corners = self.st.corners(e0, ref) if e0 else []
        self._corner_labels = self.st.corner_labels(e0, ref) if e0 else []
        self._label_items = []
        sectors = self.st.sectors(e0)[:] if e0 else []
        for d in sectors:
            strip.addItem(pg.InfiniteLine(pos=d, angle=90, pen=pg.mkPen(SECTOR_COL, width=2)))
        strip.addItem(self._bar())
        strip.sigXRangeChanged.connect(lambda *_a: QtCore.QTimer.singleShot(0, self._place_labels))
        self.dist_txt = pg.TextItem("", color="#ffffff", anchor=(0, 0.5), fill=pg.mkBrush("#05070a"),
                                    border=pg.mkPen("#7d8794"))
        self.dist_txt.setZValue(20)
        strip.addItem(self.dist_txt)
        for i, (pid, title, unit, chans, step, yr) in enumerate(rows):
            p = self.gl.addPlot(row=i + 1, col=0)
            p.showGrid(x=True, y=True, alpha=0.15)
            p.setMenuEnabled(False)
            p.hideButtons()
            p.setMouseEnabled(x=True, y=False)
            p.getAxis("left").setWidth(46)
            p.getAxis("left").enableAutoSIPrefix(False)
            p.getAxis("bottom").enableAutoSIPrefix(False)
            p.setXLink(strip)
            if yr:
                p.setYRange(*yr)
            p.getAxis("bottom").setStyle(showValues=False)     # one shared distance scale, in its own row
            p.getAxis("bottom").setHeight(4)
            self.gl.ci.layout.setRowStretchFactor(i + 1, 10)      # every trace the same height
            for d, _l in corners:
                p.addItem(pg.InfiniteLine(pos=d, angle=90, pen=pg.mkPen((90, 100, 115, 90), width=1)))
            for d in sectors:
                p.addItem(pg.InfiniteLine(pos=d, angle=90, pen=pg.mkPen(SECTOR_COL, width=1.2,
                                                                         style=QtCore.Qt.DashLine)))
            for j, (col, eid, n, tr) in reversed(list(enumerate(lt))):     # the baseline drawn last, on top
                if pid == "delta":
                    if j == 0:
                        p.addLine(y=0, pen=pg.mkPen("#7d8794", style=QtCore.Qt.DashLine))
                        continue
                    p.plot(tr["d"], SA.delta_trace(tr, ref), pen=pg.mkPen(col, width=2), connect="finite")
                    continue
                for k, _c in chans:
                    if k in tr:
                        style = QtCore.Qt.SolidLine if len(chans) == 1 or _c == chans[0][1] else QtCore.Qt.DashLine
                        p.plot(tr["d"], tr[k], pen=pg.mkPen(col, width=2 if j == 0 else 1.5, style=style),
                               connect="finite")
            p.addItem(self._bar())
            self.plots.append(p)
        for p in [strip] + self.plots:
            p.getViewBox().setLimits(xMin=0, xMax=L, minXRange=40)
            p.setXRange(0, L, padding=0)
        self.gl.ci.layout.setRowStretchFactor(0, 0)
        distance_axis(self.gl, len(rows) + 1, strip, 46)
        self._rows = rows
        self._place_labels()
        self._cursor(self.st.cursor_d)

    def _place_labels(self):
        """Corner labels on the strip in two rows; a label with no room is left out (its line stays)."""
        if self.strip is None:
            return
        for t in self._label_items:
            self.strip.removeItem(t)
        self._label_items = []
        lo, hi = self.strip.getViewBox().viewRange()[0]
        m_per_px = (hi - lo) / max(self.strip.getViewBox().width(), 200)
        right = [-1e18, -1e18]                  # right edge of the last label in each row
        for d, labl in self._corner_labels:
            if not lo <= d <= hi:
                continue
            half = (len(labl) * 7 + 10) / 2 * m_per_px
            row = next((r for r in (0, 1) if d - half > right[r]), None)
            if row is None:
                continue
            right[row] = d + half
            t = pg.TextItem(labl, color="#c9d1da", anchor=(0.5, 0.5))
            t.setPos(d, 0.72 if row == 0 else 0.28)
            self.strip.addItem(t)
            self._label_items.append(t)

    # -- the cursor bar
    def _dragged(self, line):
        if not self._quiet:
            self.st.cursor.emit(float(np.clip(line.value(), 0.0, self._L)))

    def _clicked(self, ev):
        if ev.button() != QtCore.Qt.LeftButton or not self.plots:
            return
        for p in self.plots + [self.strip]:
            if p.sceneBoundingRect().contains(ev.scenePos()):
                d = p.getViewBox().mapSceneToView(ev.scenePos()).x()
                self.st.cursor.emit(float(np.clip(d, 0.0, self._L)))
                return

    def eventFilter(self, obj, ev):
        if obj is self.gl and ev.type() == QtCore.QEvent.Resize:
            QtCore.QTimer.singleShot(0, self._place_labels)
        if obj is self.gl and ev.type() == QtCore.QEvent.KeyPress and ev.key() in (QtCore.Qt.Key_Left,
                                                                                    QtCore.Qt.Key_Right):
            if self._lt:
                step = 20.0 if ev.modifiers() & QtCore.Qt.ShiftModifier else 2.0
                d = self.st.cursor_d + (step if ev.key() == QtCore.Qt.Key_Right else -step)
                self.st.cursor.emit(float(np.clip(d, 0.0, self._L)))
            return True
        return super().eventFilter(obj, ev)

    def _cursor(self, d):
        self._quiet = True
        try:
            for c in self.cursors:
                c.setPos(d)
        finally:
            self._quiet = False
        if not self._lt or not self.isVisible():
            return
        if self.dist_txt is not None:
            self.dist_txt.setText(f"{d:.0f} m")
            self.dist_txt.setPos(d + self._L * 0.004, 0.5)
        for p, (pid, title, unit, chans, step, _yr) in zip(self.plots, self._rows):
            head = f"<span style='color:{DIM}'>{title}" + (f" ({unit})" if unit else "") + "</span>"
            vals = self._values(pid, chans, step, d, unit)
            box = (f"&nbsp;&nbsp;<span style='background-color:#05070a;'>&nbsp;{vals}&nbsp;</span>" if vals else "")
            p.setTitle(head + box, size="9pt", justify="left")

    def _values(self, pid, chans, step, d, unit=""):
        ref = self._lt[0][3]
        parts = []
        for j, (col, eid, n, tr) in enumerate(self._lt):
            if pid == "delta":
                if j == 0:
                    v = "ref"
                else:
                    x = float(np.interp(d, tr["d"], tr["t"]) - np.interp(d, ref["d"], ref["t"]))
                    v = "-" if math.isnan(x) else f"{x:+.3f}"
            else:
                vs = [_fmt_val(float(np.interp(d, tr["d"], tr[k])), step, unit) for k, _c in chans if k in tr]
                if not vs:
                    continue
                v = " / ".join(vs)
            parts.append(f"<span style='color:{col}'>{v}</span>")
        return "&nbsp;&nbsp;&nbsp;".join(parts)

    def showEvent(self, ev):
        super().showEvent(ev)
        self._cursor(self.st.cursor_d)


# ====================================================================== track map tab
class TrackMapTab(QtWidgets.QWidget):
    """The compared laps on the map: racing lines, the quickest lap per mini-sector or a channel, every car
    at the lap distance on the slider (or played through at the reference lap's speed), and corner figures."""

    SPEEDS = [("x0.25", 0.25), ("x0.5", 0.5), ("x1", 1.0), ("x2", 2.0), ("x4", 4.0)]

    def __init__(self, st: AnalysisState, settings: dict):
        super().__init__()
        self.st = st
        lay = QtWidgets.QHBoxLayout(self)
        split = QtWidgets.QSplitter(QtCore.Qt.Horizontal)
        left = QtWidgets.QWidget()
        lv = QtWidgets.QVBoxLayout(left)
        lv.setContentsMargins(0, 0, 0, 0)
        self.lapmap = LapMap(st, settings)
        lv.addWidget(self.lapmap, 1)
        row = QtWidgets.QHBoxLayout()
        self.play = QtWidgets.QPushButton("Play")
        self.play.setCheckable(True)
        self.play.toggled.connect(self._play)
        row.addWidget(self.play)
        self.speed = QtWidgets.QComboBox()
        for lab, _v in self.SPEEDS:
            self.speed.addItem(lab)
        self.speed.setCurrentIndex(2)
        self.speed.setToolTip("Playback speed against the reference lap")
        row.addWidget(self.speed)
        self.slider = QtWidgets.QSlider(QtCore.Qt.Horizontal)
        self.slider.setRange(0, 1000)
        self.slider.valueChanged.connect(self._slid)
        row.addWidget(self.slider, 1)
        self.pos_lab = QtWidgets.QLabel("0 m")
        self.pos_lab.setFixedWidth(64)
        row.addWidget(self.pos_lab)
        lv.addLayout(row)
        split.addWidget(left)
        right = QtWidgets.QWidget()
        rv = QtWidgets.QVBoxLayout(right)
        rv.setContentsMargins(0, 0, 0, 0)
        self.names = QtWidgets.QCheckBox("Corner names")
        self.names.setToolTip("Show corner names beside the turn numbers where the names are known")
        self.names.setChecked(bool(st.s["an_corner_names"]))
        self.names.toggled.connect(st.set_names)
        st.names_changed.connect(lambda: self.names.setChecked(bool(st.s["an_corner_names"])))
        rv.addWidget(self.names)
        self.key = QtWidgets.QLabel("")                # which lap each number in the Lap column is
        self.key.setTextFormat(QtCore.Qt.RichText)
        self.key.setWordWrap(True)
        self.key.setStyleSheet(f"background:#11161c; border:1px solid #2a313b; border-radius:4px; padding:4px 8px;")
        self.key.hide()
        rv.addWidget(self.key)
        self.table = _table(["Corner", "Lap", "Min km/h", "at m", "Brake at m", "Throttle at m", "Time s", "vs ref s"])
        self.table.cellClicked.connect(self._row)
        self.table.setToolTip("Minimum speed and where, braking point (brake over 10 %), throttle pick-up (over 20 % "
                              "after the slowest point) and time through the corner.\nClick a row to zoom the map "
                              "to the corner.")
        rv.addWidget(self.table, 1)
        split.addWidget(right)
        split.setSizes([1080, 580])
        lay.addWidget(split)
        self._quiet = False
        self._rows = []
        self._t_play = 0.0
        self.timer = QtCore.QTimer(self)
        self.timer.setInterval(40)
        self.timer.timeout.connect(self._tick)
        st.laps_changed.connect(self.reload)
        st.names_changed.connect(self._corner_table)
        st.cursor.connect(self._cursor)
        self.reload()

    def reload(self):
        lt = self.st.lap_traces()
        L = int(max(tr["d"][-1] for *_x, tr in lt)) if lt else 1000
        self._quiet = True
        self.slider.setRange(0, L)
        self._quiet = False
        self._corner_table()

    def _slid(self, v):
        if not self._quiet:
            self.st.cursor.emit(float(v))

    def _cursor(self, d):
        self._quiet = True
        self.slider.setValue(int(round(d)))
        self._quiet = False
        self.pos_lab.setText(f"{d:.0f} m")

    def _play(self, on):
        self.play.setText("Pause" if on else "Play")
        lt = self.st.lap_traces()
        if on and lt:
            ref = lt[0][3]
            self._t_play = float(np.interp(self.st.cursor_d, ref["d"], ref["t"]))
            if math.isnan(self._t_play):
                self._t_play = 0.0
            self.timer.start()
        else:
            self.timer.stop()

    def _tick(self):
        lt = self.st.lap_traces()
        if not lt:
            self.play.setChecked(False)
            return
        ref = lt[0][3]
        ok = ~np.isnan(ref["t"])
        t_end = float(ref["t"][ok][-1]) if ok.any() else 0.0
        self._t_play += self.timer.interval() / 1000.0 * self.SPEEDS[self.speed.currentIndex()][1]
        if self._t_play > t_end:
            self._t_play = 0.0
        self.st.cursor.emit(float(np.interp(self._t_play, ref["t"][ok], ref["d"][ok])))

    def hideEvent(self, ev):
        self.play.setChecked(False)
        super().hideEvent(ev)

    def _corner_table(self):
        lt = self.st.lap_traces()
        self._rows = []
        if not lt:
            self.table.setRowCount(0)
            self.key.hide()
            return
        tag = {(eid, n): str(k + 1) for k, (_c, eid, n, _t) in enumerate(lt)}
        self.key.setText("&nbsp;&nbsp;&nbsp;&nbsp;".join(
            f"<span style='color:{col}; font-weight:bold;'>{tag[(eid, n)]}</span>&nbsp;"
            f"<span style='color:{col};'>{self.st.label(eid, n, True)}</span>"
            + (f"<span style='color:{DIM};'>&nbsp;(ref)</span>" if k == 0 else "")
            for k, (col, eid, n, _t) in enumerate(lt)))
        self.key.show()
        e0 = self.st.entry(lt[0][1])
        L = e0.main["L"] if e0 else lt[0][3]["d"][-1]
        cs = self.st.corners(e0, lt[0][3]) if e0 else []
        per = [(col, eid, n, SA.corner_metrics(tr, cs, L)) for col, eid, n, tr in lt]
        rows = []
        for _d, lab in cs:
            ref = next((m for m in per[0][3] if m["corner"] == lab), None)
            for col, eid, n, ms in per:
                m = next((m for m in ms if m["corner"] == lab), None)
                if m is None:
                    continue
                dt = (m["time"] - ref["time"]) if (ref and m["time"] is not None and ref["time"] is not None) else None
                name = self.st.corner_name(e0, lab) if (e0 and self.st.s["an_corner_names"]) else ""
                rows.append((col, m, [turn_number(lab) + (f"  {name}" if name else ""), tag[(eid, n)], fnum(m["min_speed"], "{:.0f}"),
                                      fnum(m["min_at"], "{:.0f}"), fnum(m["brake_at"], "{:.0f}"),
                                      fnum(m["throttle_at"], "{:.0f}"), fnum(m["time"], "{:.3f}"),
                                      fnum(dt, "{:+.3f}") if (eid, n) != (per[0][1], per[0][2]) else "ref"]))
        self.table.setRowCount(len(rows))
        for i, (col, m, vals) in enumerate(rows):
            for j, v in enumerate(vals):
                c = col if j == 1 else FG
                if j == 7 and v not in ("ref", "-"):
                    c = GREEN if v.startswith("-") else RED
                self.table.setItem(i, j, _item(v, colour=c))
        self._rows = rows
        _fit(self.table)

    def _row(self, r, _c):
        if r >= len(self._rows):
            return
        m = self._rows[r][1]
        self.lapmap.follow.setChecked(False)
        self.lapmap.zoom_section(m["start"], m["end"], margin=60)
        self.st.cursor.emit(float(m["min_at"]))


# ====================================================================== setups tab
class SetupsTab(QtWidgets.QWidget):
    """Two sessions' setups side by side, laid out as Plan > Car setup lays them out. Setup A can be any
    session; Setup B lists only sessions at A's circuit, so setups are compared at the same track."""

    def __init__(self, st: AnalysisState, copy_to_plan):
        super().__init__()
        self.st = st
        self.copy_to_plan = copy_to_plan
        self._layout = X.setup_layout(X.TEMPLATE)
        lay = QtWidgets.QVBoxLayout(self)
        top = QtWidgets.QHBoxLayout()
        self.a, self.b = QtWidgets.QComboBox(), QtWidgets.QComboBox()
        self.a.setToolTip("Any session with a setup; its circuit decides what Setup B lists")
        self.b.setToolTip("Sessions at Setup A's circuit")
        for lab, cb in (("Setup A", self.a), ("Setup B", self.b)):
            l = QtWidgets.QLabel(lab)
            l.setStyleSheet("font-weight:bold;")
            top.addWidget(l)
            cb.setMinimumWidth(380)
            cb.setSizeAdjustPolicy(QtWidgets.QComboBox.AdjustToMinimumContentsLengthWithIcon)
            top.addWidget(cb, 1)
        self.a.currentIndexChanged.connect(self._a_changed)
        self.b.currentIndexChanged.connect(self.redraw)
        self.only = QtWidgets.QCheckBox("Only changes")
        self.only.setToolTip("Hide the parameters that are the same in both setups")
        self.only.toggled.connect(self.redraw)
        top.addWidget(self.only)
        b = QtWidgets.QPushButton("Copy A into the planned setups")
        b.clicked.connect(self._copy)
        top.addWidget(b)
        lay.addLayout(top)
        self.head = QtWidgets.QLabel("")
        self.head.setTextFormat(QtCore.Qt.RichText)
        self.head.setWordWrap(True)
        lay.addWidget(self.head)
        self.sheet = SetupSheet(self._layout, headers=("A", "B"))
        lay.addWidget(self.sheet, 1)
        self._es = []
        st.entries_changed.connect(self.reload)
        st.session_changed.connect(self.reload)
        self.reload()

    @staticmethod
    def _shown(e):
        return {k: v["value"] for k, v in e.lmu["setup"].items()}

    def _cells(self, e):
        return lmu_files.setup_to_sheet(e.main["setup"], self._layout, e.main["laps"])

    def reload(self):
        """Setup A: every session with a setup, the session open in ANALYSIS chosen."""
        es = [e for e in self.st.lib.entries if e.lmu and e.lmu.get("setup")]
        self._es = es
        cur = self.st.current
        self.a.blockSignals(True)
        self.a.clear()
        for e in es:
            stt = SA.session_stats(e.main)
            self.a.addItem(f"{e.label()}  best {fmt_lap(stt['best'])}", e.id)
        ia = next((i for i, e in enumerate(es) if cur is not None and e.id == cur.id), 0)
        self.a.setCurrentIndex(ia if es else -1)
        self.a.blockSignals(False)
        self._a_changed()

    def _a_changed(self):
        """Setup B: sessions at A's circuit only; by default the latest earlier one of A's car whose setup
        differs, else the latest earlier one of that car, else the nearest other session there."""
        ea = self.st.entry(self.a.currentData())
        self.b.blockSignals(True)
        self.b.clear()
        if ea is not None:
            track = norm_track(ea.main["track"])
            bs = [e for e in self._es if e is not ea and norm_track(e.main["track"]) == track]
            for e in bs:
                stt = SA.session_stats(e.main)
                self.b.addItem(f"{e.label()}  best {fmt_lap(stt['best'])}", e.id)
            ia = self._es.index(ea)
            later = [e for e in bs if self._es.index(e) > ia]             # entries run newest first
            same = [e for e in later if e.main.get("car") == ea.main.get("car")]
            sa_ = self._shown(ea)
            pick = next((e for e in same if self._shown(e) != sa_), same[0] if same else
                        (later[0] if later else (bs[0] if bs else None)))
            self.b.setCurrentIndex(bs.index(pick) if pick is not None else -1)
        self.b.blockSignals(False)
        self.redraw()

    def redraw(self):
        if not self._es:
            self.sheet.fill({}, {})
            self.head.setText("No sessions with a setup yet: LMU stores the setup in each telemetry file.")
            return
        ea = self.st.entry(self.a.currentData())
        eb = self.st.entry(self.b.currentData())
        if ea is None:
            return
        heads = []
        for lab, e in (("A", ea), ("B", eb)):
            if e is None:
                heads.append(f"<b>{lab}</b>: <span style='color:{DIM}'>no other session at this circuit has a setup</span>")
                continue
            stt = SA.session_stats(e.main)
            trends = [SA.run_stats(e.main, r["run"])["trend"] for r in e.main["runs"]]
            trends = [t for t in trends if t is not None]
            heads.append(f"<b>{lab}</b>: best {fmt_lap(stt['best'])}, average {fmt_lap(stt['avg'])} "
                         f"({stt['clean']} clean laps)" + (f", trend {sum(trends) / len(trends):+.3f} s/lap" if trends else ""))
        changed = self.sheet.fill(self._cells(ea), self._cells(eb) if eb is not None else {}, self.only.isChecked())
        msg = "   |   ".join(heads)
        if eb is not None:
            sa_, sb = ea.lmu["setup"], eb.lmu["setup"]
            raw = sorted(lmu_files.setup_label(k, sa_.get(k) or sb.get(k)) for k in set(sa_) | set(sb)
                         if sa_.get(k, {}).get("value") != sb.get(k, {}).get("value"))
            msg += (f"<br><span style='color:{AMBER if changed else DIM}'>{len(changed)} changes in the sheet"
                    + (f": {', '.join(changed[:10])}" + ("..." if len(changed) > 10 else "") if changed else "")
                    + "</span>")
            other = [r for r in raw if r not in changed]
            if other:
                msg += (f"<span style='color:{DIM}'>   |   also different in LMU's setup: "
                        f"{', '.join(other[:8])}{'...' if len(other) > 8 else ''}</span>")
        self.head.setText(msg)

    def _copy(self):
        e = self.st.entry(self.a.currentData())
        if e is not None and e.lmu:
            msg = self.copy_to_plan(e)
            if msg:
                self.head.setText(msg)


# ====================================================================== race summary tab
class RaceSummaryTab(QtWidgets.QWidget):
    def __init__(self, st: AnalysisState):
        super().__init__()
        self.st = st
        lay = QtWidgets.QVBoxLayout(self)
        top = QtWidgets.QHBoxLayout()
        top.addWidget(QtWidgets.QLabel("Race"))
        self.race = QtWidgets.QComboBox()
        self.race.setMinimumWidth(520)
        self.race.currentIndexChanged.connect(self.redraw)
        top.addWidget(self.race)
        top.addStretch(1)
        lay.addLayout(top)
        self.head = QtWidgets.QLabel("")
        self.head.setWordWrap(True)
        self.head.setTextFormat(QtCore.Qt.RichText)
        lay.addWidget(self.head)
        lay.addWidget(QtWidgets.QLabel("Stints"))
        self.stints = _table(["Stint", "Laps", "Start", "End", "Place at start", "Place at end", "Gained", "Driver",
                              "Average lap"])
        lay.addWidget(self.stints, 1)
        lay.addWidget(QtWidgets.QLabel("Stops"))
        self.stops = _table(["Stop", "Lap", "Pit lane s", "Place a lap later", "Cars around a lap later (gap s)"])
        lay.addWidget(self.stops, 1)
        st.entries_changed.connect(self.reload)
        st.session_changed.connect(self.reload)
        self.reload()

    def reload(self):
        es = [e for e in self.st.lib.entries if e.main["type"] == "R"
              and any(x["time"] for x in e.main["laps"])]
        self._es = es
        cur = self.st.current
        self.race.blockSignals(True)
        self.race.clear()
        for e in es:
            self.race.addItem(e.label() + f"  [{e.sources()}]", e.id)
        if cur is not None:
            i = self.race.findData(cur.id)
            if i >= 0:
                self.race.setCurrentIndex(i)
        self.race.blockSignals(False)
        self.redraw()

    def redraw(self):
        e = self.st.entry(self.race.currentData()) if self.race.count() else None
        self.stints.setRowCount(0)
        self.stops.setRowCount(0)
        if e is None:
            self.head.setText("No races in the library yet.")
            return
        m = e.main
        clean = SA.clean_laps(m["laps"])
        lap_t = sum(x["time"] for x in clean) / len(clean) if clean else None
        if e.rec and e.rec.get("has_field"):
            meta, drivers, field, cross = recorder.field_rows(e.rec["path"])
            car_id = int(float(meta.get("car_id", -1)))
            rs = SA.race_summary(meta, drivers, field, cross, car_id)
            nm = rs["names"].get(car_id, {})
            self.head.setText(f"<b>#{nm.get('number', '?')} {nm.get('team', '')}</b> ({rs.get('klass', '')}): "
                              f"{len(rs['stops'])} stops, from the tool's field recording. Gaps are in seconds at "
                              f"the average clean lap ({fmt_lap(lap_t)}).")
            own = e.rec["laps"]
            self.stints.setRowCount(len(rs["stints"]))
            for i, s in enumerate(rs["stints"]):
                laps = [x for x in own if s["start_et"] <= x["t1"] <= s["end_et"] + 1]
                drv = laps[0]["driver"] if laps else ""
                ok = [x["time"] for x in laps if x["valid"]]
                vals = [str(s["stint"]), str(s["laps"]), _hms(s["start_et"]), _hms(s["end_et"]), f"P{s['place_start']}",
                        f"P{s['place_end']}", f"{s['gained']:+d}", drv, fmt_lap(sum(ok) / len(ok) if ok else None)]
                for j, v in enumerate(vals):
                    self.stints.setItem(i, j, _item(v, colour=(GREEN if s["gained"] > 0 else RED if s["gained"] < 0 else FG)
                                                    if j == 6 else FG))
            self.stops.setRowCount(len(rs["stops"]))
            for i, s in enumerate(rs["stops"]):
                around = ", ".join(f"#{a['car']} {a['gap_laps'] * lap_t:+.1f}" if lap_t else f"#{a['car']} {a['gap_laps']:+.3f} laps"
                                   for a in s.get("around", []))
                vals = [str(i + 1), str(s["lap"]), f"{s['lane_s']:.1f}",
                        f"P{s['place_after']}" if s.get("place_after") else "-", around]
                for j, v in enumerate(vals):
                    self.stops.setItem(i, j, _item(v))
        else:
            self.head.setText("Only LMU's file for this race (no tool recording of the field), so stints and "
                              "stops are your own car's: places and gaps need the tool running during the race.")
            self.stints.setRowCount(len(m["runs"]))
            for i, r in enumerate(m["runs"]):
                laps = [x for x in m["laps"] if x["run"] == r["run"]]
                ok = [x["time"] for x in laps if x["valid"]]
                vals = [str(i + 1), str(len(laps)), _hms(laps[0]["t0"]), _hms(laps[-1]["t1"]), "-", "-", "-",
                        laps[0]["driver"], fmt_lap(sum(ok) / len(ok) if ok else None)]
                for j, v in enumerate(vals):
                    self.stints.setItem(i, j, _item(v))
            ins = [x for x in m["laps"] if "IN" in x["kind"]]
            self.stops.setRowCount(len(ins))
            for i, x in enumerate(ins):
                for j, v in enumerate([str(i + 1), str(x["n"]), "-", "-", ""]):
                    self.stops.setItem(i, j, _item(v))
        _fit(self.stints)
        _fit(self.stops)


def _hms(t):
    t = max(0, int(t or 0))
    return f"{t // 3600}:{t % 3600 // 60:02d}:{t % 60:02d}"


# ====================================================================== results files
RX_KIND_COL = LT.EVENT_COL                 # the same colours as LIVE race control
RX_KIND_NAME = {"limits": "Track limits", "penalty": "Penalty", "served": "Penalty served", "contact": "Contact",
                "damage": "Damage", "driver_change": "Driver change", "chat": "Chat"}


def _pct(v, dp=1):
    return "-" if v is None else f"{v * 100:.{dp}f}"


class ResultsTab(QtWidgets.QWidget):
    """LMU's results files: every car's laps with fuel, VE and tyre wear, stints, and the session's events
    (track limits, penalties, contact, damage, driver changes) that shared memory never shows."""

    def __init__(self, st: AnalysisState):
        super().__init__()
        self.st = st
        self._files: List[str] = []
        self._r = None
        lay = QtWidgets.QVBoxLayout(self)
        top = QtWidgets.QHBoxLayout()
        top.addWidget(QtWidgets.QLabel("Session"))
        self.pick = QtWidgets.QComboBox()
        self.pick.setMinimumWidth(460)
        self.pick.currentIndexChanged.connect(self._load)
        top.addWidget(self.pick)
        top.addWidget(QtWidgets.QLabel("Class"))
        self.klass = QtWidgets.QComboBox()
        self.klass.currentIndexChanged.connect(self.redraw)
        top.addWidget(self.klass)
        self.only_race = QtWidgets.QCheckBox("Races only")
        self.only_race.setChecked(True)
        self.only_race.toggled.connect(self.reload)
        top.addWidget(self.only_race)
        rb = QtWidgets.QPushButton("Rescan")
        rb.clicked.connect(self.reload)
        top.addWidget(rb)
        top.addStretch(1)
        lay.addLayout(top)
        self.head = QtWidgets.QLabel("")
        self.head.setWordWrap(True)
        self.head.setTextFormat(QtCore.Qt.RichText)
        lay.addWidget(self.head)
        self.tabs = QtWidgets.QTabWidget()
        lay.addWidget(self.tabs, 1)
        self.cls = _table(["Pos", "Class", "#", "Team", "Drivers", "Car", "Laps", "Best", "Stops", "Status"])
        self.tabs.addTab(self.cls, "Classification")
        self.stints = _table(["#", "Team", "Stint", "Laps", "From", "To", "Ended", "Average lap", "Fuel/lap %",
                              "VE/lap %", "Wear/lap % FL", "FR", "RL", "RR", "Tyres"])
        self.tabs.addTab(self.stints, "Stints and energy")
        ev = QtWidgets.QWidget()
        el = QtWidgets.QVBoxLayout(ev)
        el.setContentsMargins(0, 0, 0, 0)
        row = QtWidgets.QHBoxLayout()
        self.kinds = {}
        for k, name in RX_KIND_NAME.items():
            cb = QtWidgets.QCheckBox(name)
            cb.setChecked(k != "chat")
            cb.setStyleSheet(f"color:{RX_KIND_COL[k]};")
            cb.toggled.connect(self._draw_events)
            row.addWidget(cb)
            self.kinds[k] = cb
        self.nfa = QtWidgets.QCheckBox("Hide track limits with no action")
        self.nfa.setChecked(True)
        self.nfa.toggled.connect(self._draw_events)
        row.addWidget(self.nfa)
        self.only_class = QtWidgets.QCheckBox("Only the class picked")
        self.only_class.setChecked(True)
        self.only_class.toggled.connect(self._draw_events)
        row.addWidget(self.only_class)
        row.addStretch(1)
        el.addLayout(row)
        self.events = _table(["Time", "Event", "Driver", "Detail"])
        self.events.horizontalHeader().setStretchLastSection(True)
        el.addWidget(self.events, 1)
        self.tabs.addTab(ev, "Race control")
        self.rates = _table(["Class", "Fuel/lap %", "VE/lap %", "Runs out first", "Laps on a full tank",
                             "Stint seen here", "Wear/lap % FL", "FR", "RL", "RR", "Lap here", "Laps of data"])
        self.tabs.addTab(self.rates, "Class rates")
        st.entries_changed.connect(self.reload)
        self.reload()

    def folder(self):
        return RX.folder_from_telemetry(self.st.lib.lmu_dir)

    def reload(self):
        cur = self.pick.currentData()
        fs = RX.files(self.folder())
        if self.only_race.isChecked():
            fs = [f for f in fs if re.search(r"R\d+\.xml$", f)]
        self._files = fs
        self.pick.blockSignals(True)
        self.pick.clear()
        for f in fs:
            r = RX.load(f)
            if r is None:
                continue
            classes = sorted({e.klass for e in r.entries})
            self.pick.addItem(f"{r.type_name} {r.start}  {r.course or r.venue}  ({len(r.entries)} cars: "
                              f"{', '.join(classes)})", f)
        i = self.pick.findData(cur) if cur else -1
        self.pick.setCurrentIndex(max(i, 0))
        self.pick.blockSignals(False)
        self._load()

    def _load(self):
        f = self.pick.currentData()
        self._r = RX.load(f) if f else None
        r = self._r
        self.klass.blockSignals(True)
        keep = self.klass.currentText()
        self.klass.clear()
        if r is not None:
            mine = next((e.klass for e in r.entries if self._mine(e)), None)
            classes = sorted({e.klass for e in r.entries})
            self.klass.addItems(classes + ["All"])
            j = self.klass.findText(keep if keep in classes + ["All"] else (mine or "All"))
            self.klass.setCurrentIndex(max(j, 0))
        self.klass.blockSignals(False)
        self.redraw()

    def _mine(self, e) -> bool:
        """A car one of your drivers drove. Online every human is marked isPlayer, so names from your own
        LMU sessions in the library are used, and isPlayer only in an offline session."""
        if self._r is not None and not self._r.multiplayer:
            return e.is_player
        names = {x.main.get("driver", "") for x in self.st.lib.entries} - {""}
        return bool(names & ({e.driver} | set(e.drivers)))

    def _entries(self):
        r, k = self._r, self.klass.currentText()
        if r is None:
            return []
        es = [e for e in r.entries if k == "All" or e.klass == k]
        return sorted(es, key=lambda e: (e.class_position if k != "All" else e.position) or 999)

    def redraw(self):
        r = self._r
        for t in (self.cls, self.stints, self.events, self.rates):
            t.setRowCount(0)
        if r is None:
            self.head.setText(f"No results files in {self.folder()}. LMU writes one at the end of every session.")
            return
        has_fuel = any(lp.fuel is not None for e in r.entries for lp in e.laps)
        self.head.setText(
            f"<b>{r.course or r.venue}</b> {r.type_name}, {r.start}, {r.track_len:.0f} m, "
            f"{'online' if r.multiplayer else 'offline'}, fuel x{r.fuel_mult:g}, tyres x{r.tyre_mult:g}. "
            + ("" if has_fuel else "<span style='color:#f5a524'>This file has no fuel, VE or tyre data "
                                   "(LMU leaves it out of some sessions).</span>"))
        es = self._entries()
        k = self.klass.currentText()
        self.cls.setRowCount(len(es))
        for i, e in enumerate(es):
            drivers = ", ".join(e.drivers) if e.drivers else e.driver
            vals = [str(e.class_position if k != "All" else e.position), e.klass, e.number, e.team, drivers, e.car,
                    str(sum(1 for lp in e.laps if lp.time)), fmt_lap(e.best_lap), str(e.pitstops), e.finish_status]
            col = "#ffd60a" if self._mine(e) else FG
            for j, v in enumerate(vals):
                self.cls.setItem(i, j, _item(v, colour=col))
        _fit(self.cls)
        rows = []
        for e in es:
            byn = {lp.num: lp for lp in e.laps}
            for n, s in enumerate(e.stints(), 1):
                laps = [byn[x] for x in range(s["first"], s["last"] + 1) if x in byn]
                runs = [run for run in RX._runs(RX.Entry(**{**e.__dict__, "laps": laps}))]
                fuel = RX._wmedian([v for v in (RX._rate(run, lambda l: l.fuel) for run in runs) if v])
                ve = RX._wmedian([v for v in (RX._rate(run, lambda l: l.ve) for run in runs) if v])
                wear = [RX._wmedian([v for v in (RX._rate(run, lambda l, i=i: l.wear[i] if l.wear else None)
                                                 for run in runs) if v]) for i in range(4)]
                times = [lp.time for lp in laps if lp.time and not lp.pit]
                tyres = sorted({lp.compound_f for lp in laps if lp.compound_f} | {lp.compound_r for lp in laps if lp.compound_r})
                rows.append((e, [e.number, e.team, str(n), str(s["laps"]), str(s["first"]), str(s["last"]),
                                 "refuel" if s["ended_by_stop"] else "end", fmt_lap(RX._clean_median(times)),
                                 _pct(fuel, 2), _pct(ve, 2)] + [_pct(w, 2) for w in wear] + ["/".join(tyres)]))
        self.stints.setRowCount(len(rows))
        for i, (e, vals) in enumerate(rows):
            col = "#ffd60a" if self._mine(e) else FG
            for j, v in enumerate(vals):
                self.stints.setItem(i, j, _item(v, colour=col))
        _fit(self.stints)
        self._draw_events()
        pri = RX.class_priors([RX.load(f) for f in RX.files(self.folder())[:120]], r.course or r.venue,
                              r.track_len)
        ks = sorted(pri)
        self.rates.setRowCount(len(ks))
        for i, kk in enumerate(ks):
            p, pl = pri[kk], RX.per_lap(pri[kk], r.track_len)
            vals = [kk, _pct(pl["fuel"], 2), _pct(pl["ve"], 2), pl["limited_by"] or "-",
                    "-" if pl["tank_laps"] is None else str(pl["tank_laps"]),
                    "-" if not p["stint_laps"] else f"{p['stint_laps']:g} ({p['n_stints']})"]
            vals += [_pct(w, 2) for w in pl["wear"]] + [fmt_lap(p["lap_time"]), f"{p['laps_here']} here, {p['laps']} all"]
            for j, v in enumerate(vals):
                self.rates.setItem(i, j, _item(v))
        _fit(self.rates)

    def _draw_events(self):
        r = self._r
        self.events.setRowCount(0)
        if r is None:
            return
        names = None
        if self.only_class.isChecked() and self.klass.currentText() != "All":
            names = set()
            for e in self._entries():
                names |= {e.driver, *e.drivers}
        seen, rows = set(), []
        for ev in r.events:
            cb = self.kinds.get(ev.kind)
            if cb is None or not cb.isChecked():
                continue
            if ev.kind == "limits" and self.nfa.isChecked() and ev.text.strip().lower() == "no further action":
                continue
            if names is not None and ev.kind != "chat" and ev.driver not in names and ev.other not in names:
                continue
            key = (round(ev.et, 1), ev.kind, ev.driver, ev.text)
            if key in seen:                   # the file repeats some entries
                continue
            seen.add(key)
            if ev.kind == "contact":
                det = f"with {ev.other}" + (f", impact {ev.value:.0f}" if ev.value is not None else "")
            elif ev.kind == "limits":
                d = ev.detail
                det = f"{ev.text}: lap {d.get('lap')}, points {d.get('points'):g}" if d.get("points") is not None else ev.text
            elif ev.kind == "penalty" and ev.detail:
                d = ev.detail
                det = f"{d.get('penalty', '')} for {d.get('reason', '')}" + (f", {ev.value:g} s" if ev.value else "")
            else:
                det = ev.text
            rows.append((ev, [_hms(ev.et), RX_KIND_NAME.get(ev.kind, ev.kind), ev.driver, det]))
        self.events.setRowCount(len(rows))
        for i, (ev, vals) in enumerate(rows):
            for j, v in enumerate(vals):
                self.events.setItem(i, j, _item(v, colour=RX_KIND_COL.get(ev.kind, FG) if j == 1 else FG))
        _fit(self.events)


# ====================================================================== the workspace
class AnalysisWorkspace(QtWidgets.QTabWidget):
    def __init__(self, root, library: Library, settings: dict, set_lmu_dir, send_reference, copy_setup):
        super().__init__()
        self.st = AnalysisState(root, library, settings)
        self.sessions = SessionsTab(self.st, set_lmu_dir)
        self.stints = StintsTab(self.st, send_reference)
        self.laps = LapsTab(self.st, settings)
        self.map = TrackMapTab(self.st, settings)
        self.setups = SetupsTab(self.st, copy_setup)
        self.race = RaceSummaryTab(self.st)
        self.results = ResultsTab(self.st)
        for w, name in ((self.sessions, "Sessions"), (self.stints, "Stints"), (self.laps, "Laps"),
                        (self.map, "Track map"), (self.setups, "Setups"),
                        (self.race, "Race summary"), (self.results, "Results")):
            self.addTab(w, name)
        self.setTabToolTip(self.indexOf(self.laps), "Drag the white bar on the traces, click a trace or the map to "
                           "move it, or use the arrow keys (Shift: 20 m steps). Yellow dashed lines are the sectors.")
