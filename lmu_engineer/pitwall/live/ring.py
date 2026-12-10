"""Pit window "circle of death": the lap as a ring, cars at their lap distance, rejoin ghost."""
import math

from pyqtgraph.Qt import QtCore, QtGui, QtWidgets

BG, PANEL, FG, DIM = "#0b0e12", "#171c23", "#e8edf2", "#7d8794"
YELLOW = "#ffd60a"          # yellow flags, and your own car
GHOST = "#ff4fd8"           # the rejoin point: never a flag colour


def draw_flags(p, flags, me=None, L=1.0, t_ref=0.0, x=10, y=10):
    """The three sectors' flags as boxes: green, or yellow with the nearest corner and the time to it."""
    w, h = 236, 30
    font = QtGui.QFont(p.font())
    for i, f in enumerate(flags or []):
        r = QtCore.QRectF(x, y + i * (h + 4), w if f.yellow else 88, h)
        p.setPen(QtGui.QPen(QtGui.QColor("#ffffff" if f.yellow else "#30a46c"), 1.5))
        p.setBrush(QtGui.QColor(YELLOW if f.yellow else "#12402a"))
        p.drawRoundedRect(r, 4, 4)
        font.setPointSize(11)
        font.setBold(True)
        p.setFont(font)
        p.setPen(QtGui.QColor("#0b0e12" if f.yellow else "#7ee2a8"))
        s = f"S{f.sector} "
        if not f.yellow:
            s += "GREEN"
        else:
            s += "YELLOW" + (f"  {f.corner}" if f.corner else "")
            if f.car is not None and me is not None and f.car.id == me.id:
                s += "  YOU"
            elif f.car is not None:
                s += f"  {f.car.label}"
                if me is not None and t_ref:
                    s += f"  {((f.dist - me.lap_dist) % L) / L * t_ref:.0f} s"
        p.drawText(r.adjusted(8, 0, -6, 0), QtCore.Qt.AlignVCenter | QtCore.Qt.AlignLeft, s)


ME_COL = "#ffffff"


class Ring(QtWidgets.QWidget):
    LANE_MIN = 1 / 6          # smallest share of the ring the drawn pit lane covers
    GAP_R, GAP_SPAN = 0.62, 0.12   # gap scale circle and its reach either side (share of ring radius)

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
        # gap scale: the dashed circle is "level with you after your stop"; each nearby car gets a
        # stem out from it (ahead of you once you rejoin) or in from it (behind you)
        RG, SPAN = R * self.GAP_R, R * self.GAP_SPAN
        p.setPen(QtGui.QPen(QtGui.QColor("#dfe5ec"), 1.5, QtCore.Qt.DashLine))
        p.drawEllipse(QtCore.QPointF(cx, cy), RG, RG)
        faint = QtGui.QColor("#dfe5ec")
        faint.setAlpha(45)
        p.setPen(QtGui.QPen(faint, 1, QtCore.Qt.DotLine))
        for rr in (RG - SPAN, RG + SPAN):              # ends of the scale
            p.drawEllipse(QtCore.QPointF(cx, cy), rr, rr)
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

        # sectors under a yellow flag
        secs = [d for d, _ in st.get("sectors", [])]
        if len(secs) == 2:
            ends = [0.0] + secs + [L]
            for f in st.get("flags") or []:
                if f.yellow:
                    a0, a1 = ends[f.sector - 1] / L * 360, ends[f.sector] / L * 360
                    p.setPen(QtGui.QPen(QtGui.QColor(YELLOW), 7, QtCore.Qt.SolidLine, QtCore.Qt.FlatCap))
                    p.drawArc(QtCore.QRectF(cx - R, cy - R, 2 * R, 2 * R), int((90 - a1) * 16), int((a1 - a0) * 16))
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
        # marker labels are drawn after the cars (on top), and car tags keep out of their way
        markers = []                                   # (lap distance, text, colour, bold)
        if st.get("pit_exit") is not None:
            tick(st["pit_exit"], R - 10, R + 10, "#30a46c", 3)
            markers.append((st["pit_exit"], "PIT OUT", "#30a46c", False))
        if st.get("last_call") is not None:
            tick(st["last_call"], R - 14, R + 14, "#e5484d", 3)
            markers.append((st["last_call"], "LAST CALL", "#e5484d", True))
        MARK_R = R + 64

        me, rj, t_ref = st["me"], st["rj"], st["t_ref"]
        # traffic window around the ghost and the +/- marker ticks
        g = rj.ghost_dist
        w_deg = st["window"] / t_ref * 360.0
        p.setPen(QtGui.QPen(QtGui.QColor(255, 79, 216, 60), 20, QtCore.Qt.SolidLine, QtCore.Qt.FlatCap))
        rect = QtCore.QRectF(cx - R, cy - R, 2 * R, 2 * R)
        gd = g / L * 360.0
        p.drawArc(rect, int((90 - (gd + w_deg)) * 16), int(2 * w_deg * 16))
        m = st["marker_s"]
        marker_labels = [(g, "REJOIN")]                # placed once the pit lane is known
        if m > 0 and m < t_ref / 2:
            for sgn in (+1, -1):
                d = g + sgn * m / t_ref * L
                tick(d, R - 16, R + 16, GHOST, 1)
                marker_labels.append((d, f"{'+' if sgn > 0 else '-'}{m:.0f}s"))

        # cars
        cars = st["cars"]
        colour, team_ids = st["colour"], st["team_ids"]
        gaps = {r[0].id: r for r in rj.all_rows}
        vis = [c for c in cars if st["all_classes"] or c.klass == me.klass or c.id in team_ids]
        if all(c.id != me.id for c in vis):
            vis.append(me)
        vis = sorted(vis, key=lambda c: c.lap_dist % L)

        # pit lane: an inner lane from pit entry to pit exit, drawn while any car is in it
        # The lane is schematic: pit lanes are a few percent of a lap, too short to read at true
        # scale, so it is drawn over at least LANE_MIN of the ring around its true middle. Entry
        # and exit stay at their true points on the ring; cars sit by how far along the lane they are.
        Rl = R * 0.80
        pe, px = st.get("pit_entry"), st.get("pit_exit")
        lane_known = pe is not None and px is not None and 0 < (px - pe) % L < 0.5 * L
        span = (px - pe) % L if lane_known else 0.0
        draw_span = max(span, self.LANE_MIN * L)
        d0 = pe + span / 2 - draw_span / 2 if lane_known else 0.0   # start of the drawn inner lane
        lane_open = True                               # the pit lane is always on the ring
        FIN, FOUT = 0.12, 0.88                         # share of the lane spent dropping in / climbing out

        def lane_pos(d):
            """Point on the drawn pit lane for a car at lap distance d."""
            if not lane_known:
                return pt(d, Rl)
            off = (d - pe) % L
            if off > span:                             # outside the learned lane: snap to the nearer end
                off = span if off - span < (L - off) else 0.0
            f = off / span
            if f < FIN:                                # dropping in from the track
                a, b, u = pt(pe, R), pt(d0, Rl), f / FIN
            elif f > FOUT:                             # climbing back out to the track
                a, b, u = pt(d0 + draw_span, Rl), pt(px, R), (f - FOUT) / (1 - FOUT)
            else:
                return pt(d0 + draw_span * (f - FIN) / (FOUT - FIN), Rl)
            return QtCore.QPointF(a.x() + (b.x() - a.x()) * u, a.y() + (b.y() - a.y()) * u)

        def in_drawn_lane(d):
            return lane_open and lane_known and ((d - d0) % L < draw_span or (d - pe) % L < span)

        if lane_open:
            amber = QtGui.QColor("#f5a524")
            if lane_known:
                path = QtGui.QPainterPath(pt(pe, R))
                for i in range(0, 61):
                    path.lineTo(pt(d0 + draw_span * i / 60, Rl))
                path.lineTo(pt(px, R))
                # dark casing under the lane so it stands apart from the ring
                p.setBrush(QtCore.Qt.NoBrush)
                p.setPen(QtGui.QPen(QtGui.QColor("#3a2c10"), 16, QtCore.Qt.SolidLine, QtCore.Qt.RoundCap, QtCore.Qt.RoundJoin))
                p.drawPath(path)
                p.setPen(QtGui.QPen(amber, 3, QtCore.Qt.SolidLine, QtCore.Qt.RoundCap, QtCore.Qt.RoundJoin))
                p.drawPath(path)
                text(pt(d0 + draw_span / 2, Rl - 24), "PIT LANE", "#f5a524", 9, True)
                text(pt(pe, R - 22), "IN", "#f5a524", 8, True)
                text(pt(px, R - 22), "OUT", "#30a46c", 8, True)
            elif any(c.in_lane for c in cars):         # not learned yet: placeholder only while needed
                amber.setAlpha(200)
                p.setPen(QtGui.QPen(amber, 2, QtCore.Qt.DashLine))
                p.setBrush(QtCore.Qt.NoBrush)
                p.drawEllipse(QtCore.QPointF(cx, cy), Rl, Rl)
                text(QtCore.QPointF(cx, cy - Rl + 18), "PIT LANE (entry/exit not learned yet)", "#f5a524", 8)

        if not in_drawn_lane(0.0):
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
                if in_drawn_lane(mid) or any(abs(((mid - d) + L / 2) % L - L / 2) < 0.015 * L
                                             for d, _ in marker_labels):
                    continue                           # leave room for the lane and the ghost labels                           # that space is the pit lane's while it is drawn
                text(pt(mid, R * 0.84), f"{s:.1f}", "#e6ebf1", 11, bold=True)
        # tags: stacked outward when neighbours crowd each other
        levels = [R + 48, R + 80, R + 112]
        last_ang = [-9.0] * len(levels)
        for c in vis:
            col = QtGui.QColor(colour(c.klass))
            mine = c.id == me.id
            rad = 15 if mine else 6.5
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
            if not mine:                               # mine is drawn last, over everything
                p.drawEllipse(q, rad, rad)
            # tag direction: where the dot is drawn (cars in the lane sit on the schematic lane)
            d_tag = c.lap_dist if not c.in_lane else \
                (math.atan2(q.x() - cx, cy - q.y()) % (2 * math.pi)) / (2 * math.pi) * L
            a = ang(d_tag)

            def blocked(i):
                """Tag levels 0 and 1 share their band with the marker labels (LAST CALL, PIT OUT)."""
                return i < 2 and any(abs((a - ang(md) + math.pi) % (2 * math.pi) - math.pi) * MARK_R < 62
                                     for md, *_ in markers)
            ok = [i for i in range(len(levels)) if not blocked(i)]
            lvl = next((i for i in ok if abs(a - last_ang[i]) * levels[i] > 46), None)
            if lvl is None:
                lvl = min(ok, key=lambda i: last_ang[i])
            last_ang[lvl] = a
            tq = pt(d_tag, levels[lvl])
            p.setPen(QtGui.QPen(QtGui.QColor(colour(c.klass)), 1))
            p.drawLine(pt(d_tag, R + rad) if not c.in_lane else q, pt(d_tag, levels[lvl] - 10))
            label = c.short
            if mine:
                my_pt, my_tag = q, tq
            elif c.id in team_ids:
                text(tq, label, "#ffffff", 10, True, box="#ffffff", fill=colour(c.klass), wbox=44)
            else:
                text(tq, label, "#ffffff", 9, True, fill=colour(c.klass), wbox=40)
            r = gaps.get(c.id)
            tip = f"{c.label} {c.code}  {c.driver}\n{c.team}  ({c.klass})  P{c.place}"
            if r is not None:
                tip += f"\nnow {r[2]:+.1f} s, after your stop {r[1]:+.1f} s {r[3]}"
            if c.in_lane:
                tip += "\nin pit box (stationary)" if in_box else "\nin pit lane"
            self._pts.append((q, tip))
            self._pts.append((tq, tip))

        # gap scale stems: how far ahead (out) or behind (in) each nearby car is once you rejoin.
        # Drawn at the car's place on the ring, so a car just ahead of you on the road that is
        # due to stop shows up as an inward stem: it will be behind you after both stops.
        scale_s = max(float(st["marker_s"]), 10.0)
        last_lab = -9.0
        for c in vis:
            r = gaps.get(c.id)
            if c.id == me.id or r is None or abs(r[1]) > scale_s:
                continue
            ga = r[1]
            d = c.lap_dist
            if c.in_lane:                              # follow the car onto the drawn lane
                q = lane_pos(d)
                d = (math.atan2(q.x() - cx, cy - q.y()) % (2 * math.pi)) / (2 * math.pi) * L
            head = RG + max(-1.0, min(1.0, ga / scale_s)) * SPAN
            ccol = QtGui.QColor(colour(c.klass))
            p.setPen(QtGui.QPen(ccol, 2.5, QtCore.Qt.SolidLine, QtCore.Qt.FlatCap))
            p.drawLine(pt(d, RG), pt(d, head))
            p.setPen(QtGui.QPen(QtGui.QColor(BG), 1))
            p.setBrush(ccol if not r[3] else QtGui.QColor(BG))    # hollow head: rival in/due to stop
            if r[3]:
                p.setPen(QtGui.QPen(ccol, 2))
            p.drawEllipse(pt(d, head), 4, 4)
            a = ang(d)
            if abs(a - last_lab) * RG > 22:                       # skip a label that would overlap
                last_lab = a
                text(pt(d, head + (12 if ga >= 0 else -12)), f"{ga:+.0f}", "#c9d1da", 7)

        # marker labels on top of everything round the ring, on a solid background
        for md, s, mcol, bold in markers:
            text(pt(md, MARK_R), s, mcol, 8, bold, box=mcol, fill=BG)

        # radial lines and the ghost
        p.setPen(QtGui.QPen(QtGui.QColor("#ffffff"), 2))
        if me.in_lane:
            mq = lane_pos(me.lap_dist)
            dm = (math.atan2(mq.x() - cx, cy - mq.y()) % (2 * math.pi)) / (2 * math.pi) * L
            p.drawLine(pt(dm, R * 0.42), pt(dm, Rl - 12))
        else:
            p.drawLine(pt(me.lap_dist, R * 0.42), pt(me.lap_dist, R - 10))
        p.setPen(QtGui.QPen(QtGui.QColor(GHOST), 2, QtCore.Qt.DashLine))
        p.drawLine(pt(g, R * 0.42), pt(g, R - 12))
        p.setBrush(QtCore.Qt.NoBrush)
        p.setPen(QtGui.QPen(QtGui.QColor(GHOST), 3, QtCore.Qt.DashLine))
        p.drawEllipse(pt(g, R), 12, 12)
        # REJOIN and +/- marker labels just inside the ring; over the pit lane they go outside it
        for d, s in marker_labels:
            near_lane = lane_known and ((d - d0 + 0.03 * L) % L < draw_span + 0.06 * L)
            rr = R + 30 if near_lane else R - 24
            if s == "REJOIN":
                text(pt(d, rr), s, GHOST, 8, True, box=GHOST, fill=BG)
            else:
                text(pt(d, rr), s, GHOST, 8, box=GHOST, fill=BG)

        # my car, over everything: big, white inside a bright yellow ring, with its number
        p.setPen(QtGui.QPen(QtGui.QColor("#0b0e12"), 9))
        p.setBrush(QtGui.QColor(ME_COL))
        p.drawEllipse(my_pt, 15, 15)
        p.setPen(QtGui.QPen(QtGui.QColor(YELLOW), 5))
        p.drawEllipse(my_pt, 15, 15)
        text(my_pt, me.short, "#0b0e12", 8, True)
        text(my_tag, f"{me.short} YOU", "#0b0e12", 13, True, box="#ffffff", fill=YELLOW)
        draw_flags(p, st.get("flags"), me, L, t_ref)

        # centre: stop loss and the position change
        in_stop = st.get("in_stop", False)
        text(QtCore.QPointF(cx, cy - 34), f"{rj.p_seconds:.1f}", "#f5a524" if in_stop else FG, 30, True)
        text(QtCore.QPointF(cx, cy - 2), "IN PIT: loss still to come (s)" if in_stop else "stop loss (s)",
             "#f5a524" if in_stop else DIM, 8, in_stop)
        d = rj.lost
        col = "#30a46c" if d <= 0 else ("#f5a524" if d <= 2 else "#e5484d")
        text(QtCore.QPointF(cx, cy + 28), f"P{rj.place_class_now}  ->  P{rj.place_class_after}", col, 18, True)
        text(QtCore.QPointF(cx, cy + 54), f"{me.klass}   {me.label}  {me.code}", DIM, 9)
        text(QtCore.QPointF(cx, cy + 74), f"dashed ring: level with you after the stop", DIM, 7)
        text(QtCore.QPointF(cx, cy + 88), f"stem out = ahead, in = behind (to {scale_s:.0f} s)", DIM, 7)
