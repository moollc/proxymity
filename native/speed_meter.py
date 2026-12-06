"""Live speed (frames per second) from the progress numbers the app already reads. Pure arithmetic: nothing is added to the decode or encode work."""
from __future__ import annotations
import collections


class SpeedMeter:
    """update() once per poll with the current phase and frame; it returns text like '36 fps' (plus '2m 10s left' while decoding), or '' when there is nothing sound to say."""

    WINDOW_S = 10.0     # speed over the last 10 seconds of the same phase and clip
    MIN_SPAN_S = 2.0    # and never from less than 2 seconds of data

    def __init__(self):
        self._key = None
        self._pts: collections.deque = collections.deque(maxlen=64)

    def reset(self):
        self._key = None
        self._pts.clear()

    def update(self, key, phase: str, frame: int, frame_count: int, now: float, active: bool = True) -> str:
        if not active or phase not in ('decoding', 'encoding') or not frame or frame <= 0:
            self.reset()
            return ''
        k = (key, phase)
        if k != self._key:                      # another clip, another phase, another run: start again
            self._key = k
            self._pts.clear()
        if not self._pts or frame != self._pts[-1][1] or now - self._pts[-1][0] >= 1.0:
            self._pts.append((now, frame))
        while len(self._pts) > 2 and now - self._pts[0][0] > self.WINDOW_S:
            self._pts.popleft()
        (t0, f0), (t1, f1) = self._pts[0], self._pts[-1]
        if t1 - t0 < self.MIN_SPAN_S or f1 <= f0:
            return ''
        fps = (f1 - f0) / (t1 - t0)
        text = f'{fps:.0f} fps' if fps >= 10 else f'{fps:.1f} fps'
        if phase == 'decoding' and frame_count and frame_count > frame:   # while decoding there is no batch ETA, so say how long this clip has left
            left = int((frame_count - frame) / fps)
            text += f' · {left // 60}m {left % 60:02d}s left'
        return text
