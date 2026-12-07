"""Pit window "circle of death": the lap as a ring, cars at their lap distance, rejoin ghost."""
import math

from pyqtgraph.Qt import QtCore, QtGui, QtWidgets

BG, PANEL, FG, DIM = "#0b0e12", "#171c23", "#e8edf2", "#7d8794"
GHOST = "#ffd60a"


class Ring(QtWidgets.QWidget):
    def __init__(self):
        super().__init__()
        self.setMinimumSize(520, 520)
        self.setMouseTracking(True)
        self.st = None
        self._pts = []          # (QPointF, tooltip) for hover

    def set_state(self, **kw):
        self.st = kw or None
        self.update()

    # ------------------------------------------------------------------ hover
    def mouseMoveEvent(self, e):
        p = e.pos()
        best, bd = None, 13.0
        for q, tip in self._pts:
            d = math.hypot(q.x() - p.x(), q.y() - p.y())
            if d < bd:
                best, bd = tip, d
        if best:
            QtWidgets.QToolTip.showText(e.globalPos(), best, self)
        else:
            QtWidgets.QToolTip.hideText()

    # ------------------------------------------------------------------ painting
    def paintEvent(self, _):
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.Antialiasing)
        w, h = self.width(), self.height()
        p.fillRect(0, 0, w, h, QtGui.QColor(BG))
        cx, cy = w / 2, h / 2
        R = 0.33 * min(w, h)
        self._pts = []
        ring_pen = QtGui.QPen(QtGui.QColor("#dfe5ec"), 3)
        p.setPen(ring_pen)
        p.setBrush(QtCore.Qt.NoBrush)
        p.drawEllipse(QtCore.QPointF(cx, cy), R, R)
        p.setPen(QtGui.QPen(QtGui.QColor("#dfe5ec"), 1.5, QtCore.Qt.DashLine))
        p.drawEllipse(QtCore.QPointF(cx, cy), R * 0.72, R * 0.72)
        st = self.st
        if not st:
            p.setPen(QtGui.QColor(DIM))
            p.drawText(self.rect(), QtCore.Qt.AlignCenter, "No car selected")
            return
        L = st["L"]
        font = p.font()

        def ang(d):
            return (d % L) / L * 2 * math.pi

        def pt(d, r):
            a = ang(d)
            return QtCore.QPointF(cx + r * math.sin(a), cy - r * math.cos(a))

        def text(pos, s, col=FG, size=9, bold=False, box=None, fill=None, wbox=None):
            f = QtGui.QFont(font)
            f.setPointSize(size)
            f.setBold(bold)
            p.setFont(f)
            fm = QtGui.QFontMetrics(f)
            tw = (wbox or fm.horizontalAdvance(s) + 8)
            th = fm.height() + 2
            rect = QtCore.QRectF(pos.x() - tw / 2, pos.y() - th / 2, tw, th)
            if box or fill:
                p.setPen(QtGui.QPen(QtGui.QColor(box or fill), 2 if box else 1))
                p.setBrush(QtGui.QColor(fill) if fill else QtCore.Qt.NoBrush)
                p.drawRect(rect)
            p.setPen(QtGui.QColor(col))
            p.drawText(rect, QtCore.Qt.AlignCenter, s)
            return rect

        def tick(d, r0, r1, col, width=2):
            p.setPen(QtGui.QPen(QtGui.QColor(col), width))
            p.drawLine(pt(d, r0), pt(d, r1))

        # control line
        tick(0, R - 12, R + 12, "#ffffff", 3)
        # sectors
        for d, lab in st.get("sectors", []):
            p.setPen(QtCore.Qt.NoPen)
            p.setBrush(QtGui.QColor("#4cc2ff"))
            p.drawEllipse(pt(d, R), 4, 4)
            text(pt(d, R - 22), lab, "#4cc2ff", 8)
        # corners: boxed numbers outside the ring
        for d, lab in st.get("corners", []):
            tick(d, R + 4, R + 12, "#5b6573", 1)
            text(pt(d, R + 26), lab.lstrip("Tt"), "#c9d1da", 8, box="#5b6573", wbox=24)
        # pit lane points
        if st.get("pit_entry") is not None:
            tick(st["pit_entry"], R - 10, R + 10, "#f5a524", 3)
        if st.get("pit_exit") is not None:
            tick(st["pit_exit"], R - 10, R + 10, "#30a46c", 3)
            text(pt(st["pit_exit"], R + 62), "PIT OUT", "#30a46c", 8, box="#30a46c")
        if st.get("last_call") is not None:
            tick(st["last_call"], R - 14, R + 14, "#e5484d", 3)
            text(pt(st["last_call"], R + 64), "LAST CALL", "#e5484d", 8, bold=True, box="#e5484d")

        me, rj, t_ref = st["me"], st["rj"], st["t_ref"]
        # traffic window around the ghost and the +/- marker ticks
        g = rj.ghost_dist
        w_deg = st["window"] / t_ref * 360.0
        p.setPen(QtGui.QPen(QtGui.QColor(255, 214, 10, 55), 20, QtCore.Qt.SolidLine, QtCore.Qt.FlatCap))
        rect = QtCore.QRectF(cx - R, cy - R, 2 * R, 2 * R)
        gd = g / L * 360.0
        p.drawArc(rect, int((90 - (gd + w_deg)) * 16), int(2 * w_deg * 16))
        m = st["marker_s"]
        if m > 0 and m < t_ref / 2:
            for sgn in (+1, -1):
                d = g + sgn * m / t_ref * L
                tick(d, R - 16, R + 16, GHOST, 1)
                text(pt(d, R * 0.72 - 16), f"{'+' if sgn > 0 else '-'}{m:.0f}s", GHOST, 8, box=GHOST)

        # cars
        cars = st["cars"]
        colour, team_ids = st["colour"], st["team_ids"]
        gaps = {r[0].id: r for r in rj.all_rows}
        vis = [c for c in cars if st["all_classes"] or c.klass == me.klass or c.id in team_ids]
        vis = sorted(vis, key=lambda c: c.lap_dist % L)

        # pit lane: an inner lane from pit entry to pit exit, drawn while any car is in it
        Rl = R * 0.87
        pe, px = st.get("pit_entry"), st.get("pit_exit")
        lane_known = pe is not None and px is not None and 0 < (px - pe) % L < 0.5 * L
        span = (px - pe) % L if lane_known else 0.0
        drop = 0.2 * span                              # length of the slanted drop in and climb out
        lane_open = any(c.in_lane for c in cars)

        def lane_pos(d):
            """Point on the pit lane for a car at lap distance d (held to the learned lane)."""
            if not lane_known:
                return pt(d, Rl)
            off = (d - pe) % L
            if off > span:                             # outside the learned lane: snap to the nearer end
                off = span if off - span < (L - off) else 0.0
            if off < drop:                             # dropping in from the track
                r = R + (Rl - R) * off / drop
            elif off > span - drop:                    # climbing back out to the track
                r = R + (Rl - R) * (span - off) / drop
            else:
                r = Rl
            return pt(pe + off, r)

        if lane_open:
            amber = QtGui.QColor("#f5a524")
            amber.setAlpha(200)
            if lane_known:
                path = QtGui.QPainterPath(pt(pe, R))
                n = max(12, int(span / L * 360))
                for i in range(1, n + 1):
                    path.lineTo(lane_pos(pe + span * i / n))
                p.setBrush(QtCore.Qt.NoBrush)
                p.setPen(QtGui.QPen(amber, 5, QtCore.Qt.SolidLine, QtCore.Qt.RoundCap, QtCore.Qt.RoundJoin))
                p.drawPath(path)
                text(pt(pe + span / 2, Rl - 18), "PIT LANE", "#f5a524", 8, True)
            else:
                p.setPen(QtGui.QPen(amber, 2, QtCore.Qt.DashLine))
                p.setBrush(QtCore.Qt.NoBrush)
                p.drawEllipse(QtCore.QPointF(cx, cy), Rl, Rl)
                text(QtCore.QPointF(cx, cy - Rl + 18), "PIT LANE (entry/exit not learned yet)", "#f5a524", 8)

        if not (lane_open and lane_known and (0 - pe) % L < span):
            text(pt(0, R * 0.79), "CL", DIM, 8)           # hidden while the drawn pit lane crosses the line

        on_track = [c for c in vis if not c.in_lane]
        # gaps between neighbours on track (cars in the pit lane are not racing for position here)
        if 2 <= len(on_track) <= 40:
            for a, b in zip(on_track, on_track[1:] + on_track[:1]):
                dd = (b.lap_dist - a.lap_dist) % L
                if dd <= 0:
                    continue
                if dd / L * 2 * math.pi * R * 0.84 < 36:      # no room for a label
                    continue
                s = dd / L * t_ref
                mid = a.lap_dist + dd / 2
                if lane_open and lane_known and (mid - pe) % L < span:
                    continue                           # that space is the pit lane's while it is drawn
                text(pt(mid, R * 0.84), f"{s:.1f}", "#e6ebf1", 11, bold=True)
        # tags: stacked outward when neighbours crowd each other
        levels = [R + 48, R + 80, R + 112]
        last_ang = [-9.0] * len(levels)
        for c in vis:
            col = QtGui.QColor(colour(c.klass))
            mine = c.id == me.id
            rad = 9 if mine else 6.5
            edge = QtGui.QColor("#ffffff") if (mine or c.id in team_ids) else QtGui.QColor(BG)
            in_box = c.in_lane and c.speed < 1.0
            if c.in_lane:
                q = lane_pos(c.lap_dist)
                if in_box:                             # stationary: square pit box around the car
                    p.setBrush(QtCore.Qt.NoBrush)
                    p.setPen(QtGui.QPen(QtGui.QColor("#f5a524"), 2))
                    p.drawRect(QtCore.QRectF(q.x() - rad - 5, q.y() - rad - 5, 2 * rad + 10, 2 * rad + 10))
                    p.setBrush(col)
                    p.setPen(QtGui.QPen(edge, 2))
                else:                                  # moving in the lane: hollow
                    p.setBrush(QtGui.QColor(BG))
                    p.setPen(QtGui.QPen(col, 2.5))
            else:
                q = pt(c.lap_dist, R)
                p.setBrush(col)
                p.setPen(QtGui.QPen(edge, 2))
            p.drawEllipse(q, rad, rad)
            a = ang(c.lap_dist)
            lvl = 0
            for i in range(len(levels)):
                if abs(a - last_ang[i]) * levels[i] > 46:
                    lvl = i
                    break
            else:
                lvl = min(range(len(levels)), key=lambda i: last_ang[i])
            last_ang[lvl] = a
            tq = pt(c.lap_dist, levels[lvl])
            p.setPen(QtGui.QPen(QtGui.QColor(colour(c.klass)), 1))
            p.drawLine(pt(c.lap_dist, R + rad) if not c.in_lane else q, pt(c.lap_dist, levels[lvl] - 10))
            label = c.number or str(c.id)
            if mine:
                text(tq, label, "#0b0e12", 10, True, fill=GHOST, wbox=44)
            elif c.id in team_ids:
                text(tq, label, "#ffffff", 10, True, box="#ffffff", fill=colour(c.klass), wbox=44)
            else:
                text(tq, label, "#ffffff", 9, True, fill=colour(c.klass), wbox=40)
            r = gaps.get(c.id)
            tip = f"#{c.number} {c.code}  {c.driver}\n{c.team}  ({c.klass})  P{c.place}"
            if r is not None:
                tip += f"\nnow {r[2]:+.1f} s, after your stop {r[1]:+.1f} s {r[3]}"
            if c.in_lane:
                tip += "\nin pit box (stationary)" if in_box else "\nin pit lane"
            self._pts.append((q, tip))
            self._pts.append((tq, tip))

        # radial lines and the ghost
        p.setPen(QtGui.QPen(QtGui.QColor("#ffffff"), 2))
        p.drawLine(pt(me.lap_dist, R * 0.42), pt(me.lap_dist, (Rl if me.in_lane else R) - 10))
        p.setPen(QtGui.QPen(QtGui.QColor(GHOST), 2, QtCore.Qt.DashLine))
        p.drawLine(pt(g, R * 0.42), pt(g, R - 12))
        p.setBrush(QtCore.Qt.NoBrush)
        p.setPen(QtGui.QPen(QtGui.QColor(GHOST), 3, QtCore.Qt.DashLine))
        p.drawEllipse(pt(g, R), 12, 12)
        text(pt(g, R * 0.72 + 18), "REJOIN", GHOST, 8, True)

        # centre: stop loss and the position change
        text(QtCore.QPointF(cx, cy - 34), f"{rj.p_seconds:.1f}", FG, 30, True)
        text(QtCore.QPointF(cx, cy - 2), "stop loss (s)", DIM, 8)
        d = rj.lost
        col = "#30a46c" if d <= 0 else ("#f5a524" if d <= 2 else "#e5484d")
        text(QtCore.QPointF(cx, cy + 28), f"P{rj.place_class_now}  ->  P{rj.place_class_after}", col, 18, True)
        text(QtCore.QPointF(cx, cy + 54), f"{me.klass}   #{me.number}  {me.code}", DIM, 9)
