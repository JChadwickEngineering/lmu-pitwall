"""Fuel tanks in Race setup: an unknown tank reads "unknown", and the game's tank goes to the car driven."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))   # the lmu_engineer folder, for pitwall

import tempfile
from types import SimpleNamespace as NS

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from pyqtgraph.Qt import QtCore, QtTest, QtWidgets

from pitwall.plan import planner as P
from pitwall.plan import race_data as RD
from pitwall.plan.planner_ui import PlannerHub, RaceSetupTab

VALK, VALK_ENTRY = "Aston Martin Valkyrie", "Aston Martin THOR Team 2026 #007:LM"
BMW, BMW_ENTRY = "BMW M Hybrid V8", "Team WRT 2026 #20:LM"
MODELS = {VALK_ENTRY: "Aston Martin Valkyrie LMH", BMW_ENTRY: "BMW M Hybrid V8"}


def hub(models):
    h = PlannerHub(tempfile.mkdtemp(prefix="vpw_tank_"))
    h.timer.stop()
    h.entry_models = lambda: models
    return h


def drive(h, entry, litres, klass="Hyper"):
    h._game_tank(NS(vehicle=entry, klass=klass), entry.split("#")[0].strip(), litres)


def pick(h, car, klass="Hypercar"):
    h.set_class(klass)
    h.set_car(car)


def test_live_tank():
    h = hub(MODELS)
    pick(h, VALK)
    assert not h.plan.get("tank_l")
    drive(h, BMW_ENTRY, 90.0)
    assert not h.plan.get("tank_l"), "another car's tank stays out of the plan"
    assert RD.learned_tanks(h.root) == {BMW: 90.0}, "and is remembered for the car driven"
    drive(h, "Garage 59 2026 #10:WEC", 110.0, "GT3")
    assert not h.plan.get("tank_l"), "another class's tank stays out too"
    drive(h, VALK_ENTRY, 105.0)
    assert h.plan.get("tank_l") == 105.0 and h.plan.sources["tank_l"] == P.SRC_GAME
    pick(h, BMW)
    assert h.plan.get("tank_l") == 90.0


def test_plan_started_by_lmu():
    models = {}                                  # no results file names the entry's car yet
    h = hub(models)
    h.plan.car, h.plan.klass = "Aston Martin THOR Team 2026", "Hypercar"
    drive(h, VALK_ENTRY, 105.0)
    assert h.plan.get("tank_l") == 105.0
    models.update(MODELS)                        # the session's results file turns up later
    pick(h, BMW)
    assert not h.plan.get("tank_l")
    pick(h, VALK)
    assert h.plan.get("tank_l") == 105.0


def test_typed_tank_wins():
    h = hub(MODELS)
    pick(h, VALK)
    h.plan.set_user("tank_l", 100.0)
    drive(h, VALK_ENTRY, 105.0)
    assert h.plan.get("tank_l") == 100.0


def test_unknown_shown():
    h = hub(MODELS)
    pick(h, VALK)
    tab = RaceSetupTab(h)
    ed = tab.panel.rows["tank_l"][0]
    tab.panel.refresh()
    assert ed.text() == "unknown", ed.text()
    tab.show()
    QtTest.QTest.mouseClick(ed.lineEdit(), QtCore.Qt.LeftButton)   # click in the field and type over it
    QtTest.QTest.keyClicks(ed, "95")
    QtTest.QTest.keyClick(ed, QtCore.Qt.Key_Return)
    assert h.plan.get("tank_l") == 95.0, (ed.text(), h.plan.get("tank_l"))
    assert RD.learned_tanks(h.root) == {VALK: 95.0}
    ed.setValue(0.0)
    assert ed.text() == "unknown" and "tank_l" not in h.plan.sources
    drive(h, VALK_ENTRY, 105.0)
    assert h.plan.get("tank_l") == 105.0, "a cleared tank is filled by the game"


if __name__ == "__main__":
    qa = QtWidgets.QApplication([])
    test_live_tank()
    test_plan_started_by_lmu()
    test_typed_tank_wins()
    test_unknown_shown()
    print("all tank tests ok")
