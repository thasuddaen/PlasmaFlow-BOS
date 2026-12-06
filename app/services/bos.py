"""BOS image processing and parameter suggestions."""

import base64

import cv2
import numpy as np

from app.config import COLORMAPS, DEFAULT_COVERAGE_THRESHOLD, DISPLAY_FULL_SCALE, MEDIAN_KSIZE, RAW_DISPLAY_MAX_W
from app.services.alignment import _estimate_shift
from app.services.rendering import _stamp_footer
from app.services.roi import _crop_diff


def compute_diff(ref_bytes: bytes, test_bytes: bytes, roi_norm: tuple = None, align: bool = False,
                  denoise: bool = False):
    """Computes the grayscale absolute difference between two images."""
    ref = cv2.imdecode(np.frombuffer(ref_bytes, np.uint8), cv2.IMREAD_COLOR)
    test = cv2.imdecode(np.frombuffer(test_bytes, np.uint8), cv2.IMREAD_COLOR)
    if ref is None or test is None:
        raise ValueError("Could not decode one or both images. Check the file format.")

    if ref.shape != test.shape:
        test = cv2.resize(test, (ref.shape[1], ref.shape[0]))

    ref_gray = cv2.cvtColor(ref, cv2.COLOR_BGR2GRAY)
    test_gray = cv2.cvtColor(test, cv2.COLOR_BGR2GRAY)

    shift_info = None
    if align:
        shift_info = _estimate_shift(ref_gray, test_gray)
        dx, dy = shift_info["dx"], shift_info["dy"]
        # Undo the measured shift.
        M = np.array([[1, 0, -dx], [0, 1, -dy]], dtype=np.float32)
        test_gray = cv2.warpAffine(
            test_gray, M, (test_gray.shape[1], test_gray.shape[0]),
            flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE,
        )

    if roi_norm is not None:
        nx, ny, nw, nh = roi_norm
        H, W = ref_gray.shape
        # Clamp ROI to image bounds.
        rx = max(0, min(int(nx * W), W - 1))
        ry = max(0, min(int(ny * H), H - 1))
        rw = min(max(1, int(nw * W)), W - rx)
        rh = min(max(1, int(nh * H)), H - ry)
        ref_gray = ref_gray[ry:ry + rh, rx:rx + rw]
        test_gray = test_gray[ry:ry + rh, rx:rx + rw]

    diff = cv2.absdiff(ref_gray, test_gray)
    if denoise and diff.shape[0] >= MEDIAN_KSIZE and diff.shape[1] >= MEDIAN_KSIZE:
        diff = cv2.medianBlur(diff, MEDIAN_KSIZE)
    return diff, shift_info


def run_bos(
    ref_bytes: bytes,
    test_bytes: bytes,
    colormap: str = "JET",
    gain: float = 1.0,
    threshold: int = DEFAULT_COVERAGE_THRESHOLD,
    noise_floor: int = 0,
    roi_norm: tuple = None,
    align: bool = False,
    denoise: bool = False,
    control_peak: float = None,
    control_mean: float = None,
    ref_seconds: float = None,
) -> tuple:
    """Runs the full BOS diff pipeline and renders the result images."""
    diff_full, shift_info = compute_diff(ref_bytes, test_bytes, None, align=align, denoise=denoise)
    # Pre-footer image size.
    img_h, img_w = diff_full.shape
    stats_diff = _crop_diff(diff_full, roi_norm) if roi_norm is not None else diff_full

    # Peak = 99th percentile.
    peak = int(round(float(np.percentile(stats_diff, 99))))
    mean = round(float(stats_diff.mean()), 2)
    coverage = round(float(np.count_nonzero(stats_diff > threshold)) / stats_diff.size * 100.0, 2)

    # Display rendering.
    render_diff = diff_full

    if noise_floor > 0:
        render_diff = render_diff.copy()
        render_diff[render_diff <= noise_floor] = 0

    scale = 255.0 / DISPLAY_FULL_SCALE
    diff_vis = np.clip(render_diff.astype(np.float32) * scale * gain, 0, 255).astype(np.uint8)

    cmap = COLORMAPS.get(colormap.upper(), cv2.COLORMAP_JET)
    diff_color = cv2.applyColorMap(diff_vis, cmap)

    if ref_seconds is not None:
        # Video mode: show which second the reference frame came from instead
        # of the align/denoise flags, which stay fixed for the whole export.
        ref_m, ref_s = divmod(int(round(ref_seconds)), 60)
        settings_extra = f"RefTime: {ref_m:02d}:{ref_s:02d}"
    else:
        align_text = f"Align: {'ON' if align else 'OFF'}"
        denoise_text = f"Denoise: {'ON' if denoise else 'OFF'}"
        settings_extra = f"{align_text} | {denoise_text}"
    roi_text = ""
    if roi_norm is not None:
        _, _, nw, nh = roi_norm
        roi_text = f" | ROI: {nw * 100:.0f}%x{nh * 100:.0f}%"
    footer = [
        f"Cmap: {colormap.upper()} | Gain: {gain}x | NoiseFloor: {noise_floor} | "
        f"Thresh: {threshold} | {settings_extra}{roi_text}",
        f"Peak: {peak} | Mean: {mean} | Cov: {coverage}% (diff>{threshold})",
    ]
    # Noise baseline footer line.
    if control_peak is not None and control_mean is not None:
        footer.append(f"Noise Baseline (Ref1 vs Ref2): Peak: {control_peak}, Mean: {control_mean}")

    final_gray = _stamp_footer(diff_vis, footer)
    final_color = _stamp_footer(diff_color, footer)
    _, gray_buf = cv2.imencode(".png", final_gray)
    _, color_buf = cv2.imencode(".png", final_color)

    # Raw (unprocessed) diff.
    if align or denoise:
        diff_raw_full, _ = compute_diff(ref_bytes, test_bytes, None, align=False, denoise=False)
    else:
        diff_raw_full = diff_full
    raw_stats_diff = _crop_diff(diff_raw_full, roi_norm) if roi_norm is not None else diff_raw_full
    raw_peak = int(round(float(np.percentile(raw_stats_diff, 99))))
    raw_mean = round(float(raw_stats_diff.mean()), 2)
    raw_vis = np.clip(diff_raw_full.astype(np.float32) * scale, 0, 255).astype(np.uint8)
    # Shrink for display.
    if raw_vis.shape[1] > RAW_DISPLAY_MAX_W:
        rs = RAW_DISPLAY_MAX_W / raw_vis.shape[1]
        raw_vis = cv2.resize(raw_vis, (RAW_DISPLAY_MAX_W, max(1, int(round(raw_vis.shape[0] * rs)))),
                             interpolation=cv2.INTER_AREA)
    raw_footer = [
        "RAW - no align, no denoise, no noise floor",
        f"Peak: {raw_peak} | Mean: {raw_mean}",
    ]
    if control_peak is not None and control_mean is not None:
        raw_footer.append(f"Noise Baseline (Ref1 vs Ref2): Peak: {control_peak}, Mean: {control_mean}")
    final_raw = _stamp_footer(raw_vis, raw_footer)
    _, raw_buf = cv2.imencode(".png", final_raw)

    # Thresholded view.
    thresh_vis = np.where(diff_full > threshold, 255, 0).astype(np.uint8)
    thresh_footer = [
        f"THRESHOLDED - threshold: {threshold} | {settings_extra}",
        f"Coverage: {coverage}%",
    ]
    if control_peak is not None and control_mean is not None:
        thresh_footer.append(f"Noise Baseline (Ref1 vs Ref2): Peak: {control_peak}, Mean: {control_mean}")
    final_thresh = _stamp_footer(thresh_vis, thresh_footer)
    _, thresh_buf = cv2.imencode(".png", final_thresh)

    result = {
        "grayscale": base64.b64encode(gray_buf).decode(),
        "color": base64.b64encode(color_buf).decode(),
        "raw": base64.b64encode(raw_buf).decode(),
        "thresholded": base64.b64encode(thresh_buf).decode(),
        "stats": {
            "peak": peak,
            "mean": mean,
            "coverage": coverage,
        },
        "align_shift": {"dx": shift_info["dx"], "dy": shift_info["dy"]} if shift_info else None,
        "image_width": img_w,
        "image_height": img_h,
    }
    return result, diff_full


def _suggest_levels(diff) -> tuple:
    """Noise floor and threshold from the noise itself, not the signal.

    Most pixels in a BOS diff are flat background. The median sits in that
    background, and the median absolute deviation (MAD) measures its spread
    while ignoring the bright flow pixels. Setting the floor a few spreads
    above the background hides the noise but keeps real flow. This does not
    creep up when the signal gets stronger, which the old percentile method
    did.
    """
    d = diff.astype(np.float32).ravel()
    med = float(np.median(d))
    mad = float(np.median(np.abs(d - med)))
    sigma = 1.4826 * mad          # MAD to standard-deviation estimate
    if sigma < 1.0:
        sigma = 1.0               # keep a small band on very flat images
    floor = int(round(min(60, max(0, med + 3.0 * sigma))))
    thresh = int(round(min(80, max(1, med + 4.0 * sigma))))
    if thresh < floor:
        thresh = floor
    return floor, thresh
