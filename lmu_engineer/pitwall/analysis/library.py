"""Session library: every past session the Analysis workspace can open.

Sources:
  - LMU's own telemetry folder, read where it is (copied privately before opening);
  - sessions/imported/: team-mates' LMU files added by hand;
  - sessions/kept/: copies of LMU files tagged Keep, so they survive LMU tidying its folder;
  - sessions/recorded/: the tool's own recordings (field data, engineer-seat telemetry).

A small summary of each file is kept in sessions/index/ and rebuilt only when the file changes.
An LMU file and a tool recording of the same session are shown as one entry.
"""
import datetime as dt
import hashlib
import json
import os
import shutil
from collections import OrderedDict
from typing import Dict, List, Optional

from pitwall.analysis import lmu_files
from pitwall.game import recorder


def _parse_utc(s):
    try:
        return dt.datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=dt.timezone.utc).timestamp()
    except Exception:
        return None


def common_origin(origin):
    """One map origin for every LMU file: the game projects every circuit around lat 60, lon 0, so laps
    from different files line up exactly (a per-file origin rounded to 0.01 deg could shift one by 1 km)."""
    if origin and abs(origin[0] - 60.0) < 1.0 and abs(origin[1]) < 1.0:
        return [60.0, 0.0]
    return origin


def norm_track(t):
    return "".join(c for c in (t or "").lower() if c.isalnum())


class Entry:
    """One session: an LMU file, a tool recording, or both."""

    def __init__(self, lmu=None, rec=None):
        self.lmu: Optional[dict] = lmu
        self.rec: Optional[dict] = rec

    @property
    def main(self) -> dict:
        return self.lmu or self.rec

    @property
    def id(self):
        return self.main["file"]

    @property
    def start_ts(self):
        return _parse_utc(self.main.get("start", "")) or 0.0

    def label(self):
        m = self.main
        when = m.get("start", "")[:16].replace("T", " ")
        return f"{when}  {m['type']}  {m['track']}  {m.get('car', '')}"

    def sources(self):
        out = []
        if self.lmu:
            folder = os.path.basename(os.path.dirname(self.lmu["path"]))
            out.append("recorded live" if self.lmu.get("recorded_by") else
                       {"imported": "imported", "kept": "kept"}.get(folder, "LMU"))
        if self.rec:
            out.append("tool")
        return " + ".join(out)


class Library:
    def __init__(self, root, lmu_dir=None):
        self.root = os.path.join(root, "sessions")
        self.lmu_dir = lmu_dir or lmu_files.DEFAULT_DIR
        self.dirs = {k: os.path.join(self.root, k) for k in ("recorded", "imported", "kept", "index", "cache")}
        for d in self.dirs.values():
            os.makedirs(d, exist_ok=True)
        self.tags_path = os.path.join(self.root, "tags.json")
        self.tags: Dict[str, dict] = self._load_tags()
        self.summaries: Dict[str, dict] = {}       # path -> summary
        self.errors: Dict[str, str] = {}
        self._open: "OrderedDict[str, lmu_files.LmuFile]" = OrderedDict()
        self.entries: List[Entry] = []

    # ------------------------------------------------------------------ files
    def files(self) -> List[str]:
        out = []
        if lmu_files.available():
            names = set()
            for p in lmu_files.find_files(self.lmu_dir):
                names.add(os.path.basename(p))
                out.append(p)
            for p in lmu_files.find_files(self.dirs["imported"]):
                out.append(p)
            for p in lmu_files.find_files(self.dirs["kept"]):
                if os.path.basename(p) not in names:      # the game's copy is gone: use ours
                    out.append(p)
        try:
            out += sorted(os.path.join(self.dirs["recorded"], n) for n in os.listdir(self.dirs["recorded"])
                          if n.endswith(".sqlite"))
        except OSError:
            pass
        return out

    def _index_path(self, path):
        h = hashlib.sha1(os.path.abspath(path).lower().encode()).hexdigest()[:16]
        return os.path.join(self.dirs["index"], f"{h}.json")

    def cached(self, path) -> Optional[dict]:
        try:
            st = os.stat(path)
            with open(self._index_path(path)) as f:
                s = json.load(f)
        except Exception:
            return None
        if s.get("size") != st.st_size or s.get("mtime") != int(st.st_mtime) or s.get("version") != lmu_files.SUMMARY_VERSION:
            return None
        return s

    def pending(self) -> List[str]:
        """Files without an up-to-date summary in memory."""
        out = []
        for p in self.files():
            s = self.summaries.get(p)
            try:
                st = os.stat(p)
            except OSError:
                continue
            if s is None or s.get("size") != st.st_size or s.get("mtime") != int(st.st_mtime):
                c = self.cached(p)
                if c is not None:
                    self.summaries[p] = c
                else:
                    out.append(p)
        return out

    def index_one(self, path) -> Optional[dict]:
        try:
            if path.endswith(".sqlite"):
                s = recorder.summarise(path)
            else:
                f = lmu_files.LmuFile(path, self.dirs["cache"])
                try:
                    s = f.summarise()
                finally:
                    f.close()
                self._drop_cache_copy(path)
        except Exception as e:                 # a file the game is still writing, or damaged
            self.errors[path] = repr(e)
            return None
        s["version"] = lmu_files.SUMMARY_VERSION
        self.summaries[path] = s
        self.errors.pop(path, None)
        try:
            with open(self._index_path(path), "w") as f:
                json.dump(s, f)
        except Exception:
            pass
        return s

    def _drop_cache_copy(self, path):
        for n in os.listdir(self.dirs["cache"]):
            if n.endswith("_" + os.path.basename(path)) and path not in self._open:
                try:
                    os.remove(os.path.join(self.dirs["cache"], n))
                except OSError:
                    pass

    # ------------------------------------------------------------------ entries
    def rebuild(self) -> List[Entry]:
        live = set(self.files())
        for p in list(self.summaries):
            if p not in live:
                del self.summaries[p]
        lmu = [s for s in self.summaries.values() if s["source"] == "lmu"]
        rec = [s for s in self.summaries.values() if s["source"] == "tool"]
        entries = []
        used = set()
        for s in lmu:
            e = Entry(lmu=s)
            m = self._match(s, rec, used)
            if m is not None:
                e.rec = m
                used.add(m["path"])
            entries.append(e)
        for s in rec:
            if s["path"] not in used:
                entries.append(Entry(rec=s))
        entries.sort(key=lambda e: e.start_ts, reverse=True)
        self.entries = entries
        return entries

    @staticmethod
    def _match(s, recs, used):
        """The tool recording of the same session: same track, and the session clocks line up."""
        t = _parse_utc(s.get("start", ""))
        if t is None:
            return None
        zero = t - (s.get("t_first") or 0.0)            # wall time at session ET 0
        best = None
        names = {norm_track(s["track"]), norm_track(s.get("layout"))}    # the live data gives the layout's name
        for r in recs:
            if r["path"] in used or norm_track(r["track"]) not in names:
                continue
            rz = (r.get("start_wall") or 0.0) - (r.get("t_first") or 0.0)
            diff = abs(rz - zero)
            if diff < 90 and (best is None or diff < best[0]):
                best = (diff, r)
        return best[1] if best else None

    def venue(self, layout):
        """The place LMU's own files give for a layout, which is all the live data names."""
        return next((s["track"] for s in self.summaries.values()
                     if s.get("layout") and norm_track(s["layout"]) == norm_track(layout)), layout)

    def entry(self, eid) -> Optional[Entry]:
        return next((e for e in self.entries if e.id == eid), None)

    # ------------------------------------------------------------------ tags
    def _load_tags(self):
        try:
            with open(self.tags_path) as f:
                return json.load(f)
        except Exception:
            return {}

    def save_tags(self):
        tmp = self.tags_path + ".tmp"
        with open(tmp, "w") as f:
            json.dump(self.tags, f, indent=1)
        os.replace(tmp, self.tags_path)

    def tag(self, eid) -> dict:
        return self.tags.setdefault(eid, {"keep": False, "notes": "", "ref_runs": []})

    def set_reference(self, eid, run, on):
        t = self.tag(eid)
        runs = set(t.get("ref_runs", []))
        (runs.add if on else runs.discard)(int(run))
        t["ref_runs"] = sorted(runs)
        self.save_tags()

    def reference_runs(self, track=None) -> List[tuple]:
        """[(entry, run)] tagged as race reference, optionally at one track."""
        out = []
        for e in self.entries:
            for r in self.tags.get(e.id, {}).get("ref_runs", []):
                if track is None or norm_track(e.main["track"]) == norm_track(track):
                    out.append((e, r))
        return out

    def keep(self, eid, on=True):
        e = self.entry(eid)
        t = self.tag(eid)
        t["keep"] = bool(on)
        if on and e and e.lmu and not e.lmu["path"].startswith(self.dirs["kept"]):
            dst = os.path.join(self.dirs["kept"], os.path.basename(e.lmu["path"]))
            if not os.path.exists(dst):
                shutil.copyfile(e.lmu["path"], dst)
        self.save_tags()

    def import_files(self, paths) -> List[str]:
        done = []
        for p in paths:
            if not p.lower().endswith(".duckdb"):
                continue
            dst = os.path.join(self.dirs["imported"], os.path.basename(p))
            if os.path.abspath(p) != os.path.abspath(dst):
                shutil.copyfile(p, dst)
            done.append(dst)
        return done

    # ------------------------------------------------------------------ traces
    def trace(self, entry: Entry, lap: dict) -> Optional[dict]:
        """A lap trace from the best source: LMU's file, else the engineer-seat recording."""
        if entry.lmu is not None:
            f = self._lmu(entry.lmu["path"])
            if f is not None:
                return f.lap_trace(lap, entry.lmu["L"], common_origin(entry.lmu.get("origin")))
        if entry.rec is not None and entry.rec.get("has_trace"):
            return recorder.own_trace(entry.rec["path"], lap, entry.rec["L"])
        return None

    def _lmu(self, path):
        f = self._open.get(path)
        if f is None:
            try:
                f = lmu_files.LmuFile(path, self.dirs["cache"])
            except Exception as e:
                self.errors[path] = repr(e)
                return None
            self._open[path] = f
            while len(self._open) > 6:
                old_path, old = self._open.popitem(last=False)
                old.close()
                self._drop_cache_copy(old_path)
        self._open.move_to_end(path)
        return f

    def lmu_file(self, entry: Entry):
        return self._lmu(entry.lmu["path"]) if entry.lmu else None

    def close(self):
        for p, f in list(self._open.items()):
            f.close()
            self._drop_cache_copy(p)
        self._open.clear()
