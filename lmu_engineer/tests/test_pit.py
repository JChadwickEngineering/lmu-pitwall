"""Headless validation of the pit window prediction against the simulated race."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))   # the lmu_engineer folder, for pitwall

import statistics
from pitwall.live import pit_analysis as analysis
from pitwall.game import sources

STEP = 0.2


def run(t_req, lead_times, use_due, seed=7, defaults=None, use_fuel=True):
    # pass 1: find entry and exit times for the player's stop
    m = sources.MockSource(seed=seed)
    m.advance(t_req)
    m.request_player_pit()
    t_in = t_out = None
    while t_out is None and m.t < t_req + 400:
        m.advance(STEP)
        if t_in is None and m.player.state != "RUN":
            t_in = m.t
        if t_in is not None and t_out is None and m.player.state == "RUN":
            t_out = m.t
    # pass 2: replay, predicting at the lead times
    m = sources.MockSource(seed=seed)
    tr, lr = analysis.StintTracker(), analysis.LapRecorder()
    lr.reset(m.L)
    tr.use_fuel = use_fuel
    if defaults:
        tr.default_stint.update(defaults)
    preds = {}
    targets = sorted(lead_times)
    done = set()

    def feed():
        s = m.snapshot()
        tr.update(s)
        me = next(c for c in s.cars if c.is_player)
        lr.update(s.session.et, me, s.telem(me.id))
        return s, me

    while m.t < t_req:
        m.advance(STEP)
        feed()
    m.request_player_pit()
    loss_cls = None
    while m.t < t_out + 1.0:
        m.advance(STEP)
        s, me = feed()
        for lead in targets:
            if lead not in done and m.t >= t_in - lead:
                done.add(lead)
                loss, n = tr.observed_loss(me.klass)
                t_ref = lr.ref_lap_time() or 94.0
                if loss is None:
                    loss = 48.0
                rj = analysis.predict_rejoin(me, s.cars, s.session.track_len, t_ref, loss, tr,
                                             assume_due=use_due, et=s.session.et)
                preds[lead] = (rj.place_class_after, rj.place_class_now, loss)
    s = m.snapshot()
    L = s.session.track_len
    me = next(c for c in s.cars if c.is_player)
    actual = 1 + sum(1 for c in s.cars if c.klass == me.klass and c.id != me.id
                     and (c.laps + c.lap_dist / L) > (me.laps + me.lap_dist / L))
    return preds, actual, t_in, t_out


if __name__ == "__main__":
    SEED = int(sys.argv[1]) if len(sys.argv) > 1 else 7
    leads = [90, 45, 15, 0]
    for use_due, use_fuel in ((False, False), (True, False), (True, True)):
        errs = {l: [] for l in leads}
        print(f"\nassume_due={use_due} use_fuel={use_fuel}")
        for t_req in (900, 1300, 1800, 2400, 3000, 3600):
            preds, actual, t_in, t_out = run(t_req, leads, use_due, seed=SEED, use_fuel=use_fuel)
            line = f"req {t_req:5d}s  in {t_in:7.1f}  out {t_out:7.1f}  actual class P{actual:2d} | "
            for l in leads:
                if l in preds:
                    pa, pn, loss = preds[l]
                    errs[l].append(pa - actual)
                    line += f"lead{l:3d}s: P{pa:2d} (now P{pn:2d}, err {pa - actual:+d})  "
            print(line)
        print("mean abs error by lead:", {l: round(statistics.mean(abs(e) for e in v), 2) for l, v in errs.items() if v})
