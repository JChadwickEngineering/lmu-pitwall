"""LIVE workspace views beside the telemetry page: the live track map (shown with or instead of the pit
wall ring), the timing screen and race control."""
import math
from typing import Callable, Optional

from pyqtgraph.Qt import QtCore, QtGui, QtWidgets

from pitwall.live import live_timing as LT
from pitwall.live.pit_analysis import retired
from pitwall.live.ring import GHOST, YELLOW, draw_flags

BG, PANEL, FG, DIM = "#0b0e12", "#171c23", "#e8edf2", "#7d8794"
STATE_COL = {LT.PURPLE: "#c77dff", LT.GREEN: "#3ddc84", LT.NORMAL: FG, LT.OLD: "#6b7580", LT.INVALID: "#ff6b6b"}
KIND_COL = LT.EVENT_COL
TRACK_W_M = 14.0                       # the outline drawn at about a real track's width


def fmt_et(t: float) -> str:
    t = max(0.0, t)
    return f"{int(t // 3600)}:{int(t % 3600 // 60):02d}:{int(t % 60):02d}"


# ====================================================================== live track map
class LiveMap(QtWidgets.QWidget):
    """The circuit as the field has drawn it (track.TrackModel's outline from every car's world position) with
    every car at its live position, the start/finish and sector lines, corner numbers, pit entry and exit,
    and the same rejoin ghost, traffic window and Last Call point as the ring."""

    def __init__(self):
        super().__init__()
        self.setMinimumSize(420, 420)
        self.setMouseTracking(True)
        self.st = None
        self._pts = []

    def set_state(self, **kw):
        self.st = kw or None
        self.update()

    def mouseMoveEvent(self, e):
        p = e.pos()
        best, bd = None, 12.0
        for q, tip in self._pts:
            d = math.hypot(q.x() - p.x(), q.y() - p.y())
            if d < bd:
                best, bd = tip, d
        if best:
            QtWidgets.QToolTip.showText(e.globalPos(), best, self)
        else:
            QtWidgets.QToolTip.hideText()

    def paintEvent(self, _):
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.Antialiasing)
        w, h = self.width(), self.height()
        p.fillRect(0, 0, w, h, QtGui.QColor(BG))
        self._pts = []
        st = self.st
        ox = st.get("outline_x") if st else None
        if st is None or ox is None or not len(ox):
            p.setPen(QtGui.QColor(DIM))
            cov = st.get("coverage", 0.0) if st else 0.0
            p.drawText(self.rect(), QtCore.Qt.AlignCenter | QtCore.Qt.TextWordWrap,
                       f"Learning the track outline from the field: {cov * 100:.0f} %\n"
                       "The map appears once most of the lap has been seen.")
            return
        zs = st.get("z_sign", 1)                        # -1 when the track model found world z pointing down
        oz = [z * zs for z in st["outline_z"]]
        L = st["L"]
        n = len(ox)
        # world x right, world z up (left-handed world, y up), unless the track model found otherwise
        x0, x1, z0, z1 = min(ox), max(ox), min(oz), max(oz)
        m = 46.0
        sc = min((w - 2 * m) / max(x1 - x0, 1.0), (h - 2 * m) / max(z1 - z0, 1.0))
        cxw, czw = (x0 + x1) / 2, (z0 + z1) / 2

        def to(x, z):
            return QtCore.QPointF(w / 2 + (x - cxw) * sc, h / 2 - (z - czw) * sc)

        def at(d):
            """Screen point, unit tangent and outward side (+1 left of travel is outside) at lap distance d."""
            f = (d % L) / L * n
            i = int(f) % n
            j = (i + 1) % n
            t = f - int(f)
            x = ox[i] + (ox[j] - ox[i]) * t
            z = oz[i] + (oz[j] - oz[i]) * t
            k = max(1, n // 200)
            ax, az = ox[(i - k) % n], oz[(i - k) % n]
            bx, bz = ox[(i + k) % n], oz[(i + k) % n]
            tx, tz = bx - ax, bz - az
            nn = math.hypot(tx, tz) or 1.0
            tx, tz = tx / nn, tz / nn
            # bend direction: cross product of the two halves (+ = left-hand bend)
            turn = (x - ax) * (bz - z) - (z - az) * (bx - x)
            return to(x, z), (tx, -tz), (-1.0 if turn > 0 else 1.0)

        def normal_pt(q, tvec, dist_px, side):
            nx, ny = tvec[1], -tvec[0]                  # left of travel on screen (y down)
            return QtCore.QPointF(q.x() + nx * dist_px * side, q.y() + ny * dist_px * side)

        band = max(4.0, TRACK_W_M * sc)
        path = QtGui.QPainterPath(to(ox[0], oz[0]))
        for i in range(1, n):
            path.lineTo(to(ox[i], oz[i]))
        path.closeSubpath()
        p.setBrush(QtCore.Qt.NoBrush)
        p.setPen(QtGui.QPen(QtGui.QColor("#39424e"), band, QtCore.Qt.SolidLine, QtCore.Qt.RoundCap,
                            QtCore.Qt.RoundJoin))
        p.drawPath(path)
        font = p.font()

        def text(pos, s, col=FG, size=9, bold=False, fill=None, box=None):
            f = QtGui.QFont(font)
            f.setPointSize(size)
            f.setBold(bold)
            p.setFont(f)
            fm = QtGui.QFontMetrics(f)
            tw, th = fm.horizontalAdvance(s) + 8, fm.height() + 2
            r = QtCore.QRectF(pos.x() - tw / 2, pos.y() - th / 2, tw, th)
            if fill or box:
                p.setPen(QtGui.QPen(QtGui.QColor(box or fill), 1.5))
                p.setBrush(QtGui.QColor(fill) if fill else QtCore.Qt.NoBrush)
                p.drawRoundedRect(r, 3, 3)
            p.setPen(QtGui.QColor(col))
            p.drawText(r, QtCore.Qt.AlignCenter, s)
            return r

        def cross(d, col, width=3, extra=7):
            q, tv, _s = at(d)
            half = band / 2 + extra
            p.setPen(QtGui.QPen(QtGui.QColor(col), width))
            p.drawLine(normal_pt(q, tv, half, 1), normal_pt(q, tv, half, -1))
            return q, tv

        # rejoin traffic window: the stretch of track the window covers, around the ghost
        rj, t_ref = st.get("rj"), st.get("t_ref") or 0.0
        if rj is not None and t_ref > 0:
            g = rj.ghost_dist
            wd = st.get("window", 10.0) / t_ref * L
            seg = QtGui.QPainterPath()
            steps = 40
            for k in range(steps + 1):
                q, _tv, _sd = at(g - wd + 2 * wd * k / steps)
                seg.moveTo(q) if k == 0 else seg.lineTo(q)
            p.setPen(QtGui.QPen(QtGui.QColor(255, 79, 216, 80), band + 10, QtCore.Qt.SolidLine, QtCore.Qt.FlatCap))
            p.drawPath(seg)
        # sectors under a yellow flag, and the car in trouble
        ends = [0.0] + [d for d, _ in st.get("sectors", [])] + [L]
        yellows = [f for f in st.get("flags") or [] if f.yellow]
        for f in yellows:
            if len(ends) != 4:
                break                                   # sector lines not learned yet
            d0, d1 = ends[f.sector - 1], ends[f.sector]
            seg = QtGui.QPainterPath()
            steps = max(2, int((d1 - d0) / L * n))
            for k in range(steps + 1):
                q, _tv, _sd = at(d0 + (d1 - d0) * k / steps)
                seg.moveTo(q) if k == 0 else seg.lineTo(q)
            p.setBrush(QtCore.Qt.NoBrush)
            p.setPen(QtGui.QPen(QtGui.QColor(YELLOW), band, QtCore.Qt.SolidLine, QtCore.Qt.FlatCap,
                                QtCore.Qt.RoundJoin))
            p.drawPath(seg)
        # start/finish, sectors, pit entry and exit, last call
        q, tv = cross(0.0, "#ffffff", 3)
        text(normal_pt(q, tv, band / 2 + 22, 1), "S/F", "#ffffff", 8, True)
        for d, lab in st.get("sectors", []):
            q, tv = cross(d, "#4cc2ff", 3)
            text(normal_pt(q, tv, band / 2 + 20, 1), lab, "#4cc2ff", 8, True)
        if st.get("pit_entry") is not None:
            cross(st["pit_entry"], "#f5a524", 2, 3)
        if st.get("pit_exit") is not None:
            cross(st["pit_exit"], "#30a46c", 2, 3)
        if st.get("last_call") is not None:
            q, tv = cross(st["last_call"], "#e5484d", 3, 10)
            text(normal_pt(q, tv, band / 2 + 26, -1), "LAST CALL", "#e5484d", 8, True)
        # corner numbers on the outside of each bend
        for d, lab in st.get("corners", []):
            q, tv, side = at(d)
            text(normal_pt(q, tv, band / 2 + 13, side), lab.lstrip("Tt"), "#c9d1da", 8)
        # the rejoin ghost
        if rj is not None:
            q, _tv, _s = at(rj.ghost_dist)
            p.setPen(QtGui.QPen(QtGui.QColor(GHOST), 2.5))
            p.setBrush(QtCore.Qt.NoBrush)
            p.drawEllipse(q, 9, 9)
            text(QtCore.QPointF(q.x(), q.y() - 20), "REJOIN", GHOST, 8, True)
        for f in yellows:
            if f.car is not None:
                p.setBrush(QtCore.Qt.NoBrush)
                for col, wd in ((BG, 6), (YELLOW, 3)):
                    p.setPen(QtGui.QPen(QtGui.QColor(col), wd))
                    p.drawEllipse(to(f.car.pos[0], f.car.pos[1] * zs), 11, 11)
        # cars: the visible set as on the ring, the engineered car last (on top)
        me = st.get("me")
        colour: Callable = st["colour"]
        team_ids = st.get("team_ids", set())
        cars = [c for c in st["cars"]
                if st.get("all_classes") or me is None or c.klass == me.klass or c.id in team_ids]
        cars.sort(key=lambda c: (me is not None and c.id == me.id, c.id in team_ids))
        for c in cars:
            if retired(c) and not (me is not None and c.id == me.id):
                continue
            q = to(c.pos[0], c.pos[1] * zs)
            mine = me is not None and c.id == me.id
            r = 13.0 if mine else (6.5 if c.id in team_ids else 5.5)
            if mine:                                    # dark casing, then white inside a yellow ring
                p.setPen(QtGui.QPen(QtGui.QColor("#0b0e12"), 8))
                p.drawEllipse(q, r, r)
            p.setPen(QtGui.QPen(QtGui.QColor(YELLOW if mine else ("#ffffff" if c.id in team_ids else BG)),
                                4.5 if mine else 1.5))
            p.setBrush(QtGui.QColor("#ffffff" if mine else colour(c.klass)))
            p.drawEllipse(q, r, r)
            if mine:
                text(q, c.short, "#0b0e12", 7, True)
                text(QtCore.QPointF(q.x() + r + 28, q.y() - r - 8), "YOU", "#0b0e12", 10, True, fill=YELLOW)
            elif c.id in team_ids or me is None or c.klass == me.klass:
                text(QtCore.QPointF(q.x() + r + 11, q.y() - r - 4), c.short,
                     "#ffffff" if c.id in team_ids else "#c9d1da", 8)
            tip = f"{c.label} {c.driver} ({c.klass})\n{c.team}  P{c.place}"
            if c.in_lane:
                tip += "\nin the pit lane"
            self._pts.append((q, tip))
        if st.get("flag_boxes", True):
            draw_flags(p, st.get("flags"), me, L, st.get("t_ref") or 0.0)


# ====================================================================== timing screen
class TimingTab(QtWidgets.QWidget):
    """A timing screen per class: positions, gaps and the sector times as they come in."""
    COLS = ["Pos", "No", "Team", "Driver", "Laps", "Gap", "Int", "Last lap", "Best lap", "S1", "S2", "S3",
            "Pits", "Pen", ""]

    def __init__(self, colour: Callable):
        super().__init__()
        self.colour = colour
        self._race = True                        # columns laid out for a race
        lay = QtWidgets.QVBoxLayout(self)
        top = QtWidgets.QHBoxLayout()
        top.addWidget(QtWidgets.QLabel("Class"))
        self.klass = QtWidgets.QComboBox()
        self.klass.addItem("My class", "__mine__")
        self.klass.addItem("All classes", None)
        self.klass.setMinimumWidth(150)
        top.addWidget(self.klass)
        self.flags = FlagStrip()
        top.addWidget(self.flags)
        top.addStretch(1)
        lay.addLayout(top)
        self.table = QtWidgets.QTableWidget(0, len(self.COLS))
        self.table.setHorizontalHeaderLabels(self.COLS)
        self.table.verticalHeader().hide()
        self.table.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
        self.table.setSelectionMode(QtWidgets.QAbstractItemView.NoSelection)
        self.table.setShowGrid(False)
        self.table.setStyleSheet("QTableWidget { font-family: Consolas, monospace; font-size: 14px; }"
                                 "QTableWidget::item { padding: 2px 6px; }")
        hh = self.table.horizontalHeader()
        hh.setSectionResizeMode(QtWidgets.QHeaderView.ResizeToContents)
        hh.setStretchLastSection(True)           # spare width after the status column, not inside the table
        lay.addWidget(self.table, 1)
        self.table.setToolTip("Purple: class best. Green: personal best. Grey: previous lap. Red: time deleted.\n"
                              "Race: in race order. Gap: to the class leader. Int: to the car ahead in class.\n"
                              "Practice and qualifying: by fastest lap.\nSectors fill in as each "
                              "is completed; until then the previous lap's time shows dimmed.\nStatus: PIT in the "
                              "pit lane, OUT out lap, STOP stopped on track, GAR in the garage.")

    def refresh(self, board: LT.TimingBoard, snap, me, team_ids):
        if snap is None:
            return
        self.flags.set_flags(snap.session.sector_flags)
        want = self.klass.currentData()
        klass = (me.klass if me is not None else None) if want == "__mine__" else want
        classes = sorted({c.klass for c in snap.cars})
        have = [self.klass.itemData(i) for i in range(self.klass.count())]
        for k in classes:
            if k not in have:
                self.klass.addItem(k, k)
        rows = board.rows(snap, klass)
        t = self.table
        race = snap.session.is_race
        if race != self._race:                   # practice and qualifying: fastest laps, no gaps
            self._race = race
            gap, last, best = (self.COLS.index(x) for x in ("Gap", "Last lap", "Best lap"))
            for j in (gap, gap + 1):
                t.setColumnHidden(j, not race)
            hh = t.horizontalHeader()
            first = min(hh.visualIndex(last), hh.visualIndex(best))
            hh.moveSection(hh.visualIndex(last if race else best), first)
        t.setRowCount(len(rows))
        for i, r in enumerate(rows):
            c = r.car
            mine = me is not None and c.id == me.id
            team = c.id in team_ids
            base = "#ffd60a" if mine else ("#ffffff" if team else FG)
            vals = [(str(r.pos), base), (c.short, self.colour(c.klass)), (c.team, base), (c.driver, base),
                    (str(c.laps), base), (r.gap, base), (r.interval, base),
                    (r.last, STATE_COL[r.last_state]), (r.best, STATE_COL[r.best_state])]
            vals += [(txt, STATE_COL[stt]) for txt, stt in r.sectors]
            vals += [(str(c.n_stops), base), (str(c.n_penalties) if c.n_penalties else "", "#ff6b6b"),
                     (r.status, "#f5a524" if r.status in ("PIT", "OUT") else "#ff6b6b")]
            for j, (v, col) in enumerate(vals):
                it = t.item(i, j)
                if it is None:
                    it = QtWidgets.QTableWidgetItem()
                    t.setItem(i, j, it)
                it.setText(v)
                it.setForeground(QtGui.QColor(col))
                f = it.font()
                f.setBold(mine or team)
                f.setStrikeOut(j == 7 and r.last_state == LT.INVALID)
                it.setFont(f)
                if j in (0, 1, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13):
                    it.setTextAlignment(QtCore.Qt.AlignRight | QtCore.Qt.AlignVCenter)
                it.setBackground(QtGui.QColor("#2a2a12" if mine else ("#1b2330" if team else BG)))


class FlagStrip(QtWidgets.QWidget):
    """Three boxes, one per sector: yellow when the game shows a local yellow there."""

    def __init__(self):
        super().__init__()
        lay = QtWidgets.QHBoxLayout(self)
        lay.setContentsMargins(12, 0, 0, 0)
        lay.setSpacing(4)
        self.boxes = []
        for i in range(3):
            b = QtWidgets.QLabel(f"S{i + 1}")
            b.setAlignment(QtCore.Qt.AlignCenter)
            b.setFixedSize(46, 24)
            lay.addWidget(b)
            self.boxes.append(b)
        self.set_flags((0, 0, 0))

    def set_flags(self, flags):
        for b, f in zip(self.boxes, flags):
            if f:
                b.setStyleSheet("background:#ffd60a; color:#000000; font-weight:bold; border-radius:3px;")
                b.setToolTip("Yellow flag in this sector")
            else:
                b.setStyleSheet("background:#1d3b2a; color:#8ee6b0; font-weight:bold; border-radius:3px;")
                b.setToolTip("Sector clear")


# ====================================================================== race control
class RaceControlTab(QtWidgets.QWidget):
    """The race events log, newest first, with filters."""

    def __init__(self):
        super().__init__()
        lay = QtWidgets.QVBoxLayout(self)
        top = QtWidgets.QHBoxLayout()
        self.flags = FlagStrip()
        top.addWidget(QtWidgets.QLabel("Flags"))
        top.addWidget(self.flags)
        self.phase = QtWidgets.QLabel("-")
        self.phase.setStyleSheet("font-weight:bold; padding-left:14px;")
        top.addWidget(self.phase)
        top.addStretch(1)
        top.addWidget(QtWidgets.QLabel("Cars"))
        self.scope = QtWidgets.QComboBox()
        self.scope.addItem("My class", "class")
        self.scope.addItem("All classes", "all")
        self.scope.addItem("Team cars", "team")
        self.scope.currentIndexChanged.connect(lambda _i: self._redraw())
        top.addWidget(self.scope)
        lay.addLayout(top)
        row = QtWidgets.QHBoxLayout()
        self.kind_cb = {}
        for k, name in LT.RaceControl.KINDS.items():
            cb = QtWidgets.QCheckBox(name)
            cb.setChecked(True)
            cb.setStyleSheet(f"color:{KIND_COL.get(k, FG)};")
            cb.toggled.connect(lambda _on: self._redraw())
            row.addWidget(cb)
            self.kind_cb[k] = cb
        row.addStretch(1)
        lay.addLayout(row)
        self.table = QtWidgets.QTableWidget(0, 3)
        self.table.setHorizontalHeaderLabels(["Session time", "Event", "Details"])
        self.table.verticalHeader().hide()
        self.table.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
        self.table.setShowGrid(False)
        hh = self.table.horizontalHeader()
        # fixed widths: fitting them to the contents measured every row again for each cell written, which
        # froze the window for seconds at a time once a race had a few hundred events
        for j, wide in enumerate((110, 150)):
            hh.setSectionResizeMode(j, QtWidgets.QHeaderView.Interactive)
            self.table.setColumnWidth(j, wide)
        hh.setSectionResizeMode(2, QtWidgets.QHeaderView.Stretch)
        lay.addWidget(self.table, 1)
        self.table.setToolTip(
            "Events read from the timing data (LMU sends no race control text): local yellows, stopped cars, "
            "penalties, deleted laps, retirements and class best laps.\nOff track: all four wheels past the track "
            "edge, not the game's track-limits ruling.\nPenalty reasons and track-limit points: ANALYSIS, Results, "
            "after the session.")
        self.rc: Optional[LT.RaceControl] = None
        self.me, self.team_ids = None, set()
        self._shown = -1

    def refresh(self, rc: LT.RaceControl, snap, me, team_ids):
        self.rc, self.me, self.team_ids = rc, me, team_ids
        if snap is not None:
            self.flags.set_flags(snap.session.sector_flags)
            self.phase.setText(LT.PHASES.get(snap.session.phase, "-"))
        if len(rc.events) != self._shown:
            self._redraw()

    def _keep(self, e) -> bool:
        if not self.kind_cb[e.kind].isChecked():
            return False
        if e.car is None:
            return True
        scope = self.scope.currentData()
        if scope == "team":
            return e.car.id in self.team_ids or (self.me is not None and e.car.id == self.me.id)
        if scope == "class" and self.me is not None:
            return e.car.klass == self.me.klass
        return True

    def _redraw(self):
        if self.rc is None:
            return
        evs = [e for e in reversed(self.rc.events) if self._keep(e)][:500]
        self._shown = len(self.rc.events)
        self.table.setUpdatesEnabled(False)
        self.table.model().blockSignals(True)      # one repaint at the end, not one for each cell
        try:
            self._fill(evs)
        finally:
            self.table.model().blockSignals(False)
            self.table.setUpdatesEnabled(True)
        self.table.viewport().update()

    def _fill(self, evs):
        t = self.table
        if t.rowCount() != len(evs):
            t.model().blockSignals(False)          # the view has to hear of rows coming and going
            t.setRowCount(len(evs))
            t.model().blockSignals(True)
        for i, e in enumerate(evs):
            mine = e.car is not None and (e.car.id in self.team_ids or (self.me is not None and e.car.id == self.me.id))
            col = KIND_COL.get(e.kind, FG)
            for j, v in enumerate((fmt_et(e.et), LT.RaceControl.KINDS.get(e.kind, e.kind), e.text)):
                it = t.item(i, j)
                if it is None:
                    it = QtWidgets.QTableWidgetItem()
                    t.setItem(i, j, it)
                it.setText(v)
                it.setForeground(QtGui.QColor(col if j < 2 else ("#ffffff" if mine else FG)))
                f = it.font()
                f.setBold(mine)
                it.setFont(f)


# ====================================================================== weather
class WeatherTab(QtWidgets.QWidget):
    """The session's weather so far and where it is heading: temperatures, rain, wetness of the racing line
    and cloud, from the game's scoring, with the trend over the last ten minutes."""

    def __init__(self):
        super().__init__()
        import pyqtgraph as pg
        self.pg = pg
        lay = QtWidgets.QVBoxLayout(self)
        self.head = QtWidgets.QLabel("Waiting for the session.")
        self.head.setWordWrap(True)
        self.head.setTextFormat(QtCore.Qt.RichText)
        self.head.setStyleSheet(f"color:{FG}; font-size:13px; padding:4px;")
        lay.addWidget(self.head)
        self.glw = pg.GraphicsLayoutWidget()
        self.glw.setBackground(BG)
        lay.addWidget(self.glw, 1)
        self.p_temp = self.glw.addPlot(row=0, col=0)
        self.p_wet = self.glw.addPlot(row=1, col=0)
        self.p_wet.setXLink(self.p_temp)
        self.p_wet.setYRange(0, 100)
        for p, title in ((self.p_temp, "Temperature (C)"), (self.p_wet, "Rain, wetness and cloud (%)")):
            p.setTitle(f"<span style='color:{DIM}'>{title}</span>")
            p.showGrid(x=True, y=True, alpha=0.15)
            p.addLegend(offset=(10, 5), labelTextColor=FG)
            p.setLabel("bottom", "session time (min)")
        self.curves = {}
        for p, key, name, col, style in (
                (self.p_temp, "track_temp", "Track", "#f5a524", None),
                (self.p_temp, "ambient_temp", "Air", "#4cc2ff", None),
                (self.p_wet, "rain", "Rain", "#4cc2ff", None),
                (self.p_wet, "wetness", "Wetness (average)", "#30a46c", None),
                (self.p_wet, "wet_min", "Driest point", "#30a46c", QtCore.Qt.DotLine),
                (self.p_wet, "wet_max", "Wettest point", "#30a46c", QtCore.Qt.DashLine),
                (self.p_wet, "cloud", "Cloud", "#9aa5b1", None)):
            pen = pg.mkPen(col, width=2, style=style or QtCore.Qt.SolidLine)
            self.curves[key] = p.plot([], [], pen=pen, name=name)

    def refresh(self, log, ses):
        if not log.t:
            return
        t = [x / 60.0 for x in log.t]
        for k, c in self.curves.items():
            v = log.v[k]
            c.setData(t, [x * 100 for x in v] if k not in ("track_temp", "ambient_temp") else v)
        lines = log.summary()
        extra = f"Track {ses.track_temp:.1f} C, air {ses.ambient_temp:.1f} C"
        if ses.wind > 0.1:
            extra += f", wind {ses.wind:.1f} m/s"
        if ses.grip:
            extra += f", grip level {ses.grip}"
        self.head.setText("<b>" + "  |  ".join(lines) + "</b><br>" + extra)
