"""Freeze log: what the app was doing whenever its window stopped responding.

The window beats the watchdog's clock on every tick. A background thread notices when the beats stop and
writes the window thread's call stack to freezes.log, so that a freeze can be traced to the code behind it.
"""
import os
import sys
import threading
import time
import traceback


class Watchdog:
    AFTER_S = 2.0            # no beat for this long is a freeze
    AGAIN_S = 5.0            # a long freeze is sampled again this often
    MAX_BYTES = 500_000      # an old log past this size is started again

    def __init__(self, path, after=None, again=None):
        self.path = path
        self.after = self.AFTER_S if after is None else after
        self.again = self.AGAIN_S if again is None else again
        self._main = threading.get_ident()
        self._beat = time.monotonic()
        self._stop = threading.Event()
        self._th = threading.Thread(target=self._run, daemon=True)
        self._th.start()

    def beat(self):
        self._beat = time.monotonic()

    def stop(self):
        self._stop.set()

    def _write(self, text):
        try:
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            big = os.path.exists(self.path) and os.path.getsize(self.path) > self.MAX_BYTES
            with open(self.path, "w" if big else "a", encoding="utf-8") as f:
                f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')}  {text}\n")
        except OSError:
            pass                                     # a log that cannot be written must not stop the app

    def _run(self):
        frozen, due = None, 0.0                      # the beat the freeze started from, when to sample next
        last = time.monotonic()
        while not self._stop.wait(min(0.25, self.after / 4)):
            now, beat = time.monotonic(), self._beat
            if now - last > max(1.0, self.after):    # this thread did not run either: the computer slept
                self._beat = beat = now
            last = now
            if frozen is not None and beat != frozen:
                self._write(f"responding again after {beat - frozen:.1f} s\n")
                frozen = None
            if now - beat > self.after and (frozen is None or now >= due):
                frame = sys._current_frames().get(self._main)
                stack = "".join(traceback.format_stack(frame)[-14:]) if frame is not None else "(no stack)"
                self._write(f"not responding for {now - beat:.1f} s\n{stack}")
                frozen, due = beat, now + self.again
