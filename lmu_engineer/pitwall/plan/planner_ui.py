"""Race setup, Stint plan and Car setup tabs, and the hub that ties the plan to live data.

PlannerHub owns the Plan: it loads and autosaves the race file, fills settings from the game
and from measurements, turns line crossings into lap log rows, records each stop's actual
figures (locking the finished stint), keeps the replan suggestion current and exports the
workbook at every stop and at the flag. The tabs only read and edit the plan through it.
"""
import json
import os
import re
import threading
import time
from typing import Dict, Optional

from pyqtgraph.Qt import QtCore, QtGui, QtWidgets

from pitwall.plan import planner as P
from pitwall.plan import planner_xlsx as X
from pitwall.plan import race_data as RD

BG, PANEL, FG, DIM = "#0f1318", "#171c23", "#d5dbe3", "#7d8794"
AMBER, RED, GREEN, BLUE = "#f5a524", "#e5484d", "#30a46c", "#4cc2ff"
LOCKED_BG = "#1b2129"
SRC_TEXT = {P.SRC_GAME: ("game", BLUE), P.SRC_MEASURED: ("measured", GREEN), P.SRC_PRACTICE: ("practice", GREEN),
            P.SRC_REFERENCE: ("stint data", GREEN), P.SRC_LAP104: ("104% pace", BLUE),
            P.SRC_CAR: ("car data", BLUE),
            P.SRC_YOU: ("you", FG), P.SRC_IMPORT: ("imported", FG), P.SRC_DEFAULT: ("", DIM)}
AUTO_KEYS = {"duration_s", "tank_l", "pit_loss_s", "refuel_lps", "tyre_s", "driver_s", "fuel_per_lap",
             "ve_per_lap", "start_lap_s"}
WEATHER = ["Dry", "Cloudy", "Light rain", "Rain", "Heavy rain"]


def _item(text="", editable=False, colour=None, align=None, bg=None):
    it = QtWidgets.QTableWidgetItem(text)
    flags = QtCore.Qt.ItemIsSelectable | QtCore.Qt.ItemIsEnabled
    if editable:
        flags |= QtCore.Qt.ItemIsEditable
    it.setFlags(flags)
    if colour:
        it.setForeground(QtGui.QColor(colour))
    if bg:
        it.setBackground(QtGui.QColor(bg))
    if align is not None:
        it.setTextAlignment(align)
    return it


def _same(a, b):
    """True when two table items would look and behave the same."""
    return (a.text() == b.text() and a.flags() == b.flags() and a.foreground() == b.foreground()
            and a.background() == b.background() and a.toolTip() == b.toolTip()
            and (not (b.flags() & QtCore.Qt.ItemIsUserCheckable) or a.checkState() == b.checkState())
            and a.data(QtCore.Qt.UserRole) == b.data(QtCore.Qt.UserRole)
            and a.data(QtCore.Qt.UserRole + 1) == b.data(QtCore.Qt.UserRole + 1))


def _put(table, r, c, it):
    """setItem only when the cell changes: setting items is slow, and it resets an open editor."""
    old = table.item(r, c)
    if old is not None and _same(old, it):
        return False
    table.setItem(r, c, it)
    table.setProperty("dirty", True)
    return True


def _fit(table):
    """Size the columns to their contents once, after a refresh that changed something."""
    if table.property("dirty"):
        table.setProperty("dirty", False)
        table.resizeColumnsToContents()


def _f(v, fmt="{:.1f}"):
    return "-" if v is None else fmt.format(v)


def _num(text):
    try:
        return float(str(text).strip().replace(",", "."))
    except ValueError:
        return None


# ====================================================================== hub

class PlannerHub(QtCore.QObject):
    changed = QtCore.pyqtSignal()          # plan structure or values changed (tabs refresh)
    message = QtCore.pyqtSignal(str)

    def __init__(self, root, headless=False):
        super().__init__()
        self.root = root
        self.races_dir = os.path.join(root, "races")
        self.setups_dir = os.path.join(root, "setups")
        self.template = X.TEMPLATE
        self.entry_models = dict             # () -> {entry name: LMU model} (set by the app)
        self._tank_seen = None               # (entry, litres) last remembered from the game
        self.headless = headless
        self.plan = P.Plan()
        self.setups: Dict[str, dict] = {}
        self.session_setups: Dict[str, dict] = {}   # read-only, from LMU's files (set by the app)
        self.setups_key = ""
        self.stops = P.StopObserver()
        self.sug: Optional[P.Suggestion] = None
        self.live: Optional[P.Live] = None
        self.session_kind = ""               # "race", "practice" or ""
        self.cur_stint = 0
        self.entry = None                    # (et, lap_dist) when my car entered the lane
        self.prev_lane = None
        self._race_key = None                # (session id, session time) at the last race tick
        self._waiting, self._green_et = False, None    # race not yet green; the game's clock when it went green
        self.entry_stint = 0                 # the stint the last visit to the pit lane ended
        self._on_track = False               # my car has been out on track in this race
        self.exported_end = False
        self.export_note = ""
        self.events = {}                     # lap number -> LapEvent (Excel live-write status)
        self._last_sug = 0.0
        self._export_busy = False
        if not headless:
            races = P.list_races(self.races_dir)
            if races:
                try:
                    self.open(races[0])
                except Exception as e:
                    self.message.emit(f"Could not open {races[0]}: {e}")
        self._load_setups()
        self.timer = QtCore.QTimer(self)
        self.timer.timeout.connect(self._autosave)
        self.timer.start(1000)

    # ------------------------------------------------------------------ files
    def _autosave(self):
        if self.headless or not self.plan.dirty:
            return
        if not self.plan.path:
            name = P.race_filename(self.plan.track or "race", self.plan.get("duration_s"))
            self.plan.path = P.unique_path(self.races_dir, name)
        try:
            self.plan.save()
        except Exception as e:
            self.message.emit(f"Autosave failed: {e}")

    def rename(self, name):
        """Rename the open race file (and its exported workbook). Returns the new path; raises ValueError
        with the reason when the name cannot be used."""
        name = (name or "").strip()
        if name.lower().endswith(".json"):
            name = name[:-5]
        safe = "".join(ch if (ch.isalnum() or ch in " -_.()&+,") else "_" for ch in name).strip(" .")
        if not safe:
            raise ValueError("A race file needs a name.")
        if self.headless:
            raise ValueError("Race files are not saved in this run.")
        self.plan.dirty = True
        self._autosave()                         # a plan never saved yet gets its file first
        old = self.plan.path
        new = os.path.join(self.races_dir, safe + ".json")
        if os.path.abspath(new) == os.path.abspath(old):
            return old
        if os.path.exists(new) and not os.path.samefile(new, old):     # (same file: only the case changes)
            raise ValueError(f"There is already a race file called {safe}.")
        os.replace(old, new)
        self.plan.path = new
        note = ""
        old_x, new_x = os.path.splitext(old)[0] + ".xlsx", os.path.splitext(new)[0] + ".xlsx"
        if os.path.exists(old_x) and (not os.path.exists(new_x) or os.path.samefile(old_x, new_x)):
            try:
                os.replace(old_x, new_x)
            except OSError:
                note = " (its workbook is open elsewhere, so it keeps its old name)"
        self.message.emit(f"Renamed {os.path.basename(old)} to {os.path.basename(new)}{note}")
        self.changed.emit()
        return new

    def open(self, path):
        self._autosave()
        self.plan = P.Plan.load(path)
        self.cur_stint = 0
        self.exported_end = False
        self.events = {}
        self._load_setups()
        if not self.plan.get("tank_l"):
            self._offer_tank()                   # it may have been learned since this file was saved
        self.recompute(force=True)
        self.changed.emit()

    def new_race(self, track=None, car=None):
        """A new race seeded from the latest race at this track and car (or from the current plan)."""
        self._autosave()
        track = track if track is not None else self.plan.track
        car = car if car is not None else self.plan.car
        src = None
        latest = P.latest_for(self.races_dir, track, car) if track else None
        if latest:
            try:
                src = P.Plan.load(latest)
            except Exception:
                src = None
        base = src or self.plan
        p = base.seeded_copy() if (base.stints and (base.track == track or not track)) else P.Plan()
        if base is not self.plan and base.track != track:
            p = P.Plan()
        if track and track != p.track:
            p.layout = RD.layout_for(track)
        p.track, p.car = track or p.track, car or p.car
        p.dirty = True
        self.plan = p
        self.cur_stint = 0
        self.exported_end = False
        self.events = {}
        self._load_setups()
        self._autosave()
        self.recompute(force=True)
        self.changed.emit()
        self.message.emit(f"New race file {os.path.basename(self.plan.path or '')}"
                          + (f", seeded from {os.path.basename(latest)}" if latest else ""))

    def import_xlsx(self, path):
        p, setups, warn = X.import_xlsx(path)
        p.track, p.car, p.klass = self.plan.track, self.plan.car, self.plan.klass
        p.dirty = True
        self._autosave()
        self.plan = p
        for k, v in setups.items():
            self.setups[k] = v
        self.save_setups()
        self._autosave()
        self.recompute(force=True)
        self.changed.emit()
        for w in warn:
            self.message.emit(w)
        self.message.emit(f"Imported {os.path.basename(path)}")

    def export_path(self):
        if self.plan.path:
            return os.path.splitext(self.plan.path)[0] + ".xlsx"
        return os.path.join(self.races_dir, os.path.splitext(
            P.race_filename(self.plan.track or "race", self.plan.get("duration_s")))[0] + ".xlsx")

    def export(self, path=None, why="", background=True):
        """Fill a copy of the workbook template. In the background so the screen never stalls."""
        path = path or self.export_path()
        snap = P.Plan.from_json(json.loads(json.dumps(self.plan.to_json())))
        setups = json.loads(json.dumps(self.setups))

        def run():
            try:
                warn = X.export(snap, path, setups, self.template)
                self.export_note = f"Exported {os.path.basename(path)} {time.strftime('%H:%M:%S')}" \
                    + (f" ({why})" if why else "") + ("; " + "; ".join(warn) if warn else "")
            except PermissionError:
                self.export_note = f"Export failed: {os.path.basename(path)} is open in Excel, close it and export again"
            except Exception as e:
                self.export_note = f"Export failed: {e}"
            self._export_busy = False
        if self._export_busy:
            return path
        self._export_busy = True
        if background and not self.headless:
            threading.Thread(target=run, daemon=True).start()
        else:
            run()
        return path

    # ------------------------------------------------------------------ setups (per track and car)
    def _setups_file(self):
        key = f"{self.plan.track or 'any'}|{self.plan.car or 'any'}"
        safe = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in key)[:150]
        return key, os.path.join(self.setups_dir, safe + ".json")

    def _load_setups(self):
        key, path = self._setups_file()
        if key == self.setups_key:
            return
        first = self.setups_key.startswith("any|") or self.setups_key == ""
        self.setups_key = key
        try:
            with open(path) as f:
                self.setups = json.load(f)
        except Exception:
            # setups typed before the track and car were known move with the plan to its first real key
            if not (first and self.setups):
                self.setups = {}
            else:
                self.save_setups()

    def save_setups(self):
        if self.headless:
            return
        _key, path = self._setups_file()
        os.makedirs(self.setups_dir, exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w") as f:
            json.dump(self.setups, f, indent=1)
        os.replace(tmp, path)

    # ------------------------------------------------------------------ circuit, class and car
    def set_layout(self, layout):
        """Race setup picked a layout: LMU's track name follows where known, and the 104% lap time for
        the class is offered as the start average lap (a figure typed for the old layout is let go)."""
        p = self.plan
        if layout == p.layout:
            return
        p.layout = layout
        if not RD.same_layout(p.track, "", p.track, layout) or not p.track:
            p.track = layout                     # replaced by LMU's own name when a session runs here
        self._offer_lap(fresh=True)
        self._load_setups()
        self.edited()

    def set_class(self, klass):
        p = self.plan
        if klass == p.klass:
            return
        p.klass = klass
        if p.car and p.car not in RD.cars(klass):
            p.car = ""
        self._name_car()
        self._offer_lap(fresh=True)
        self._offer_tank(fresh=True)
        self.edited()

    def set_car(self, car):
        p = self.plan
        car = (car or "").strip()
        if car == p.car:
            return
        p.car = car
        self._name_car()
        self._offer_tank(fresh=True)
        self._load_setups()
        self.edited()

    def _name_car(self):
        p = self.plan
        p.settings["car_name"] = " / ".join(x for x in (p.car, p.klass) if x)

    def _offer_lap(self, fresh=False):
        """The layout's 104% lap time for the class. fresh: the layout or class was just changed, so any
        figure for the old one (typed, measured or carried from the last race) is let go first."""
        self._offer("start_lap_s", RD.lap_104(self.plan.layout or RD.layout_for(self.plan.track), self.plan.klass),
                    P.SRC_LAP104, fresh)

    def _offer_tank(self, fresh=False):
        """The car's tank. fresh: the car or class was just changed, so the old car's figure is let go."""
        p = self.plan
        self._offer("tank_l", RD.tank(self.root, p.car, p.klass, self.entry_models()), P.SRC_CAR, fresh)

    def _offer(self, key, value, source, fresh):
        p = self.plan
        if fresh:
            p.reset_source(key)
            p.settings[key] = 0.0
        if value:
            p.offer(key, value, source)

    def learn_tank(self, litres, car=None):
        """Remember a tank for a car (default the plan's)."""
        if not self.headless:
            RD.learn_tank(self.root, car or self.plan.car, litres)

    def _game_tank(self, me, model, litres):
        """The game's tank for the car on track: remembered under that car, and used by the plan unless
        the plan is for a different car."""
        p, models = self.plan, self.entry_models()
        driven = RD.car_name(me.vehicle, me.klass, models)
        if self._tank_seen != (me.vehicle, litres):
            self._tank_seen = (me.vehicle, litres)
            self.learn_tank(litres, driven or me.vehicle)
        if p.car not in ("", model, me.vehicle):
            if p.klass and me.klass and RD.class_name(p.klass) != RD.class_name(me.klass):
                return
            planned = RD.car_name(p.car, me.klass, models)
            if planned and driven and planned != driven:
                return
        p.offer("tank_l", litres, P.SRC_GAME)

    # ------------------------------------------------------------------ edits from the tabs
    def edited(self):
        self.plan.dirty = True
        self.recompute(force=True)
        self.changed.emit()

    def recompute(self, force=False):
        now = time.time()
        if not force and now - self._last_sug < 2.0:
            return
        self._last_sug = now
        try:
            live = self.live if self.session_kind == "race" else None
            self.sug = self.plan.suggest(live)
        except Exception as e:                 # never let the suggestion take the screen down
            self.sug = None
            self.message.emit(f"Suggestion failed: {e}")

    # ------------------------------------------------------------------ live data
    def on_snapshot(self, snap, me, own, lap_rec, tracker, t_ref, line):
        """Called on every data tick with the engineered car (me may be None)."""
        ses = snap.session
        race = ses.is_race
        self.session_kind = "race" if race else ("qualifying" if ses.is_quali else "practice")
        if not race:
            self._race_key = None
        if me is None:
            return
        model = me.vehicle.split("#")[0].strip() or me.vehicle
        if self.plan.track and self.plan.track != ses.track                 and not RD.same_layout(self.plan.track, self.plan.layout, ses.track, ""):
            self.new_race(ses.track, model)          # another circuit: its own race file
        elif self.plan.laps:
            last = max(x.lap for x in self.plan.laps)
            if not race or me.laps + 3 < last:
                # the loaded race has been run: practice now, or a race that restarted from lap 0,
                # belongs to the next race, never into this file
                self.new_race(ses.track, model)
        if not self.plan.track or (self.plan.layout and self.plan.track == self.plan.layout):
            # a plan built offline gets LMU's own track name; one started here gets everything
            new = not self.plan.track
            self.plan.track = ses.track
            if new:
                self.plan.car, self.plan.klass = model, RD.class_name(me.klass)
                self._name_car()
            self.plan.layout = self.plan.layout or RD.layout_for(ses.track)
            self.plan.dirty = True
            self._offer_lap()
            self._offer_tank()
            self._load_setups()
        p = self.plan
        # settings from the game
        if not race or ses.before_green:
            self._waiting, self._green_et = bool(race), None
        elif self._waiting:
            self._waiting, self._green_et = False, ses.et
        if race and not ses.before_green and 0 < ses.end_et < 100 * 3600:
            # the session also holds the wait and formation lap before the green. An app started mid-race
            # did not see those, so a figure that differs by only that much is left alone
            length = float(round(ses.end_et - (self._green_et or 0.0)))
            if self._green_et is not None or not 0 < length - (p.get("duration_s") or 0) <= 900:
                p.offer("duration_s", length, P.SRC_GAME)
        tel = own is not None and own.source == "telemetry"
        if tel and own.fuel_cap:
            self._game_tank(me, model, float(own.fuel_cap))
        lane = tracker.lane_loss(me.klass)
        if lane:
            p.offer("pit_loss_s", round(lane, 1), P.SRC_MEASURED)
        if self.session_kind == "practice":          # feeds the expectations; qualifying pace does not
            f, v = lap_rec.per_lap("fuel_used")[0], lap_rec.per_lap("ve_used")[0]
            if f and not getattr(own, "fuel_est", False):
                p.offer("fuel_per_lap", round(f, 2), P.SRC_PRACTICE)
            if v:
                p.offer("ve_per_lap", round(v, 2), P.SRC_PRACTICE)
            t = lap_rec.ref_lap_time()
            if t:
                p.offer("start_lap_s", round(t, 3), P.SRC_PRACTICE)
        if not race:
            self.prev_lane = me.in_lane
            return
        lane_now = me.in_lane
        if self._race_key is None or self._race_key[0] != ses.session or ses.et < self._race_key[1] - 1.0:
            # a race begins (or the app joined it, or it restarted)
            self._on_track = False
            self.stops.reset()
            self.entry = self.prev_lane = None
            if not p.laps:
                self.cur_stint = 0
        self._race_key = (ses.session, ses.et)
        if ses.before_green:
            self._on_track = False
            self.stops.reset()
            self.entry = self.prev_lane = None
        elif not lane_now:
            self._on_track = True
        if not self._on_track:
            return                                   # in the garage or on the way to the grid: not a stop
        clock = P.race_clock(ses.et, ses.end_et, p.get("duration_s"), self._green_et)
        if getattr(me, "finish_status", 0) in (1, 2, 3):    # my race is run: the drive back in is not a stop
            if not self.exported_end and line.pending is None:
                self._finish(clock)
            return
        # stops of my car: actual figures, tyres, measured stop components
        stop = self.stops.update(clock, me, own)
        if not lane_now and self.entry is None:
            self.cur_stint = max(self.cur_stint, me.n_stops - p.pen_ticks())   # joined mid-race: the game's count
        if self.prev_lane is not None and lane_now and not self.prev_lane:
            self._pit_entry(clock, me)
        kind = P.penalty_kind(stop) if stop is not None else ""
        if kind:
            self._penalty(clock, me, line, stop, kind, t_ref, ses.track_len)
        elif stop is not None:
            self._pit_exit(clock, me, own, stop, t_ref, ses.track_len)
        self.prev_lane = lane_now
        if p.stints and p.stints[0].started_et is None and me.laps >= 1:
            p.stints[0].started_et = 0.0
            if me.driver and not p.stints[0].driver:
                p.stints[0].driver = me.driver
            p.dirty = True
        line.pen_ticks = lap_rec.pen_ticks = p.pen_ticks()
        # where the car is now, for the suggestion
        idx = min(self.cur_stint, len(p.stints) - 1)
        racing_done = sum(1 for x in p.laps if x.stint == idx + 1 and not x.kind)
        L = ses.track_len or 1.0
        self.live = P.Live(now=clock, stint=idx, racing_done=racing_done,
                           frac=min(max(me.lap_dist / L, 0.0), 1.0),
                           fuel=own.fuel if tel else None, ve=own.ve if tel else None,
                           in_lane=lane_now, out_lap=bool(line.started_in_lane and idx > 0),
                           owed_s=getattr(me, "n_penalties", 0) * float(p.get("pit_loss_s") or 0.0))
        self.recompute()
        # the flag falls for the leader: my last lap is still to come, so wait for it, but not for ever
        dur = p.get("duration_s") or 0
        if not self.exported_end and dur and clock > dur + 600:
            self._finish(clock)

    def _finish(self, et):
        """The car's race is over, its last lap logged: close the last stint, save and export once."""
        p = self.plan
        i = min(self.cur_stint, len(p.stints) - 1)
        s = p.stints[i]
        if not s.locked:
            s.ended_et, s.locked = et, True
            s.laps_done = sum(1 for x in p.stint_laps(i) if not x.kind)
        self.exported_end = p.dirty = True
        self._autosave()
        self.export(why="race end")
        self.recompute(force=True)
        self.changed.emit()

    def _pit_entry(self, et, me):
        p = self.plan
        idx = min(self.cur_stint, len(p.stints) - 1)
        s = p.stints[idx]
        self.entry_stint = idx
        s.ended_et = et
        s.laps_done = sum(1 for x in p.laps if x.stint == idx + 1 and not x.kind)
        s.locked = True
        self.entry = (et, me.lap_dist, idx, me.laps, me.n_stops)
        p.dirty = True
        self.changed.emit()

    def estimate_fuel(self, own):
        """The game sends no fuel for another driver's car. Its virtual energy is real and fuel goes in and is
        burnt with it, so fuel is that times the stint's litres per % (or the planned use per lap of each)."""
        if own is None or own.source != "telemetry" or own.fuel is not None or own.ve is None:
            return
        p = self.plan
        idx = min(self.cur_stint, len(p.stints) - 1)
        ratio = next((s.fuel_ratio for s in reversed(p.stints[:idx + 1]) if s.fuel_ratio), None)
        if not ratio and p.get("fuel_per_lap") and p.get("ve_per_lap"):
            ratio = p.get("fuel_per_lap") / p.get("ve_per_lap")
        if ratio:
            own.fuel = min(own.ve * ratio, own.fuel_cap or float("inf"))
            own.fuel_est = True
            own.ch["fuel"] = own.fuel

    def stop_was_penalty(self, i):
        """The user says the stop before stint i was a penalty."""
        if not self.plan.stop_was_penalty(i):
            return False
        if self.cur_stint >= i:
            self.cur_stint -= 1
        if self.entry is not None and self.entry[2] >= i:
            self.entry = self.entry[:2] + (self.entry[2] - 1,) + self.entry[3:]
        self.edited()
        return True

    def _penalty(self, et, me, line, stop, kind, t_ref, L):
        """A drive-through or stop-and-go served: the stint goes on as if it had not, less the time."""
        p = self.plan
        lost = ticks = 0
        if self.entry is not None:
            ticks = max(0, me.n_stops - self.entry[4])
            if t_ref:
                frac = ((me.lap_dist - self.entry[1]) % L) / L if L else 0.0
                lost = round(max(0.0, (et - self.entry[0]) - frac * t_ref), 2)
            s = p.stints[self.entry[2]]
            s.ended_et = s.laps_done = None
            s.locked = False
            for x in p.laps:
                if x.lap > self.entry[3] and x.kind.endswith("IN") and not x.manual:
                    x.kind, x.note = x.kind[:-2].rstrip("/"), (x.note or f"{kind} penalty")
        self.entry = None
        p.penalties.append({"kind": kind, "stint": self.cur_stint + 1, "lap": me.laps, "et": round(et, 1),
                            "stationary": round(stop.get("stationary", 0.0), 2), "lost": lost, "ticks": ticks})
        if hasattr(line, "drove_through"):
            line.drove_through()
        name = "Drive-through" if kind == "DT" else "Stop-and-go"
        self.message.emit(f"{name} penalty served, {lost:.1f} s lost: stint {self.cur_stint + 1} carries on")
        p.dirty = True
        self._autosave()
        self.recompute(force=True)
        self.changed.emit()

    def _pit_exit(self, et, me, own, stop, t_ref, L):
        p = self.plan
        entry_stint = self.entry[2] if self.entry is not None else self.cur_stint
        idx = max(me.n_stops - p.pen_ticks(), entry_stint + 1)
        self.cur_stint = idx
        while len(p.stints) <= idx:
            last = p.stints[-1]
            p.stints.append(P.Stint(tyre=last.tyre, fuel_ratio=last.fuel_ratio, ve=last.ve))
        s = p.stints[idx]
        s.started_et = et
        s.stationary_s = round(stop.get("stationary", 0.0), 2)
        if self.entry is not None and t_ref:
            frac = ((me.lap_dist - self.entry[1]) % L) / L if L else 0.0
            s.stop_s = round(max(0.0, (et - self.entry[0]) - frac * t_ref), 2)
        if me.driver:
            if not P.same_driver(s.driver, me.driver):
                if s.driver:
                    self.message.emit(f"Stint {idx + 1}: planned driver {s.driver}, {me.driver} is in the car")
                s.driver = me.driver
            s.auto["driver"] = "detected"
        if stop.get("corners") is not None:
            s.corners = list(stop["corners"])
            s.auto["corners"] = "detected"
        if stop.get("compound"):
            s.tyre = stop["compound"]
            s.auto["tyre"] = "detected"
        tel = own is not None and own.source == "telemetry"
        if tel and own.ve is not None:
            s.ve = round(float(own.ve), 1)
            s.auto["ve"] = "detected"
        if tel and own.fuel:
            est = getattr(own, "fuel_est", False)
            if est and s.fuel_ratio and own.ve:          # worked out with the last stint's ratio until now
                own.fuel = min(own.ve * s.fuel_ratio, own.fuel_cap or float("inf"))
            s.fuel_start = round(float(own.fuel), 2)
            if own.ve and not est:
                s.fuel_ratio = round(float(own.fuel) / float(own.ve), 3)
        rec = {k: (round(v, 3) if isinstance(v, float) else v) for k, v in stop.items()
               if k in ("entry_et", "exit_et", "stationary", "fuel_added", "fuel_est", "corners", "compound", "driver_change")}
        rec["stint"] = idx + 1
        p.stops.append(rec)
        for k, v in P.measured_stop_settings(p.stops, p.get("refuel_lps")).items():
            p.offer(k, round(v, 2), P.SRC_MEASURED)
        self.entry = None
        p.dirty = True
        self._autosave()
        self.export(why=f"stop {idx}")
        self.recompute(force=True)
        self.changed.emit()

    def place_lap(self, ev):
        """The plan's own stint for a lap: the game's count of stops leaves some out and adds penalties."""
        if self.session_kind == "race" and self._on_track:
            # an in lap belongs to the stint it ends, though the stop may be over before the line
            ev.stint = (self.entry_stint if ev.kind.endswith("IN") else self.cur_stint) + 1

    def on_lap_event(self, ev):
        """A line crossing of the engineered car (from LineLogger)."""
        if self.session_kind != "race":
            return
        p = self.plan
        self.place_lap(ev)
        if any(x.lap == ev.lap for x in p.laps):
            return
        p.add_lap(P.Lap(lap=ev.lap, stint=ev.stint, time=ev.time, fuel=ev.fuel, ve=ev.ve, kind=ev.kind,
                        driver=ev.driver, excel=ev.status, note="invalid" if getattr(ev, "invalid", False) else ""))
        if 0 < ev.stint <= len(p.stints) and p.stints[ev.stint - 1].locked:     # its in lap, logged after it ended
            p.stints[ev.stint - 1].laps_done = sum(1 for x in p.stint_laps(ev.stint - 1) if not x.kind)
        self.events[ev.lap] = ev
        self.recompute(force=True)
        self.changed.emit()

    def sync_excel_status(self):
        changed = False
        for x in self.plan.laps:
            ev = self.events.get(x.lap)
            if ev is not None and x.excel != ev.status:
                x.excel = ev.status
                changed = True
        if changed:
            self.plan.dirty = True
        return changed

    # ------------------------------------------------------------------ pit wall
    def box_plan(self, me):
        """(box lap, laps until then) for the current stint, from the plan; None when unplanned."""
        if self.session_kind != "race" or me is None:
            return None
        idx = min(self.cur_stint, len(self.plan.stints) - 1)
        lap = self.plan.box_lap(idx)
        if lap is None:
            return None
        return lap, lap - (me.laps + 1)


# ====================================================================== setting editors

class _NumberEdit(QtWidgets.QDoubleSpinBox):
    """A number field whose special value ("unknown") is replaced by typing, wherever the cursor is."""

    def keyPressEvent(self, ev):
        if self.specialValueText() and self.lineEdit().text() == self.specialValueText() and ev.text().isdigit():
            self.lineEdit().selectAll()
        super().keyPressEvent(ev)


class SettingsPanel:
    """Builds the editor rows for plan settings and keeps them in step with the plan."""

    def __init__(self, hub: PlannerHub):
        self.hub = hub
        self.rows = {}
        self._loading = False

    def add(self, form: QtWidgets.QFormLayout, key, label=None):
        _k, lab, unit, _d, kind = P.SPEC[key]
        w = QtWidgets.QWidget()
        h = QtWidgets.QHBoxLayout(w)
        h.setContentsMargins(0, 0, 0, 0)
        if kind in ("text", "hms", "lap", "clock"):
            ed = QtWidgets.QLineEdit()
            if kind != "text":
                ed.setPlaceholderText(unit)
                ed.setMaximumWidth(130)
            ed.editingFinished.connect(lambda k=key, e=ed: self._edited_text(k, e))
        elif kind == "int":
            ed = QtWidgets.QSpinBox()
            ed.setRange(0, 100000)
            ed.setMaximumWidth(130)
            ed.valueChanged.connect(lambda v, k=key: self._edited_num(k, int(v)))
        else:
            ed = _NumberEdit()
            ed.setRange(0, 100000)
            ed.setDecimals(3 if key in ("fuel_per_lap", "ve_per_lap", "refuel_lps") else (2 if unit in ("s",) else 1))
            ed.setSingleStep(0.1)
            ed.setKeyboardTracking(False)
            if unit and unit not in ("x",):
                ed.setSuffix(" " + unit)
            ed.setMaximumWidth(130)
            if key == "tank_l":
                ed.setSpecialValueText("unknown")    # 0: no figure for this car yet
            ed.valueChanged.connect(lambda v, k=key: self._edited_num(k, float(v)))
        h.addWidget(ed, 1 if kind == "text" else 0)
        src = QtWidgets.QLabel("")
        src.setMinimumWidth(62)
        h.addWidget(src)
        reset = None
        if key in AUTO_KEYS:
            reset = QtWidgets.QToolButton()
            reset.setText("auto")
            reset.setToolTip("Let the game or the tool's measurements fill this value again")
            reset.clicked.connect(lambda _=False, k=key: self._reset(k))
            h.addWidget(reset)
        h.addStretch(0 if kind == "text" else 1)
        form.addRow(label or lab, w)
        self.rows[key] = (ed, src, reset, kind)

    def _edited_text(self, key, ed):
        if self._loading:
            return
        kind = self.rows[key][3]
        txt = ed.text()
        if kind == "text":
            if txt != (self.hub.plan.get(key) or ""):
                self.hub.plan.set_user(key, txt)
                self.hub.edited()
            return
        v = P.parse_time(txt)
        if v is None:
            if txt.strip() == "":
                v = 0.0
            else:
                self.refresh()
                return
        if abs(v - float(self.hub.plan.get(key) or 0)) > 1e-6:
            self.hub.plan.set_user(key, v)
            self.hub.edited()

    def _edited_num(self, key, v):
        if self._loading:
            return
        if v != self.hub.plan.get(key):
            self.hub.plan.set_user(key, v)
            if key == "tank_l":
                if v:
                    self.hub.learn_tank(v)
                else:                            # cleared: unknown again, so the game may fill it
                    self.hub.plan.reset_source(key)
            self.hub.edited()

    def _reset(self, key):
        self.hub.plan.reset_source(key)
        self.hub.edited()
        self.refresh()

    def refresh(self):
        p = self.hub.plan
        self._loading = True
        try:
            for key, (ed, src, reset, kind) in self.rows.items():
                v = p.get(key)
                if not ed.hasFocus():
                    if kind == "text":
                        ed.setText(str(v or ""))
                    elif kind == "hms":
                        ed.setText(P.fmt_hms(v) if v else "")
                    elif kind == "lap":
                        ed.setText(P.fmt_lap(v) if v else "")
                    elif kind == "clock":
                        ed.setText(P.fmt_clock(v) if v else "")
                    elif kind == "int":
                        ed.setValue(int(v or 0))
                    else:
                        ed.setValue(float(v or 0))
                if key == "tank_l":
                    ed.setStyleSheet("" if v else f"color:{AMBER};")
                    ed.setToolTip("" if v else "No tank figure for this car yet. Drive it in LMU with the app open, "
                                  "or type the number after the / on the LIVE tab's FUEL gauge.\n"
                                  "Until then a stint without a VE figure has no fuel limit in the plan.")
                s = p.sources.get(key, P.SRC_DEFAULT)
                text, col = SRC_TEXT.get(s, (s, DIM))
                src.setText(text)
                src.setStyleSheet(f"color:{col}; font-size:11px;")
                if reset is not None:
                    reset.setVisible(s in (P.SRC_YOU, P.SRC_IMPORT))
        finally:
            self._loading = False


# ====================================================================== race setup tab

class RaceSetupTab(QtWidgets.QWidget):
    def __init__(self, hub: PlannerHub, excel_box: QtWidgets.QWidget = None, stint_box: QtWidgets.QWidget = None):
        super().__init__()
        self.hub = hub
        self.panel = SettingsPanel(hub)
        lay = QtWidgets.QVBoxLayout(self)
        top = QtWidgets.QHBoxLayout()
        top.addWidget(QtWidgets.QLabel("Race files at"))
        self.f_layout, self.f_class = QtWidgets.QComboBox(), QtWidgets.QComboBox()
        self.f_layout.setToolTip("List the race files at this layout")
        self.f_class.setToolTip("List the race files in this class")
        self.f_layout.setMinimumWidth(170)
        for cb in (self.f_layout, self.f_class):
            cb.activated.connect(lambda _i: self._files())
            top.addWidget(cb)
        self._filter_for = None                  # (layout, class) the filters were last set to follow
        self._heads = {}                         # race file -> (mtime, layout, class)
        self.file_combo = QtWidgets.QComboBox()
        self.file_combo.setMinimumWidth(320)
        self.file_combo.activated.connect(self._pick_file)
        top.addWidget(self.file_combo)
        for text, fn, tip in (("New race", self._new, "Start a new race file, seeded from the last race at this track and car"),
                              ("Rename", self._rename, "Give the open race file a name of your own"),
                              ("Import .xlsx", self._import, "Read a filled stint planner workbook into a new race file"),
                              ("Export .xlsx", self._export, "Fill a copy of the planner template with this race"),
                              ("Open folder", self._folder, "Show the race files")):
            b = QtWidgets.QPushButton(text)
            b.setToolTip(tip)
            b.clicked.connect(fn)
            top.addWidget(b)
        self.file_lbl = QtWidgets.QLabel("")
        self.file_lbl.setStyleSheet(f"color:{DIM};")
        top.addWidget(self.file_lbl, 1)
        lay.addLayout(top)
        self.session_lbl = QtWidgets.QLabel("")
        self.session_lbl.setStyleSheet(f"color:{DIM};")
        lay.addWidget(self.session_lbl)

        grid = QtWidgets.QHBoxLayout()
        col1, col2, col3 = QtWidgets.QVBoxLayout(), QtWidgets.QVBoxLayout(), QtWidgets.QVBoxLayout()
        box = QtWidgets.QGroupBox("Race and car")
        form = QtWidgets.QFormLayout(box)
        self.panel.add(form, "race_name")
        self.layout_cb = QtWidgets.QComboBox()
        self.layout_cb.addItems([""] + RD.layouts())
        self.layout_cb.setMaxVisibleItems(24)
        self.layout_cb.setToolTip("The circuit layout: sets the start average lap to the class's 104% lap time "
                                  "(Ohne Speed's LMU lap time sheet) until practice measures your own")
        self.layout_cb.activated.connect(lambda _i: self.hub.set_layout(self.layout_cb.currentText()))
        form.addRow("Track layout", self.layout_cb)
        self.class_cb = QtWidgets.QComboBox()
        self.class_cb.addItems([""] + RD.classes())
        self.class_cb.setToolTip("The class: lists its cars and picks its 104% lap time")
        self.class_cb.activated.connect(lambda _i: self.hub.set_class(self.class_cb.currentText()))
        form.addRow("Class", self.class_cb)
        self.car_cb = QtWidgets.QComboBox()
        self.car_cb.setEditable(True)
        self.car_cb.setToolTip("The car: fills the tank capacity where it is known (LMU's setups give LMP2, "
                               "LMP2 ELMS and LMP3; other cars once the game or you have given it)")
        self.car_cb.activated.connect(lambda _i: self.hub.set_car(self.car_cb.currentText()))
        self.car_cb.lineEdit().editingFinished.connect(lambda: self.hub.set_car(self.car_cb.currentText()))
        form.addRow("Car", self.car_cb)
        for k in ("notes", "duration_s", "fair_share", "tank_l", "pace_alert_s", "start_lap_s"):
            self.panel.add(form, k)
        col1.addWidget(box)
        if stint_box is not None:
            col1.addWidget(stint_box)
        box = QtWidgets.QGroupBox("Drivers (the stint plan's driver list)")
        v = QtWidgets.QVBoxLayout(box)
        self.drivers = QtWidgets.QListWidget()
        self.drivers.setMaximumHeight(130)
        self.drivers.itemChanged.connect(self._drivers_edited)
        v.addWidget(self.drivers)
        row = QtWidgets.QHBoxLayout()
        b = QtWidgets.QPushButton("Add driver")
        b.clicked.connect(self._add_driver)
        row.addWidget(b)
        b = QtWidgets.QPushButton("Remove")
        b.clicked.connect(self._remove_driver)
        row.addWidget(b)
        row.addStretch(1)
        v.addLayout(row)
        col1.addWidget(box)
        col1.addStretch(1)

        box = QtWidgets.QGroupBox("Pit stop")
        form = QtWidgets.QFormLayout(box)
        for k in ("pit_loss_s", "tyre_s", "driver_s", "refuel_lps"):
            self.panel.add(form, k)
        box.setToolTip("Stop time = pit lane loss + the longer of refuelling and the tyre change + driver change.\n"
                       "Pit lane loss is measured from the field; refuel rate, tyre and driver change times from "
                       "your own stops.")
        col2.addWidget(box)
        box = QtWidgets.QGroupBox("Fuel, energy and lap time")
        form = QtWidgets.QFormLayout(box)
        for k in ("fuel_per_lap", "ve_per_lap", "slow_pct", "ve_margin_laps"):
            self.panel.add(form, k)
        box.setToolTip("Expected use plans the race before it starts (filled from practice). Once the race "
                       "runs, measured use per lap takes over.")
        col2.addWidget(box)
        box = QtWidgets.QGroupBox("Tyre allocation")
        v = QtWidgets.QVBoxLayout(box)
        self.tyres = QtWidgets.QTableWidget(0, 5)
        self.tyres.setHorizontalHeaderLabels(["Compound", "Tyres available", "Used (plan)", "Trend s/lap", "From"])
        self.tyres.setToolTip("Lap time trend: how much slower each lap of a stint gets (tyres and fuel burn "
                              "together). Planned stints use it; stints with measured laps use their own average.")
        self.tyres.horizontalHeader().setSectionResizeMode(QtWidgets.QHeaderView.Stretch)
        self.tyres.verticalHeader().hide()
        self.tyres.setMaximumHeight(130)
        self.tyres.itemChanged.connect(self._tyres_edited)
        v.addWidget(self.tyres)
        row = QtWidgets.QHBoxLayout()
        b = QtWidgets.QPushButton("Add compound")
        b.clicked.connect(self._add_compound)
        row.addWidget(b)
        b = QtWidgets.QPushButton("Remove")
        b.clicked.connect(self._remove_compound)
        row.addWidget(b)
        row.addStretch(1)
        v.addLayout(row)
        col2.addWidget(box)
        col2.addStretch(1)

        box = QtWidgets.QGroupBox("Conditions and forecast")
        form = QtWidgets.QFormLayout(box)
        self.panel.add(form, "clock_start_s")
        self.panel.add(form, "clock_speed")
        self.fc = []
        for i in range(5):
            cb = QtWidgets.QComboBox()
            cb.setEditable(True)
            cb.addItems([""] + WEATHER)
            cb.lineEdit().editingFinished.connect(lambda i=i, c=cb: self._forecast(i, c.currentText()))
            cb.activated.connect(lambda _x, i=i, c=cb: self._forecast(i, c.currentText()))
            lab = QtWidgets.QLabel(f"Block {i + 1}")
            form.addRow(lab, cb)
            self.fc.append((lab, cb))
        for k in ("quali", "quali_air", "quali_track", "race_temps"):
            self.panel.add(form, k)
        box.setToolTip("Forecast blocks are fifths of the race, read from the game's forecast screen.\n"
                       "The plan flags WET IN DRY and SLICK IN RAIN against the block a stint starts in.")
        col3.addWidget(box)
        if excel_box is not None:
            col3.addWidget(excel_box)
        col3.addStretch(1)
        for c, stretch in ((col1, 4), (col2, 4), (col3, 5)):
            holder = QtWidgets.QWidget()
            holder.setLayout(c)
            grid.addWidget(holder, stretch)
        lay.addLayout(grid, 1)
        self.log = QtWidgets.QListWidget()
        self.log.setMaximumHeight(80)
        lay.addWidget(self.log)
        hub.changed.connect(self.refresh)
        hub.message.connect(self._msg)
        self.refresh()

    def _msg(self, text):
        self.log.addItem(f"{time.strftime('%H:%M:%S')}  {text}")
        self.log.scrollToBottom()

    # -- files
    def _head(self, path):
        """(layout, class) of a race file, read once per change of the file."""
        try:
            mt = os.path.getmtime(path)
        except OSError:
            return "", ""
        h = self._heads.get(path)
        if h is None or h[0] != mt:
            try:
                with open(path) as f:
                    j = json.load(f)
                h = (mt, j.get("layout") or RD.layout_for(j.get("track", "")) or j.get("track", ""),
                     RD.class_name(j.get("class", "")))
            except Exception:
                h = (mt, "", "")
            self._heads[path] = h
        return h[1], h[2]

    def _filters(self):
        """The filters follow the open race's layout and class whenever those change; in between they are
        free to look at other races."""
        p = self.hub.plan
        lay = p.layout or RD.layout_for(p.track) or p.track
        cls = RD.class_name(p.klass)
        races = P.list_races(self.hub.races_dir)
        lays = sorted({self._head(r)[0] for r in races} | ({lay} if lay else set()) - {""})
        clss = sorted({self._head(r)[1] for r in races} | ({cls} if cls else set()) - {""})
        for cb, items, all_ in ((self.f_layout, lays, "All tracks"), (self.f_class, clss, "All classes")):
            want = [all_] + items
            if [cb.itemText(i) for i in range(cb.count())] != want:
                keep = cb.currentText()
                cb.clear()
                cb.addItems(want)
                cb.setCurrentText(keep if keep in want else all_)
        if (lay, cls) != self._filter_for:
            self._filter_for = (lay, cls)
            self.f_layout.setCurrentText(lay or "All tracks")
            self.f_class.setCurrentText(cls or "All classes")
        return races

    def _files(self):
        races = self._filters()
        lay, cls = self.f_layout.currentText(), self.f_class.currentText()
        cur = self.hub.plan.path
        races = [r for r in races if r == cur or ((lay == "All tracks" or self._head(r)[0] == lay)
                                                  and (cls == "All classes" or self._head(r)[1] == cls))]
        names = [os.path.basename(p) for p in races]
        if [self.file_combo.itemData(i) for i in range(self.file_combo.count())] != races:
            self.file_combo.blockSignals(True)
            self.file_combo.clear()
            for n, p in zip(names, races):
                self.file_combo.addItem(n, p)
            self.file_combo.blockSignals(False)
        i = self.file_combo.findData(cur)
        if i >= 0:
            self.file_combo.setCurrentIndex(i)

    def _pick_file(self, i):
        path = self.file_combo.itemData(i)
        if path and path != self.hub.plan.path:
            self.hub.open(path)

    def _new(self):
        self.hub.new_race()

    def _rename(self):
        p = self.hub.plan
        cur = os.path.splitext(os.path.basename(p.path))[0] if p.path else (p.get("race_name") or "")
        name, ok = QtWidgets.QInputDialog.getText(self, "Rename race file", "Race file name:", text=cur)
        if ok:
            try:
                self.hub.rename(name)
            except (ValueError, OSError) as e:
                QtWidgets.QMessageBox.warning(self, "Rename race file", str(e))

    def _import(self):
        path, _ = QtWidgets.QFileDialog.getOpenFileName(self, "Import stint planner", os.path.expanduser("~"),
                                                        "Excel workbook (*.xlsx *.xlsm)")
        if path:
            try:
                self.hub.import_xlsx(path)
            except Exception as e:
                self._msg(f"Import failed: {e}")

    def _export(self):
        path = self.hub.export(why="by hand")
        self._msg(f"Exporting to {path}")

    def _folder(self):
        os.makedirs(self.hub.races_dir, exist_ok=True)
        QtGui.QDesktopServices.openUrl(QtCore.QUrl.fromLocalFile(self.hub.races_dir))

    # -- drivers
    def _add_driver(self):
        p = self.hub.plan
        name = f"Driver {len(p.settings['drivers']) + 1}"
        p.settings["drivers"] = list(p.settings.get("drivers") or []) + [name]
        self.hub.edited()
        it = self.drivers.item(self.drivers.count() - 1)
        if it is not None:
            self.drivers.editItem(it)

    def _remove_driver(self):
        row = self.drivers.currentRow()
        p = self.hub.plan
        if 0 <= row < len(p.settings.get("drivers") or []):
            del p.settings["drivers"][row]
            self.hub.edited()

    def _drivers_edited(self, item):
        if getattr(self, "_loading", False):
            return
        p = self.hub.plan
        old = list(p.settings.get("drivers") or [])
        new = [self.drivers.item(i).text().strip() for i in range(self.drivers.count())]
        for a, b in zip(old, new):           # renaming a driver renames their stints too
            if a != b and a:
                for s in p.stints:
                    if s.driver == a:
                        s.driver = b
        p.settings["drivers"] = [n for n in new if n]
        self.hub.edited()

    # -- tyres
    def _add_compound(self):
        st = dict(self.hub.plan.settings.get("tyre_stock") or {})
        name = "Soft" if "Soft" not in st else f"Compound {len(st) + 1}"
        st[name] = 0
        self.hub.plan.settings["tyre_stock"] = st
        self.hub.edited()

    def _remove_compound(self):
        row = self.tyres.currentRow()
        st = list((self.hub.plan.settings.get("tyre_stock") or {}).items())
        if 0 <= row < len(st):
            del st[row]
            self.hub.plan.settings["tyre_stock"] = dict(st)
            self.hub.edited()

    def _tyres_edited(self, _item):
        if getattr(self, "_loading", False):
            return
        st = {}
        p = self.hub.plan
        deg = dict(p.settings.get("deg") or {})
        src = dict(p.settings.get("deg_src") or {})
        for r in range(self.tyres.rowCount()):
            n = (self.tyres.item(r, 0).text() if self.tyres.item(r, 0) else "").strip()
            c = _num(self.tyres.item(r, 1).text() if self.tyres.item(r, 1) else "0")
            if n:
                st[n] = int(c or 0)
                txt = (self.tyres.item(r, 3).text() if self.tyres.item(r, 3) else "").strip()
                d = _num(txt)
                if (d is not None or txt == "") and deg.get(n) != d:
                    if d is None:
                        deg.pop(n, None)
                        src.pop(n, None)
                    else:
                        deg[n] = d
                        src[n] = P.SRC_YOU
        p.settings["tyre_stock"] = st
        p.settings["deg"], p.settings["deg_src"] = deg, src
        self.hub.edited()

    def _forecast(self, i, text):
        fc = list(self.hub.plan.settings.get("forecast") or [""] * 5)
        while len(fc) < 5:
            fc.append("")
        if fc[i] != text:
            fc[i] = text
            self.hub.plan.settings["forecast"] = fc
            self.hub.edited()

    # -- refresh
    def refresh(self):
        p = self.hub.plan
        self._files()
        self.file_lbl.setText((f"{p.track or 'no track yet'}   {p.car}".strip() + "   |   autosaved on every change")
                              + (f"   |   {self.hub.export_note}" if self.hub.export_note else ""))
        kind = self.hub.session_kind
        self.session_lbl.setText(
            "Race session: laps go into the lap log and the stint plan follows the car." if kind == "race" else
            "Practice: laps set the expected fuel, VE and lap time; the lap log waits for the race."
            if kind == "practice" else
            "Qualifying: laps are left out of the plan; the lap log waits for the race."
            if kind == "qualifying" else "No session yet: the plan can be built offline.")
        self.panel.refresh()
        self._loading = True
        try:
            lay = p.layout or RD.layout_for(p.track)
            if self.layout_cb.findText(lay) < 0 and lay:
                self.layout_cb.addItem(lay)
            self.layout_cb.setCurrentText(lay)
            cls = RD.class_name(p.klass)
            if self.class_cb.findText(cls) < 0 and cls:
                self.class_cb.addItem(cls)
            self.class_cb.setCurrentText(cls)
            cars = RD.cars(cls) if cls else sorted({c for k in RD.classes() for c in RD.cars(k)})
            want = [""] + cars + ([p.car] if p.car and p.car not in cars else [])
            if [self.car_cb.itemText(i) for i in range(self.car_cb.count())] != want:
                self.car_cb.clear()
                self.car_cb.addItems(want)
            if not self.car_cb.lineEdit().hasFocus():
                self.car_cb.setCurrentText(p.car)
            names = list(p.settings.get("drivers") or [])
            if [self.drivers.item(i).text() for i in range(self.drivers.count())] != names \
                    and self.drivers.state() != QtWidgets.QAbstractItemView.EditingState:
                self.drivers.clear()
                for n in names:
                    it = QtWidgets.QListWidgetItem(n)
                    it.setFlags(it.flags() | QtCore.Qt.ItemIsEditable)
                    self.drivers.addItem(it)
            _rows, summ, _t, _c = p.compute()
            used = summ["tyres_used"]
            stock = list((p.settings.get("tyre_stock") or {}).items())
            if self.tyres.state() != QtWidgets.QAbstractItemView.EditingState:
                self.tyres.setRowCount(len(stock))
                deg = p.settings.get("deg") or {}
                dsrc = p.settings.get("deg_src") or {}
                for r, (n, c) in enumerate(stock):
                    self.tyres.setItem(r, 0, _item(n, True))
                    self.tyres.setItem(r, 1, _item(str(c), True))
                    u = used.get(n, 0)
                    self.tyres.setItem(r, 2, _item(f"{u} of {c}", colour=RED if u > c else FG))
                    d = deg.get(n)
                    self.tyres.setItem(r, 3, _item("" if d is None else f"{d:+.3f}", True))
                    text, col = SRC_TEXT.get(dsrc.get(n, ""), (dsrc.get(n, ""), DIM))
                    self.tyres.setItem(r, 4, _item(text, colour=col))
            dur = p.get("duration_s") or 0
            fc = list(p.settings.get("forecast") or [""] * 5)
            for i, (lab, cb) in enumerate(self.fc):
                if dur:
                    a, b = i * dur / 5, (i + 1) * dur / 5
                    clk = (p.get("clock_start_s") or 0) + a * (p.get("clock_speed") or 1)
                    lab.setText(f"Block {i + 1}  {P.fmt_hms(a)[:-3]}-{P.fmt_hms(b)[:-3]}  clock {P.fmt_clock(clk)}")
                if not cb.lineEdit().hasFocus() and cb.currentText() != (fc[i] if i < len(fc) else ""):
                    cb.setCurrentText(fc[i] if i < len(fc) else "")
        finally:
            self._loading = False


# ====================================================================== stint plan tab

class StintPlanTab(QtWidgets.QWidget):
    COLS = ["#", "Driver", "Tyre", "FL", "FR", "RL", "RR", "Taken", "Laps", "Sugg. laps", "Fuel ratio", "VE taken",
            "Sugg. VE", "Fuel (L)", "Limit", "Target", "Burn", "Target VE/lap", "VE/lap", "Avg lap", "Pace", "Stop (s)", "Start", "End", "Left",
            "Weather", "Flags"]
    C_DRV, C_TYRE, C_W0, C_LAPS, C_SL, C_RATIO, C_VE, C_SVE, C_FLAGS = 1, 2, 3, 8, 9, 10, 11, 12, 26
    LCOLS = ["Lap", "Stint", "Driver", "Stint lap", "Type", "Lap time", "Fuel left", "Fuel used", "VE left",
             "VE used", "Use vs target", "Laps to go", "Fuel proj.", "VE proj.", "Counted", "Excel", "Note"]
    L_STINT, L_TYPE, L_TIME, L_FUEL, L_VE, L_COUNT, L_NOTE = 1, 4, 5, 6, 8, 14, 16

    def __init__(self, hub: PlannerHub):
        super().__init__()
        self.hub = hub
        self._loading = False
        lay = QtWidgets.QVBoxLayout(self)
        self.summary = QtWidgets.QLabel("-")
        self.summary.setTextFormat(QtCore.Qt.RichText)
        self.summary.setStyleSheet(f"padding:4px; background:{PANEL}; font-size:13px;")
        self.summary.setWordWrap(True)
        lay.addWidget(self.summary)
        row = QtWidgets.QHBoxLayout()
        self.sug_lbl = QtWidgets.QLabel("-")
        self.sug_lbl.setTextFormat(QtCore.Qt.RichText)
        self.sug_lbl.setWordWrap(True)
        row.addWidget(self.sug_lbl, 1)
        self.acc_all = QtWidgets.QPushButton("Accept all")
        self.acc_all.setToolTip("Take the suggested laps per stint, the stint count and any short fill")
        self.acc_all.clicked.connect(lambda: self._accept(None))
        row.addWidget(self.acc_all)
        self.acc_sel = QtWidgets.QPushButton("Accept selected rows")
        self.acc_sel.clicked.connect(lambda: self._accept(self._selected_rows(self.table)))
        row.addWidget(self.acc_sel)
        lay.addLayout(row)

        split = QtWidgets.QSplitter(QtCore.Qt.Vertical)
        top = QtWidgets.QWidget()
        tl = QtWidgets.QHBoxLayout(top)
        tl.setContentsMargins(0, 0, 0, 0)
        left = QtWidgets.QVBoxLayout()
        self.table = QtWidgets.QTableWidget(0, len(self.COLS))
        self.table.setHorizontalHeaderLabels(self.COLS)
        self.table.verticalHeader().hide()
        hh = self.table.horizontalHeader()
        hh.setSectionResizeMode(QtWidgets.QHeaderView.Interactive)
        hh.setStretchLastSection(True)
        self.table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectRows)
        self.table.setEditTriggers(QtWidgets.QAbstractItemView.DoubleClicked | QtWidgets.QAbstractItemView.EditKeyPressed
                                   | QtWidgets.QAbstractItemView.AnyKeyPressed)
        self.table.itemChanged.connect(self._stint_edited)
        self.table.setToolTip("Double-click Laps, Fuel ratio or VE taken to edit. FL/FR/RL/RR: tick a corner changed "
                              "at the stop before the stint. Finished stints hold actual figures and are locked.")
        left.addWidget(self.table, 1)
        btns = QtWidgets.QHBoxLayout()
        for text, fn in (("Add stint", self._add_stint), ("Remove last stint", self._remove_stint),
                         ("Stop was a penalty", self._penalty), ("Unlock selected", self._unlock), ("Lock selected", self._lock)):
            b = QtWidgets.QPushButton(text)
            b.clicked.connect(fn)
            btns.addWidget(b)
        btns.addStretch(1)
        self.lap_toggle = QtWidgets.QPushButton("Hide lap log")
        self.lap_toggle.setCheckable(True)
        self.lap_toggle.toggled.connect(self._toggle_laps)
        btns.addWidget(self.lap_toggle)
        left.addLayout(btns)
        tl.addLayout(left, 1)
        right = QtWidgets.QVBoxLayout()
        lab = QtWidgets.QLabel("Driver tally")
        lab.setStyleSheet(f"color:{DIM};")
        right.addWidget(lab)
        self.tally = QtWidgets.QTableWidget(0, 5)
        self.tally.setHorizontalHeaderLabels(["Driver", "Stints", "Laps", "% race", "vs fair share"])
        self.tally.verticalHeader().hide()
        self.tally.horizontalHeader().setSectionResizeMode(QtWidgets.QHeaderView.Stretch)
        self.tally.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
        self.tally.setFixedWidth(300)
        right.addWidget(self.tally, 1)
        tl.addLayout(right)
        split.addWidget(top)

        self.lap_box = QtWidgets.QGroupBox("Lap log (newest first): double-click a value to correct it")
        lv = QtWidgets.QVBoxLayout(self.lap_box)
        self.laps = QtWidgets.QTableWidget(0, len(self.LCOLS))
        self.laps.setHorizontalHeaderLabels(self.LCOLS)
        self.laps.verticalHeader().hide()
        lh = self.laps.horizontalHeader()
        lh.setSectionResizeMode(QtWidgets.QHeaderView.Interactive)
        lh.setStretchLastSection(True)
        self.laps.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectRows)
        self.laps.itemChanged.connect(self._lap_edited)
        self.laps.setContextMenuPolicy(QtCore.Qt.CustomContextMenu)
        self.laps.customContextMenuRequested.connect(self._lap_menu)
        lv.addWidget(self.laps, 1)
        row = QtWidgets.QHBoxLayout()
        b = QtWidgets.QPushButton("Add lap by hand")
        b.setToolTip("For laps the tool missed, for example after a disconnect")
        b.clicked.connect(self._add_lap)
        row.addWidget(b)
        b = QtWidgets.QPushButton("Delete selected laps")
        b.clicked.connect(self._delete_laps)
        row.addWidget(b)
        self.laps.setToolTip("Counted: laps in the stint's average lap time. In and out laps never count; laps more "
                             "than the set % slower than the stint median are left out automatically.\nTick or untick "
                             "to decide yourself, right-click to give it back to the tool. Fuel and VE use every lap.")
        row.addStretch(1)
        lv.addLayout(row)
        split.addWidget(self.lap_box)
        split.setStretchFactor(0, 3)
        split.setStretchFactor(1, 2)
        lay.addWidget(split, 1)
        hub.changed.connect(self.refresh)
        self.combos = []
        self._lap_sig = None
        self.refresh()

    # -- stints
    def _selected_rows(self, table):
        return sorted({i.row() for i in table.selectedIndexes()})

    def _accept(self, rows):
        if self.hub.sug is None:
            return
        self.hub.plan.apply_suggestion(self.hub.sug, rows)
        self.hub.edited()

    def _add_stint(self):
        p = self.hub.plan
        last = p.stints[-1]
        p.stints.append(P.Stint(tyre=last.tyre, fuel_ratio=last.fuel_ratio, ve=last.ve, laps=last.laps))
        self.hub.edited()

    def _remove_stint(self):
        p = self.hub.plan
        if len(p.stints) > 1 and not p.stints[-1].locked and p.stints[-1].started_et is None:
            p.stints.pop()
            self.hub.edited()

    def _penalty(self):
        rows = [r for r in self._selected_rows(self.table) if r > 0]
        if not any([self.hub.stop_was_penalty(r) for r in reversed(rows)]):
            self.hub.message.emit("Select the stint that began after the drive-through or stop-and-go")

    def _unlock(self):
        for r in self._selected_rows(self.table):
            if r < len(self.hub.plan.stints):
                self.hub.plan.stints[r].locked = False
        self.hub.edited()

    def _lock(self):
        for r in self._selected_rows(self.table):
            if r < len(self.hub.plan.stints):
                self.hub.plan.stints[r].locked = True
        self.hub.edited()

    def _toggle_laps(self, hidden):
        self.lap_box.setVisible(not hidden)
        self.lap_toggle.setText("Show lap log" if hidden else "Hide lap log")

    def _combo(self, r, col, items, value, enabled):
        cb = self.table.cellWidget(r, col)
        if not isinstance(cb, QtWidgets.QComboBox):
            cb = QtWidgets.QComboBox()
            cb.setEditable(True)
            cb.setMinimumWidth(110)
            cb.lineEdit().editingFinished.connect(lambda c=cb, k=col: self._combo_edited(c, k))
            cb.activated.connect(lambda _i, c=cb, k=col: self._combo_edited(c, k))
            self.table.setCellWidget(r, col, cb)
        cb.setProperty("row", r)
        if cb.lineEdit().hasFocus() or cb.view().isVisible():
            return
        want = [""] + [x for x in items if x]
        if [cb.itemText(i) for i in range(cb.count())] != want:
            cb.blockSignals(True)
            cb.clear()
            cb.addItems(want)
            cb.blockSignals(False)
        if cb.currentText() != (value or ""):
            cb.blockSignals(True)
            cb.setCurrentText(value or "")
            cb.blockSignals(False)
        cb.setEnabled(enabled)

    def _combo_edited(self, cb, col):
        if self._loading:
            return
        r = cb.property("row")
        p = self.hub.plan
        if r is None or r >= len(p.stints):
            return
        s = p.stints[r]
        text = cb.currentText().strip()
        if col == self.C_DRV and text != s.driver:
            s.driver = text
            s.auto.pop("driver", None)
            if text and text not in (p.settings.get("drivers") or []):
                p.settings["drivers"] = list(p.settings.get("drivers") or []) + [text]
            self.hub.edited()
        elif col == self.C_TYRE and text != s.tyre:
            s.tyre = text
            s.auto.pop("tyre", None)
            self.hub.edited()

    def _stint_edited(self, item):
        if self._loading:
            return
        r, c = item.row(), item.column()
        p = self.hub.plan
        if r >= len(p.stints):
            return
        s = p.stints[r]
        if self.C_W0 <= c < self.C_W0 + 4:
            s.corners[c - self.C_W0] = item.checkState() == QtCore.Qt.Checked
            s.auto.pop("corners", None)
        elif c in (self.C_LAPS, self.C_RATIO, self.C_VE):
            v = _num(item.text()) if item.text().strip() not in ("", "-") else None
            if c == self.C_LAPS:
                s.laps = v
            elif c == self.C_RATIO:
                s.fuel_ratio = v
            else:
                s.ve = v
                s.auto.pop("ve", None)
        else:
            return
        self.hub.edited()

    def refresh(self):
        if self.table.state() == QtWidgets.QAbstractItemView.EditingState:
            return
        p = self.hub.plan
        rows, summ, tally, calcs = p.compute()
        sug = self.hub.sug
        cur = self.hub.cur_stint if self.hub.session_kind == "race" else -1
        n_rows = len(p.stints)
        extra = 0
        if sug is not None and len(sug.laps) > n_rows:
            extra = len(sug.laps) - n_rows
        self._loading = True
        try:
            self.table.setRowCount(n_rows + extra)
            drivers = list(p.settings.get("drivers") or [])
            tyres = list((p.settings.get("tyre_stock") or {}).keys())
            for i in range(n_rows + extra):
                if i >= n_rows:
                    self._ghost_row(i, sug)
                    continue
                s, r = p.stints[i], rows[i]
                locked = s.locked
                if not r.target_ve and s.ve and sug is not None and i < len(sug.laps) and sug.laps[i]:
                    r.target_ve = s.ve / (sug.laps[i] + r.inout)      # no laps planned: those suggested
                bg = LOCKED_BG if locked else None
                mark = f"{i + 1}" + (" done" if locked else (" now" if i == cur else ""))
                _put(self.table, i, 0, _item(mark, colour=AMBER if i == cur else (DIM if locked else FG), bg=bg))
                self._combo(i, self.C_DRV, drivers + ([s.driver] if s.driver and s.driver not in drivers else []),
                            s.driver, not locked)
                self._combo(i, self.C_TYRE, tyres + ([s.tyre] if s.tyre and s.tyre not in tyres else []),
                            s.tyre, not locked)
                for w in range(4):
                    it = _item("", bg=bg)
                    it.setFlags(QtCore.Qt.ItemIsEnabled | QtCore.Qt.ItemIsSelectable
                                | (QtCore.Qt.ItemIsUserCheckable if (not locked and i > 0) else QtCore.Qt.NoItemFlags))
                    it.setCheckState(QtCore.Qt.Checked if (i == 0 or s.corners[w]) else QtCore.Qt.Unchecked)
                    if i == 0:
                        it.setToolTip("Stint 1 always starts on a fresh set")
                    _put(self.table, i, self.C_W0 + w, it)
                laps_txt = _f(s.laps_done if (locked and s.laps_done is not None) else s.laps, "{:.0f}")
                vals = {
                    7: (str(r.taken), None),
                    self.C_LAPS: (laps_txt, "edit"),
                    self.C_RATIO: (_f(s.fuel_ratio, "{:.3f}"), "edit"),
                    self.C_VE: (_f(s.ve, "{:.1f}"), "edit"),
                    13: (_f(r.fuel_l), None),
                    14: (r.limit, AMBER if r.limit == "VE" else None),
                    15: (f"{r.target:.2f} {r.target_unit}" if r.target else "-", None),
                    16: (self._burn_txt(r), None),
                    17: (f"{r.target_ve:.2f} %" if r.target_ve else "-", None),
                    18: (f"{r.burn_ve:.2f} %" if r.burn_ve else "-",
                         None if not (r.burn_ve and r.target_ve) else
                         (RED if r.burn_ve > r.target_ve + 0.005 else GREEN)),
                    19: (P.fmt_lap(r.avg_lap) if r.avg_lap else "-", None),
                    20: (_f(r.pace_delta, "{:+.2f}"), self._pace_col(r.pace_delta)),
                    21: (_f(r.stop_s, "{:.1f}") if i > 0 else "-", None),
                    22: (P.fmt_hms(r.start) if r.start is not None else "-", None),
                    23: (P.fmt_hms(r.end) if r.end is not None else "-", None),
                    24: (P.fmt_hms(r.left) if r.left is not None else "-", None),
                    25: (r.weather or "-", None),
                    self.C_FLAGS: ("  ".join(r.flags), RED if r.flags else None),
                }
                for c, (txt, how) in vals.items():
                    edit = how == "edit" and not locked
                    col = how if how not in (None, "edit") else (DIM if locked else FG)
                    it = _item(txt, edit, col, bg=bg)
                    if c == self.C_VE and s.auto.get("ve"):
                        it.setToolTip("Detected at the stop")
                    _put(self.table, i, c, it)
                self._sug_cells(i, s, sug)
            self.summary.setText(self._summary_html(summ))
            self.sug_lbl.setText(self._sug_html(sug))
            self.acc_all.setEnabled(sug is not None and sug.covered)
            self.acc_sel.setEnabled(sug is not None and sug.covered)
            self._tally(tally)
            self._lap_rows(calcs)
            _fit(self.table)
            _fit(self.laps)
        finally:
            self._loading = False

    def _burn_txt(self, r):
        if r.limit == "VE" and r.burn_ve:
            return f"{r.burn_ve:.2f} %/lap"
        if r.burn_fuel:
            return f"{r.burn_fuel:.2f} L/lap"
        return f"{r.burn_ve:.2f} %/lap" if r.burn_ve else "-"

    def _pace_col(self, d):
        if d is None:
            return None
        alert = self.hub.plan.get("pace_alert_s") or 0
        return RED if (alert and d < -alert) else (GREEN if d > 0 else None)

    def _sug_cells(self, i, s, sug):
        bg = LOCKED_BG if s.locked else None
        if sug is None or i >= len(sug.laps):
            _put(self.table, i, self.C_SL, _item("-", colour=DIM, bg=bg))
            _put(self.table, i, self.C_SVE, _item("-", colour=DIM, bg=bg))
            return
        sl = sug.laps[i]
        planned = s.racing()
        if sl is None:
            txt, col = "drop", AMBER
        else:
            txt = f"{sl}"
            col = AMBER if (planned is None or abs(sl - planned) > 0.01) and not s.locked else DIM
        _put(self.table, i, self.C_SL, _item(txt, colour=col, bg=bg))
        sv = sug.ve[i]
        _put(self.table, i, self.C_SVE, _item(f"{sv:.0f}" if sv is not None else "-",
                                                colour=AMBER if sv is not None else DIM, bg=bg))

    def _ghost_row(self, i, sug):
        """A stint the suggestion adds: shown greyed until accepted."""
        for c in range(len(self.COLS)):
            if self.table.cellWidget(i, c) is not None:
                self.table.removeCellWidget(i, c)
            _put(self.table, i, c, _item("", colour=DIM))
        _put(self.table, i, 0, _item(f"{i + 1} new", colour=AMBER))
        _put(self.table, i, self.C_FLAGS, _item("suggested extra stint: accept to add, then pick the driver",
                                                  colour=AMBER))
        _put(self.table, i, self.C_SL, _item(str(sug.laps[i]), colour=AMBER))
        sv = sug.ve[i]
        _put(self.table, i, self.C_SVE, _item(f"{sv:.0f}" if sv is not None else "-", colour=AMBER if sv else DIM))

    def _summary_html(self, s):
        p = self.hub.plan
        dur = p.get("duration_s") or 0
        cov = s["coverage"]
        col = GREEN if cov == "COVERED" else RED
        parts = [f"<b>{s['stints']}</b> stints, {s['stops']} stops, {s['racing_laps']:.0f} racing laps "
                 f"({s['distance_laps']:.0f} with in and out laps)",
                 f"planned race time <b>{P.fmt_hms(s['race_time'])}</b>"
                 + (f" of {P.fmt_hms(dur)}" if dur else ""),
                 (f"<span style='color:{col}'><b>{cov}</b> {P.fmt_hms(s['vs_duration'])}</span>" if cov else
                  f"<span style='color:{DIM}'>set the race duration</span>"),
                 f"stop time {P.fmt_hms(s['stop_time'])}",
                 *([f"<span style='color:{AMBER}'>penalties: "
                    + ", ".join(f"{x['kind']}" + (f" lap {x['lap']}" if x.get("lap") else "")
                                + (f" ({x['lost']:.0f} s)" if x.get("lost") else "") for x in sorted(p.penalties, key=lambda x: x.get("lap") or 0))
                    + "</span>"] if p.penalties else []),
                 f"<span style='color:{RED if s['flags'] else DIM}'>{s['flags']} stints flagged</span>",
                 f"<span style='color:{RED if s['below_fair'] else DIM}'>{s['below_fair']} drivers below fair share</span>"]
        return "   |   ".join(parts)

    def _sug_html(self, sug):
        if sug is None:
            p = self.hub.plan
            need = []
            if not p.get("duration_s"):
                need.append("race duration")
            if not p.recent_lap():
                need.append("a lap time (start average lap, or laps in the log)")
            return f"<span style='color:{DIM}'>Suggestion: needs " + (", ".join(need) or "more data") + "</span>"
        if not sug.covered:
            return f"<span style='color:{RED}'>Suggestion: {sug.note}</span>"
        bits = [f"<b>Suggestion</b> ({sug.burn}, lap {P.fmt_lap(sug.lap_t)}): <b>{sug.n_stints}</b> stints, "
                f"covers the race with {P.fmt_hms(max(0.0, sug.margin_s))} over"]
        if sug.note:
            bits.append(f"<span style='color:{AMBER}'>{sug.note}</span>")
        short = [f"stint {i + 1} take {v:.0f} % VE" for i, v in enumerate(sug.ve) if v is not None]
        if short:
            bits.append(f"<span style='color:{AMBER}'>short fill: {', '.join(short)}</span>")
        return ", ".join(bits)

    def _tally(self, tally):
        self.tally.setRowCount(len(tally))
        for r, t in enumerate(tally):
            vf = t["vs_fair"]
            vals = [t["driver"], str(t["stints"]), f"{t['laps']:.0f}", f"{t['pct'] * 100:.0f}%",
                    "-" if vf is None else f"{vf:+.0f}"]
            for c, v in enumerate(vals):
                col = (RED if vf < 0 else GREEN) if (c == 4 and vf is not None) else FG
                _put(self.tally, r, c, _item(v, colour=col))

    # -- lap log
    def _lap_rows(self, calcs):
        if self.laps.state() == QtWidgets.QAbstractItemView.EditingState:
            return
        p = self.hub.plan
        sig = (len(p.laps), tuple((x.lap, x.time, x.fuel, x.ve, x.counted, x.note, x.excel, x.stint, x.kind)
                                  for x in p.laps[-40:]), p.get("slow_pct"),
               tuple((s.laps, s.ve, s.fuel_ratio) for s in p.stints))
        if sig == self._lap_sig:
            return
        self._lap_sig = sig
        n = len(p.laps)
        self.laps.setRowCount(n)
        for row in range(n):
            k = n - 1 - row                       # newest first
            x, c = p.laps[k], calcs[k]
            colour = AMBER if x.kind else (FG if c.counted or not x.time else DIM)
            vals = [str(x.lap), str(x.stint), x.driver, _f(c.stint_lap, "{:.0f}"), x.kind or "lap",
                    P.fmt_lap(x.time) if x.time else "-", _f(x.fuel, "{:.2f}"), _f(c.fuel_used, "{:.2f}"),
                    _f(x.ve, "{:.1f}"), _f(c.ve_used, "{:.2f}"),
                    (f"{c.vs_target:+.2f} {c.vs_unit}" if c.vs_target is not None else "-"),
                    _f(c.laps_to_go, "{:.0f}"), _f(c.fuel_proj, "{:+.1f}"), _f(c.ve_proj, "{:+.1f}"), "",
                    x.excel, x.note + (" (by hand)" if x.manual else "")]
            for col, v in enumerate(vals):
                editable = col in (self.L_STINT, self.L_TYPE, self.L_TIME, self.L_FUEL, self.L_VE, self.L_NOTE)
                fg = colour
                if col == 10 and c.vs_target is not None:
                    fg = RED if c.vs_target > 0.005 else GREEN
                if col in (12, 13) and vals[col] != "-":
                    fg = RED if vals[col].startswith("-") else GREEN
                it = _item(v, editable, fg)
                it.setData(QtCore.Qt.UserRole, k)
                if col == self.L_COUNT:
                    it.setFlags(QtCore.Qt.ItemIsEnabled | QtCore.Qt.ItemIsSelectable | QtCore.Qt.ItemIsUserCheckable)
                    it.setCheckState(QtCore.Qt.Checked if c.counted else QtCore.Qt.Unchecked)
                    it.setText("auto" if x.counted is None else "you")
                    it.setForeground(QtGui.QColor(DIM if x.counted is None else FG))
                _put(self.laps, row, col, it)

    def _lap_edited(self, item):
        if self._loading:
            return
        k = item.data(QtCore.Qt.UserRole)
        p = self.hub.plan
        if k is None or k >= len(p.laps):
            return
        x = p.laps[k]
        col = item.column()
        txt = item.text().strip()
        if col == self.L_COUNT:
            x.counted = item.checkState() == QtCore.Qt.Checked
        elif col == self.L_STINT:
            v = _num(txt)
            if v is not None and v >= 1:
                x.stint = int(v)
                x.manual = True
        elif col == self.L_TYPE:
            t = txt.upper()
            x.kind = t if t in ("IN", "OUT", "OUT/IN") else ""
            x.manual = True
        elif col == self.L_TIME:
            x.time = P.parse_time(txt) if txt not in ("", "-") else None
            x.manual = True
        elif col == self.L_FUEL:
            x.fuel = _num(txt) if txt not in ("", "-") else None
            x.manual = True
        elif col == self.L_VE:
            x.ve = _num(txt) if txt not in ("", "-") else None
            x.manual = True
        elif col == self.L_NOTE:
            x.note = txt.replace(" (by hand)", "")
        else:
            return
        self._lap_sig = None
        self.hub.edited()

    def _lap_menu(self, pos):
        it = self.laps.itemAt(pos)
        if it is None:
            return
        k = it.data(QtCore.Qt.UserRole)
        m = QtWidgets.QMenu(self)
        a_auto = m.addAction("Counted: let the tool decide")
        a_del = m.addAction("Delete this lap")
        a = m.exec_(self.laps.viewport().mapToGlobal(pos))
        p = self.hub.plan
        if k is None or k >= len(p.laps):
            return
        if a is a_auto:
            p.laps[k].counted = None
        elif a is a_del:
            del p.laps[k]
        else:
            return
        self._lap_sig = None
        self.hub.edited()

    def _add_lap(self):
        p = self.hub.plan
        last = p.laps[-1] if p.laps else None
        stint = last.stint if last else (self.hub.cur_stint + 1)
        p.add_lap(P.Lap(lap=(last.lap + 1) if last else 1, stint=stint, time=None, fuel=None, ve=None,
                        driver=last.driver if last else "", manual=True))
        self._lap_sig = None
        self.hub.edited()

    def _delete_laps(self):
        p = self.hub.plan
        ks = sorted({self.laps.item(r, 0).data(QtCore.Qt.UserRole) for r in self._selected_rows(self.laps)
                     if self.laps.item(r, 0) is not None}, reverse=True)
        for k in ks:
            if k is not None and k < len(p.laps):
                del p.laps[k]
        self._lap_sig = None
        self.hub.edited()


# ====================================================================== car setup tab

class OptionsDelegate(QtWidgets.QStyledItemDelegate):
    def createEditor(self, parent, option, index):
        opts = index.data(QtCore.Qt.UserRole + 1)
        if opts:
            cb = QtWidgets.QComboBox(parent)
            cb.setEditable(True)
            cb.addItems([""] + list(opts))
            return cb
        return super().createEditor(parent, option, index)

    def setEditorData(self, editor, index):
        if isinstance(editor, QtWidgets.QComboBox):
            editor.setCurrentText(index.data() or "")
        else:
            super().setEditorData(editor, index)

    def setModelData(self, editor, model, index):
        if isinstance(editor, QtWidgets.QComboBox):
            model.setData(index, editor.currentText())
        else:
            super().setModelData(editor, model, index)


class SetupSheet(QtWidgets.QScrollArea):
    """The Setup sheet as the planner template lays it out: three columns of sections (corners, axles,
    electronics...), each a table with Parameter, two setups side by side and a CHG flag. Every table is
    as tall and as wide as its contents, so only the page scrolls, never a table. on_edit(table, item) is
    called for edits when editable."""
    ROW_H, HEAD_H = 24, 28

    def __init__(self, layout, headers=("Current", "Compared"), editable=False, on_edit=None, delegate=None):
        super().__init__()
        self.setWidgetResizable(True)
        self.setFrameShape(QtWidgets.QFrame.NoFrame)
        self.editable = editable
        body = QtWidgets.QWidget()
        cols = QtWidgets.QHBoxLayout(body)
        cols.setSpacing(14)
        self.tables = []                       # (table, rows)
        self._labels = []                      # the section heading above each table
        for panel in layout:
            v = QtWidgets.QVBoxLayout()
            v.setSpacing(2)
            for sec in panel:
                lab = QtWidgets.QLabel(sec["title"])
                lab.setStyleSheet(f"color:{BLUE}; font-weight:bold; padding-top:8px;")
                v.addWidget(lab)
                t = QtWidgets.QTableWidget(len(sec["rows"]), 4)
                t.setHorizontalHeaderLabels(["Parameter", headers[0], headers[1], ""])
                t.verticalHeader().hide()
                t.verticalHeader().setDefaultSectionSize(self.ROW_H)
                t.verticalHeader().setSectionResizeMode(QtWidgets.QHeaderView.Fixed)
                t.horizontalHeader().setFixedHeight(self.HEAD_H)
                t.horizontalHeader().setSectionResizeMode(QtWidgets.QHeaderView.Stretch)
                t.horizontalHeader().setSectionResizeMode(3, QtWidgets.QHeaderView.Fixed)
                t.horizontalHeader().resizeSection(3, 40)
                if delegate is not None:
                    t.setItemDelegate(delegate)
                if not editable:
                    t.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
                t.setVerticalScrollBarPolicy(QtCore.Qt.ScrollBarAlwaysOff)
                t.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarAlwaysOff)
                t.setSizePolicy(QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Fixed)
                if on_edit is not None:
                    t.itemChanged.connect(lambda it, tt=t: on_edit(tt, it))
                v.addWidget(t)
                self.tables.append((t, sec["rows"]))
                self._labels.append(lab)
            v.addStretch(1)
            cols.addLayout(v, 1)
        self.setWidget(body)
        self._sized = set()

    def _size(self, t):
        """Height for the rows shown; width so no value is cut short (the page scrolls sideways instead)."""
        shown = sum(1 for r in range(t.rowCount()) if not t.isRowHidden(r))
        t.setFixedHeight(self.HEAD_H + self.ROW_H * shown + 2 * t.frameWidth())
        fm = t.fontMetrics()
        need = [0, 0, 0]
        for c in range(3):
            need[c] = fm.horizontalAdvance(t.horizontalHeaderItem(c).text()) + 24
            for r in range(t.rowCount()):
                it = t.item(r, c)
                if it is not None and not t.isRowHidden(r):
                    need[c] = max(need[c], fm.horizontalAdvance(it.text()) + 18)
        t.setMinimumWidth(sum(need) + 40 + 2 * t.frameWidth())

    def fill(self, cur, cmp_, only_changes=False):
        """Show two setups ({cell: value}); amber where they differ. Returns the labels that differ."""
        changed = []
        for (t, rows), lab in zip(self.tables, self._labels):
            sec_title = lab.text()
            diffs = []
            for i, row in enumerate(rows):
                if row.get("heading"):
                    _put(t, i, 0, _item(row["label"], colour=DIM))
                    for c in (1, 2, 3):
                        _put(t, i, c, _item(""))
                    diffs.append(None)
                    continue
                _put(t, i, 0, _item(row["label"]))
                if row["fixed"]:
                    fv = row["value"] if row["value"] is not None else "(from fuel ratio)" if row.get("formula") else ""
                    if row.get("formula") and "C61" in (row.get("formula") or ""):
                        r1 = cur.get("C61")
                        r2 = cmp_.get("C61")
                        fv = f"{float(r1) * 100:.1f}" if isinstance(r1, (int, float)) else "-"
                        _put(t, i, 2, _item(f"{float(r2) * 100:.1f}" if isinstance(r2, (int, float)) else "-",
                                            colour=DIM))
                    else:
                        _put(t, i, 2, _item(str(fv), colour=DIM))
                    _put(t, i, 1, _item(str(fv), colour=DIM))
                    _put(t, i, 3, _item(""))
                    diffs.append(False)
                    continue
                a, b = cur.get(row["cell"]), cmp_.get(row["cell"])
                if a is None and row["value"] is not None:
                    a = row["value"]
                if b is None and row["value"] is not None:
                    b = row["value"]
                diff = a not in (None, "") and b not in (None, "") and str(a) != str(b)
                col = AMBER if diff else FG
                for c, v in ((1, a), (2, b)):
                    it = _item("" if v is None else (f"{v:g}" if isinstance(v, float) else str(v)), self.editable, col)
                    it.setData(QtCore.Qt.UserRole + 1, row.get("options"))
                    _put(t, i, c, it)
                _put(t, i, 3, _item("CHG" if diff else "", colour=AMBER))
                diffs.append(diff)
                if diff:
                    m = re.search(r"\((\w+)\)", sec_title)
                    changed.append(f"{m.group(1) if m else sec_title.title()} {row['label']}")
            # Only changes: a row shows if it differs, a sub-heading if a row under it does
            show = [True] * len(rows)
            if only_changes:
                for i, d in enumerate(diffs):
                    if d is None:
                        j = i + 1
                        any_diff = False
                        while j < len(diffs) and diffs[j] is not None:
                            any_diff = any_diff or diffs[j]
                            j += 1
                        show[i] = any_diff
                    else:
                        show[i] = bool(d)
            for i, sh in enumerate(show):
                t.setRowHidden(i, not sh)
            visible = any(show)
            t.setVisible(visible)
            lab.setVisible(visible)
            self._size(t)
        return changed


class CarSetupTab(QtWidgets.QWidget):
    def __init__(self, hub: PlannerHub):
        super().__init__()
        self.hub = hub
        self._loading = False
        lay = QtWidgets.QVBoxLayout(self)
        top = QtWidgets.QHBoxLayout()
        top.addWidget(QtWidgets.QLabel("Current"))
        self.cur = QtWidgets.QComboBox()
        self.cur.setMinimumWidth(220)
        self.cur.activated.connect(lambda _i: self._pick("setup_current", self.cur.currentText()))
        top.addWidget(self.cur)
        top.addWidget(QtWidgets.QLabel("Compared"))
        self.cmp = QtWidgets.QComboBox()
        self.cmp.setMinimumWidth(220)
        self.cmp.activated.connect(lambda _i: self._pick("setup_compared", self.cmp.currentText()))
        top.addWidget(self.cmp)
        for text, fn in (("New", self._new), ("Duplicate current", self._dup), ("Rename current", self._rename),
                         ("Delete current", self._delete)):
            b = QtWidgets.QPushButton(text)
            b.clicked.connect(fn)
            top.addWidget(b)
        self.info = QtWidgets.QLabel("")
        self.info.setStyleSheet(f"color:{DIM};")
        self.info.setWordWrap(True)
        top.addWidget(self.info, 1)
        lay.addLayout(top)
        self.changes = QtWidgets.QLabel("")
        self.changes.setWordWrap(True)
        lay.addWidget(self.changes)
        self.delegate = OptionsDelegate(self)
        self.sheet = SetupSheet(X.setup_layout(hub.template), editable=True, on_edit=self._edited,
                                delegate=self.delegate)
        self.tables = self.sheet.tables        # (table, rows)
        lay.addWidget(self.sheet, 1)
        lab = QtWidgets.QLabel("Notes for the current setup")
        lab.setStyleSheet(f"color:{DIM};")
        lay.addWidget(lab)
        self.notes = QtWidgets.QPlainTextEdit()
        self.notes.setMaximumHeight(70)
        self.notes.setMinimumHeight(50)
        self.notes.textChanged.connect(self._notes)
        lay.addWidget(self.notes)
        hub.changed.connect(self.refresh)
        self.refresh()

    def _names(self):
        return sorted(self.hub.setups.keys()) + list(self.hub.session_setups.keys())

    def _setup(self, name):
        return self.hub.setups.get(name) or self.hub.session_setups.get(name) or {}

    def _typed(self, name):
        """Session setups come from LMU's files and are read-only; say so and refuse."""
        if name in self.hub.session_setups:
            self.info.setText("Setups from sessions are read-only. Duplicate one to plan changes from it.")
            return False
        return True

    def _pick(self, attr, name):
        setattr(self.hub.plan, attr, name)
        self.hub.edited()

    def _ask(self, title, text, default=""):
        name, ok = QtWidgets.QInputDialog.getText(self, title, text, text=default)
        name = (name or "").strip()
        return name if ok and name else None

    def _new(self):
        name = self._ask("New setup", "Name")
        if name and name not in self.hub.setups:
            self.hub.setups[name] = {}
            self.hub.plan.setup_current = name
            self.hub.save_setups()
            self.hub.edited()

    def _dup(self):
        cur = self.hub.plan.setup_current
        if not cur:
            return
        name = self._ask("Duplicate setup", "Name of the copy", cur.replace("Session: ", "") + " copy")
        if name and name not in self.hub.setups:
            self.hub.setups[name] = dict(self._setup(cur))
            self.hub.plan.setup_current = name
            self.hub.save_setups()
            self.hub.edited()

    def _rename(self):
        cur = self.hub.plan.setup_current
        if not cur or not self._typed(cur):
            return
        name = self._ask("Rename setup", "New name", cur)
        if name and name not in self.hub.setups:
            self.hub.setups[name] = self.hub.setups.pop(cur)
            p = self.hub.plan
            p.setup_current = name
            if p.setup_compared == cur:
                p.setup_compared = name
            self.hub.save_setups()
            self.hub.edited()

    def _delete(self):
        cur = self.hub.plan.setup_current
        if not cur or not self._typed(cur):
            return
        if QtWidgets.QMessageBox.question(self, "Delete setup", f"Delete the setup '{cur}'?") \
                != QtWidgets.QMessageBox.Yes:
            return
        self.hub.setups.pop(cur, None)
        self.hub.plan.setup_current = ""
        self.hub.save_setups()
        self.hub.edited()

    def _edited(self, table, item):
        if self._loading or item.column() not in (1, 2):
            return
        rows = next(r for t, r in self.tables if t is table)
        row = rows[item.row()]
        if "cell" not in row or row["fixed"]:
            return
        p = self.hub.plan
        name = p.setup_current if item.column() == 1 else p.setup_compared
        if not name:
            name = "Current" if item.column() == 1 else "Compared"
            self.hub.setups.setdefault(name, {})
            setattr(p, "setup_current" if item.column() == 1 else "setup_compared", name)
        if not self._typed(name):
            self.refresh()
            return
        val = item.text().strip()
        num = _num(val)
        self.hub.setups.setdefault(name, {})[row["cell"]] = num if (num is not None and val) else val
        self.hub.save_setups()
        self.hub.edited()

    def _notes(self):
        if self._loading:
            return
        name = self.hub.plan.setup_current
        if not name or name in self.hub.session_setups:
            return
        self.hub.setups.setdefault(name, {})["_notes"] = self.notes.toPlainText()
        self.hub.save_setups()

    def refresh(self):
        for t, _r in self.tables:
            if t.state() == QtWidgets.QAbstractItemView.EditingState:
                return
        p = self.hub.plan
        names = self._names()
        self._loading = True
        try:
            for cb, cur in ((self.cur, p.setup_current), (self.cmp, p.setup_compared)):
                want = [""] + names
                if [cb.itemText(i) for i in range(cb.count())] != want:
                    cb.clear()
                    cb.addItems(want)
                cb.setCurrentText(cur or "")
            cur = self._setup(p.setup_current)
            cmp_ = self._setup(p.setup_compared)
            changed = self.sheet.fill(cur, cmp_)
            n_changed = len(changed)
            _key, path = self.hub._setups_file()
            n_ses = len(self.hub.session_setups)
            self.info.setText("")
            self.cur.setToolTip(f"Typed setups are saved per track and car in setups/{os.path.basename(path)}. "
                                + (f"{n_ses} setups from LMU's telemetry files at this track are listed as 'Session: ...' "
                                   f"(read-only; Duplicate one to plan from it)." if n_ses else
                                   "Setups you ran appear here as 'Session: ...' once LMU has recorded a session at this track."))
            self.changes.setText(f"<span style='color:{AMBER if n_changed else DIM}'>"
                                 + (f"{n_changed} changes against the compared setup: {', '.join(changed[:12])}"
                                    + ("..." if len(changed) > 12 else "") if n_changed
                                    else "No changes against the compared setup") + "</span>")
            if not self.notes.hasFocus():
                txt = self._setup(p.setup_current).get("_notes", "")
                if self.notes.toPlainText() != txt:
                    self.notes.setPlainText(txt)
        finally:
            self._loading = False
