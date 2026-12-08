"""Track geometry from LMU's own telemetry: the centre line, both edges and the corner apexes.

LMU records, with every lap, two channels taken from the circuit's own AI path:
  - Path Lateral: the car's offset from the track's centre path in metres, + to the right of travel;
  - Track Edge: the distance from that centre path to the track edge on the side the car is on (same sign).
Lap Dist is measured along the same centre path. So moving each sample back by Path Lateral gives a point on
the centre line at that lap distance, whoever drove and wherever they placed the car. Laps from different
sessions agree to about 0.1 m (checked on Algarve and Spa). The median over several laps is the centre line;
Track Edge on each side, wherever a car has been on that side, gives the two half-widths.

Apexes are the points of tightest curvature along the centre line, so they do not depend on a driver's line.
"""
import warnings
from typing import Dict, List, Optional, Sequence, Tuple

import numpy as np

STEP = 5.0                  # metres between centre-line points
VERSION = 1


def _smooth(v: np.ndarray, n: int) -> np.ndarray:
    """Moving average over n points on a closed lap (wraps round the start/finish line)."""
    if n <= 1 or len(v) < n:
        return v
    k = np.ones(n) / n
    pad = n // 2
    w = np.concatenate([v[-pad:], v, v[:pad]])
    return np.convolve(w, k, "valid")[:len(v)]


def _fill(v: np.ndarray) -> np.ndarray:
    """Fill NaN gaps by interpolation round the closed lap; all NaN stays NaN."""
    ok = ~np.isnan(v)
    if ok.all() or not ok.any():
        return v
    i = np.arange(len(v))
    n = len(v)
    xi = np.concatenate([i[ok] - n, i[ok], i[ok] + n])
    yi = np.tile(v[ok], 3)
    return np.interp(i, xi, yi)


def _lap_on_grid(tr: dict, grid: np.ndarray):
    """One lap's centre line (x, y), lateral offset and |edge| on the distance grid, or None."""
    need = ("x", "y", "d", "lateral", "edge")
    if any(k not in tr for k in need):
        return None
    x, y, d, lat, edge = (np.asarray(tr[k], float) for k in need)
    ok = ~(np.isnan(x) | np.isnan(y) | np.isnan(d) | np.isnan(lat) | np.isnan(edge))
    if ok.sum() < 50:
        return None
    x, y, d, lat, edge = x[ok], y[ok], d[ok], lat[ok], edge[ok]
    o = np.argsort(d, kind="stable")
    x, y, d, lat, edge = x[o], y[o], d[o], lat[o], edge[o]
    keep = np.concatenate([[True], np.diff(d) > 0.05])        # Lap Dist must rise for interpolation
    x, y, d, lat, edge = x[keep], y[keep], d[keep], lat[keep], edge[keep]
    if len(d) < 50:
        return None
    tx, ty = np.gradient(x), np.gradient(y)
    n = np.hypot(tx, ty) + 1e-9
    lx, ly = -ty / n, tx / n                                    # left of travel
    cx, cy = x + lat * lx, y + lat * ly                         # + lateral is right of centre: step back left
    inside = (grid >= d[0]) & (grid <= d[-1])
    gx = np.where(inside, np.interp(grid, d, cx), np.nan)
    gy = np.where(inside, np.interp(grid, d, cy), np.nan)
    gl = np.where(inside, np.interp(grid, d, lat), np.nan)
    ge = np.where(inside, np.interp(grid, d, np.abs(edge)), np.nan)
    return gx, gy, gl, ge


def build(traces: Sequence[dict], L: float) -> Optional[Dict]:
    """The centre line, edges and curvature on a 5 m grid from LMU lap traces of one layout, or None when the
    traces carry no Path Lateral / Track Edge."""
    if not L or L < 500:
        return None
    grid = np.arange(0.0, float(L), STEP)
    laps = [g for g in (_lap_on_grid(t, grid) for t in traces) if g is not None]
    if not laps:
        return None
    X = np.array([g[0] for g in laps])
    Y = np.array([g[1] for g in laps])
    LAT = np.array([g[2] for g in laps])
    E = np.array([g[3] for g in laps])
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)          # all-NaN columns: filled below
        cx = _fill(np.nanmedian(X, axis=0))
        cy = _fill(np.nanmedian(Y, axis=0))
        # the edge on each side, from the laps that were on that side there (half a metre off centre)
        with np.errstate(invalid="ignore"):
            rw = np.nanmedian(np.where(LAT > 0.5, E, np.nan), axis=0)
            lw = np.nanmedian(np.where(LAT < -0.5, E, np.nan), axis=0)
    if np.isnan(cx).all():
        return None
    lw, rw = _fill(lw), _fill(rw)
    if np.isnan(lw).all():
        lw = rw.copy()
    if np.isnan(rw).all():
        rw = lw.copy()
    if np.isnan(lw).all():
        lw = rw = np.full(len(grid), 7.0)
    lw, rw = _smooth(lw, 5), _smooth(rw, 5)
    cx, cy = _smooth(cx, 3), _smooth(cy, 3)
    # left normal of the centre line
    tx = np.roll(cx, -1) - np.roll(cx, 1)
    ty = np.roll(cy, -1) - np.roll(cy, 1)
    n = np.hypot(tx, ty) + 1e-9
    nx, ny = -ty / n, tx / n
    # curvature (1/m), + for a right-hand bend like the steering channel; heading over +-10 m, smoothed over 25 m
    h = np.unwrap(np.arctan2(ty, tx))
    k = -np.gradient(h, STEP)
    k = _smooth(k, 5)
    return {
        "version": VERSION, "L": float(L), "laps": len(laps),
        "d": grid, "x": cx, "y": cy, "lw": lw, "rw": rw,
        "lx": cx + lw * nx, "ly": cy + lw * ny, "rx": cx - rw * nx, "ry": cy - rw * ny,
        "k": k,
    }


def apexes(geo: Dict, min_k: float = 1.0 / 400.0) -> List[Tuple[float, float]]:
    """[(distance, curvature)] at every local maximum of |curvature| over +-30 m tighter than min_k
    (a 400 m radius). Curvature + is a right-hand bend."""
    k = geo["k"]
    a = np.abs(k)
    n = len(a)
    w = int(round(30.0 / STEP))
    out = []
    for i in range(n):
        if a[i] < min_k:
            continue
        idx = [(i + j) % n for j in range(-w, w + 1)]
        if a[i] >= a[idx].max() and not (out and abs(geo["d"][i] - out[-1][0]) < 2 * STEP):
            out.append((float(geo["d"][i]), float(k[i])))
    return out


def snap(turns: Sequence[Tuple[float, str]], geo: Dict, reach: float = 50.0) -> List[Tuple[float, str]]:
    """Move each turn to the apex of its bend: the nearest curvature peak within reach metres that bends the
    same way as the centre line does at the turn's given distance. A turn with no such peak (a crest, the
    middle of a long arc), or whose peak another turn already took, stays where it is."""
    peaks = apexes(geo)
    d, k, L = geo["d"], geo["k"], geo["L"]
    taken = set()
    out = []
    for td, lab in turns:
        sign = np.sign(np.interp(td % L, d, k))
        best = None
        for j, (pd, pk) in enumerate(peaks):
            gap = abs((pd - td + L / 2) % L - L / 2)
            if gap <= reach and np.sign(pk) == sign and j not in taken and (best is None or gap < best[0]):
                best = (gap, j, pd)
        if best is not None:
            taken.add(best[1])
            out.append((best[2], lab))
        else:
            out.append((float(td), lab))
    return out


def half_width(geo: Dict) -> float:
    """The widest half-width round the lap (95th percentile), for keeping labels clear of the track."""
    return float(np.percentile(np.maximum(geo["lw"], geo["rw"]), 95))


def to_json(geo: Dict) -> Dict:
    return {k: (np.round(v, 3).tolist() if isinstance(v, np.ndarray) else v) for k, v in geo.items()}


def from_json(js: Dict) -> Optional[Dict]:
    if not js or js.get("version") != VERSION:
        return None
    return {k: (np.asarray(v, float) if isinstance(v, list) else v) for k, v in js.items()}
