"""Image registration using corner phase correlation."""

import cv2
import numpy as np

from app.config import CORNER_FRACTION


def _phase_corr_shift(ref_patch: np.ndarray, test_patch: np.ndarray) -> tuple:
    """Returns the phase-correlation shift between two patches."""
    if ref_patch.shape[0] < 2 or ref_patch.shape[1] < 2:
        return 0.0, 0.0
    win = cv2.createHanningWindow((ref_patch.shape[1], ref_patch.shape[0]), cv2.CV_32F)
    (dx, dy), _ = cv2.phaseCorrelate(ref_patch.astype(np.float32), test_patch.astype(np.float32), win)
    if not (np.isfinite(dx) and np.isfinite(dy)):
        return 0.0, 0.0
    return dx, dy


def _estimate_shift(ref_gray: np.ndarray, test_gray: np.ndarray) -> dict:
    """Estimates the whole-frame shift from the four image corners."""
    H, W = ref_gray.shape
    if H < 4 or W < 4:
        return {"dx": 0.0, "dy": 0.0, "corners": {}}
    ch = min(H, max(2, int(H * CORNER_FRACTION)))
    cw = min(W, max(2, int(W * CORNER_FRACTION)))
    corners = {
        "top_left": (slice(0, ch), slice(0, cw)),
        "top_right": (slice(0, ch), slice(W - cw, W)),
        "bottom_left": (slice(H - ch, H), slice(0, cw)),
        "bottom_right": (slice(H - ch, H), slice(W - cw, W)),
    }

    per_corner = {}
    for name, (ys, xs) in corners.items():
        dx, dy = _phase_corr_shift(ref_gray[ys, xs], test_gray[ys, xs])
        per_corner[name] = {"dx": round(dx, 3), "dy": round(dy, 3)}

    dxs = [v["dx"] for v in per_corner.values()]
    dys = [v["dy"] for v in per_corner.values()]
    dx_med = float(np.median(dxs))
    dy_med = float(np.median(dys))

    return {"dx": round(dx_med, 3), "dy": round(dy_med, 3), "corners": per_corner}
