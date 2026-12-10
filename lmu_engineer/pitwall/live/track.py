"""Track model learned from the field: outline, corners, sector lines and pit lane points.

Everything comes from scoring data for every car (world position, lap distance, sector,
pit state), so it builds up within a lap or two of joining a session and is saved per
track. Corner numbers can be corrected once per track in tracks/<track>.json; the file is
created from the detected corners and the labels in it are used from then on.
"""
import json
import os
from statistics import median

import numpy as np

from pitwall import paths

BINS = 1100


def official_turns(name, L):
    """[(lap distance, label)] of a circuit's numbered turns from circuits.json, or []."""
    def key(s):
        return "".join(ch for ch in (s or "").lower() if ch.isalnum())
    try:
        with open(paths.resource("circuits.json"), encoding="utf-8") as f:
            for c in json.load(f).get("circuits", []):
                if key(name) in [key(n) for n in c.get("names", [])] and abs(float(c.get("L", 0)) - L) < 150:
                    return [(float(t[0]), str(t[1])) for t in c.get("turns", [])]
    except Exception:
        pass
    return []


def _roll(a, w):
    """Windows of w values round a closed lap, one row per place in the window."""
    h = w // 2
    return np.stack([np.roll(a, k) for k in range(-h, h + 1)])


def _median(a, w):
    return np.median(_roll(a, w), axis=0)


def _smooth(a, w):
    return _roll(a, w).mean(axis=0)


class TrackModel:
    def __init__(self, folder):
        self.folder = folder
        self.name = None
        self.L = 1.0
        self._clear()

    def _clear(self):
        self.sx = np.zeros(BINS)
        self.sz = np.zeros(BINS)
        self.n = np.zeros(BINS)
        self.slat = np.zeros(BINS)             # sum of mPathLateral in each bin, alongside sx/sz
        self.hand = 0.0                        # orientation evidence: < 0 world z points up the map
        self.hand_n = 0
        self.z_saved = None                    # orientation found on an earlier visit
        self.sector_marks = {1: [], 2: []}     # lap distance where S1 and S2 end
        self.pit_entry_marks, self.pit_exit_marks = [], []
        self._prev = {}
        self.corners = []                      # [(lap distance, label)]
        self.corners_from_file = False
        self._dirty = 0
        self._last_detect = 0

    # -- persistence
    def _path(self):
        safe = "".join(c if c.isalnum() or c in "-_ " else "_" for c in self.name).strip()
        return os.path.join(self.folder, f"{safe}.json")

    def _official(self):
        turns = official_turns(self.name, self.L)
        if turns:
            self.corners, self.corners_from_file = turns, True

    def load(self, name, L):
        self.name, self.L = name, L or 1.0
        self._clear()
        self._official()
        try:
            with open(self._path()) as f:
                j = json.load(f)
        except Exception:
            return
        if abs(j.get("track_len", L) - L) > 5:
            return                             # different layout under the same name
        self.sector_marks = {1: j.get("s1", []), 2: j.get("s2", [])}
        self.pit_entry_marks = j.get("pit_entry", [])
        self.pit_exit_marks = j.get("pit_exit", [])
        if j.get("x") and len(j["x"]) == BINS:
            self.sx, self.sz = np.array(j["x"], float), np.array(j["z"], float)
            self.n = np.ones(BINS) * np.array(j.get("valid", [1] * BINS), float)
        if j.get("z_sign") in (1, -1):
            self.z_saved = int(j["z_sign"])
        if j.get("lat") and len(j["lat"]) == BINS:
            self.slat = np.array(j["lat"], float) * self.n
        turns = j.get("turns")
        if self.corners_from_file and not j.get("turns_checked"):
            turns = None                       # official numbers, and nobody has said the file's are better
        if turns:
            self.corners = [(float(t["dist"]), str(t["label"])) for t in turns if t.get("label")]
            self.corners_from_file = True      # keep saved labels stable so edits stick

    def save(self):
        if not self.name:
            return None
        os.makedirs(self.folder, exist_ok=True)
        x, z, ok = self.outline()
        prev = {}
        try:
            with open(self._path()) as f:
                prev = json.load(f)
        except Exception:
            pass
        out = {
            "track": self.name, "track_len": self.L,
            "s1": [round(v, 1) for v in self.sector_marks[1][-25:]],
            "s2": [round(v, 1) for v in self.sector_marks[2][-25:]],
            "pit_entry": [round(v, 1) for v in self.pit_entry_marks[-25:]],
            "pit_exit": [round(v, 1) for v in self.pit_exit_marks[-25:]],
            "x": [round(float(v), 2) for v in x] if x is not None else [],
            "z": [round(float(v), 2) for v in z] if z is not None else [],
            "valid": [int(v) for v in ok] if ok is not None else [],
            "lat": [round(float(v), 2) for v in self.lat_mean()],
            "z_sign": self.z_sign_found(),
            "turns_note": "Edit labels to match the official circuit map. Delete a row to drop a kink; "
                          "set turns_checked to true once done.",
            "turns_checked": prev.get("turns_checked", False),
            "turns": (prev.get("turns") if prev.get("turns_checked") or not self.corners_from_file else None) or [{"label": lab, "dist": round(d, 1)} for d, lab in self.corners],
        }
        with open(self._path(), "w") as f:
            json.dump(out, f, indent=1)
        return self._path()

    # -- learning
    def update(self, snap):
        L = self.L
        for c in snap.cars:
            p = self._prev.get(c.id)
            on_road = not c.track_edge or abs(c.path_lat) <= abs(c.track_edge)   # off the road bends the outline
            if not c.in_lane and not c.in_garage and on_road and c.speed > 15 and 0 <= c.lap_dist < L:
                b = int(c.lap_dist / L * BINS) % BINS
                if self.n[b] < 50:
                    self.sx[b] += c.pos[0]
                    self.sz[b] += c.pos[1]
                    self.slat[b] += c.path_lat
                    self.n[b] += 1
                    self._dirty += 1
                self._orient(c, b)
            if p is not None:
                psec, plane, pdist = p
                if psec == 1 and c.sector == 2 and not c.in_lane:
                    self.sector_marks[1].append(c.lap_dist)
                elif psec == 2 and c.sector == 3 and not c.in_lane:
                    self.sector_marks[2].append(c.lap_dist)
                if c.in_lane and not plane and c.speed > 5:
                    self.pit_entry_marks.append(pdist)
                elif plane and not c.in_lane:
                    self.pit_exit_marks.append(c.lap_dist)
            self._prev[c.id] = (c.sector, c.in_lane, c.lap_dist)
        if not self.corners_from_file and self._dirty - self._last_detect > 400:
            self._last_detect = self._dirty
            self.detect_corners()

    # -- orientation
    # The map draws world x to the right. Whether world z then points up or down the map depends on the
    # handedness of the game's world, which nothing in the data states. mPathLateral says it: it is + to the
    # right of travel. A car right of the field's average line must sit right of it on the map too, so the
    # sign of (sideways offset on the map) x (offset in mPathLateral) over many samples settles it.
    ORIENT_MIN = 300                       # samples before trusting the evidence
    ORIENT_MAX = 5000

    def lat_mean(self):
        return np.where(self.n > 0, self.slat / np.maximum(self.n, 1), 0.0)

    def _orient(self, c, b):
        if self.hand_n >= self.ORIENT_MAX or self.n[b] < 5 or not c.path_lat:
            return
        nb = self.n
        i, j = (b - 3) % BINS, (b + 3) % BINS
        if nb[i] == 0 or nb[j] == 0:
            return
        cx, cz = self.sx[b] / nb[b], self.sz[b] / nb[b]
        tx = self.sx[j] / nb[j] - self.sx[i] / nb[i]
        tz = self.sz[j] / nb[j] - self.sz[i] / nb[i]
        t = float(np.hypot(tx, tz))
        if t < 1e-6:
            return
        side = (tx * (c.pos[1] - cz) - tz * (c.pos[0] - cx)) / t    # + = left of travel with z up
        dlat = c.path_lat - self.slat[b] / nb[b]                    # + = right of the field's line
        if abs(dlat) < 0.5 or abs(side) > 40:
            return
        self.hand += float(np.clip(side * dlat, -25.0, 25.0))
        self.hand_n += 1

    def z_sign_found(self):
        """+1 world z up the map, -1 down; None until the evidence is clear."""
        if self.hand_n < self.ORIENT_MIN or abs(self.hand) < 2.0 * self.hand_n ** 0.5:
            return self.z_saved
        return 1 if self.hand < 0 else -1

    @property
    def z_sign(self):
        """The orientation to draw with: found, else saved, else z up (LMU's world is left-handed, y up)."""
        return self.z_sign_found() or 1

    # -- derived
    def coverage(self):
        return float(np.mean(self.n > 0))

    def outline(self):
        ok = self.n > 0
        if ok.sum() < BINS * 0.6:
            return None, None, None
        idx = np.arange(BINS)
        x = np.where(ok, self.sx / np.maximum(self.n, 1), np.nan)
        z = np.where(ok, self.sz / np.maximum(self.n, 1), np.nan)
        x = np.interp(idx, idx[ok], x[ok], period=BINS)
        z = np.interp(idx, idx[ok], z[ok], period=BINS)
        # few cars drive the middle of the road, so a lap of averages wanders and has spikes where one went
        # wide: take the odd ones out, then move each place back across the road by how far off centre they ran
        x, z = _median(x, 9), _median(z, 9)
        zs = self.z_sign_found()
        if zs is not None:
            tx, tz = np.gradient(_smooth(x, 9)), np.gradient(_smooth(z, 9)) * zs
            t = np.maximum(np.hypot(tx, tz), 1e-6)
            lat = np.interp(idx, idx[ok], np.clip(self.lat_mean()[ok], -15.0, 15.0), period=BINS)
            lat = _smooth(_median(lat, 15), 9)
            x, z = x - lat * tz / t, z + lat * tx / t * zs
        for _ in range(2):
            x, z = _smooth(x, 5), _smooth(z, 5)
        return x, z, ok

    def detect_corners(self, min_radius=320.0, min_sep=70.0):
        """Corners are curvature peaks along the outline, numbered from the start line."""
        x, z, _ = self.outline()
        if x is None:
            return
        ds = self.L / BINS
        w = max(3, int(25 / ds)) | 1                   # ~25 m smoothing
        k = np.ones(w) / w

        def sm(a):
            p = np.r_[a[-w:], a, a[:w]]
            return np.convolve(p, k, "same")[w:-w]
        xs, zs = sm(x), sm(z)
        dx, dz = np.gradient(xs, ds), np.gradient(zs, ds)
        hd = np.unwrap(np.arctan2(dz, dx))
        hd = np.r_[hd, hd[:1] + (hd[-1] - hd[0]) + (hd[1] - hd[0])]
        curv = np.diff(hd) / ds
        curv = sm(curv)
        a = np.abs(curv)
        thr = 1.0 / min_radius
        sep = int(min_sep / ds)
        peaks = []
        for i in range(BINS):
            if a[i] < thr:
                continue
            lo, hi = i - sep // 2, i + sep // 2
            win = np.take(a, range(lo, hi + 1), mode="wrap")
            if a[i] >= win.max():
                if not peaks or (i - peaks[-1]) > sep:
                    peaks.append(i)
        self.corners = [((i + 0.5) * ds, f"T{n}") for n, i in enumerate(peaks, 1)]

    def sectors(self):
        out = []
        for s in (1, 2):
            v = self.sector_marks[s][-25:]
            if len(v) >= 2:
                out.append((median(v), f"S{s}"))
        return out

    def pit_entry(self):
        v = self.pit_entry_marks[-25:]
        return median(v) if v else None

    def pit_exit(self):
        v = self.pit_exit_marks[-25:]
        return median(v) if v else None
