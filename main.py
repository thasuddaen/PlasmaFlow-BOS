import base64
import csv
import io
import json
import os
import shutil
import threading
import uuid
import zipfile
from datetime import datetime

import cv2
import numpy as np
from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles

app = FastAPI(title="BOS Image Analysis")

COLORMAPS = {
    "JET": cv2.COLORMAP_JET,
    "TURBO": cv2.COLORMAP_TURBO,
    "VIRIDIS": cv2.COLORMAP_VIRIDIS,
}

DEFAULT_COVERAGE_THRESHOLD = 1
# Median blur kernel size.
MEDIAN_KSIZE = 5
# Extra frames sampled across a clip when suggesting video Auto values.
SUGGEST_SAMPLE_COUNT = 4

# Diff-to-white display scale.
DISPLAY_FULL_SCALE = 64

# Max width for the Raw preview image.
RAW_DISPLAY_MAX_W = 2000

# Run log CSV.
RUNS_FILE = "runs.csv"
RUNS_HEADER = [
    "run_id", "datetime", "gas_type", "flow_rate", "plasma_status", "plasma_condition",
    "is_control", "cam_type", "iso", "shutter", "aperture", "nozzle_dist",
    "lighting", "notes", "ref_file", "test_file", "colormap", "gain", "noise_floor",
    "threshold", "align", "peak", "mean", "coverage", "denoise",
]
ROI_REGIONS_FILE = "roi_regions.csv"
ROI_REGIONS_HEADER = [
    "run_id", "roi_name", "role", "mean", "peak", "std", "coverage", "snr_mean", "snr_std",
]

# Video mode file storage.
VIDEOS_DIR = "videos"
os.makedirs(VIDEOS_DIR, exist_ok=True)

VIDEO_RUNS_FILE = "video_runs.csv"
VIDEO_RUNS_HEADER = [
    "run_id", "datetime", "video_filename", "ref_frame", "start_frame", "end_frame",
    "frame_step", "fps_out", "frames_exported", "colormap", "gain", "noise_floor",
    "threshold", "align", "denoise", "peak_max", "mean_avg", "coverage_avg",
    "gas_type", "flow_rate", "plasma_status", "plasma_condition", "cam_type", "focus",
    "iso", "shutter", "aperture", "nozzle_dist", "lighting", "notes",
]

# Max frames per video export.
MAX_EXPORT_FRAMES = 400

# In-memory export jobs, keyed by job_id, so the client can poll render progress.
EXPORT_JOBS = {}
EXPORT_JOBS_LOCK = threading.Lock()


def _append_csv(path: str, header: list, rows: list):
    """Appends rows to a CSV file."""
    file_exists = os.path.isfile(path)
    with open(path, mode="a", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        if not file_exists:
            writer.writerow(header)
        writer.writerows(rows)


CORNER_FRACTION = 0.15  # corner patch size for alignment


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


def _stamp_footer(img, lines):
    """Stamps a text footer onto an image."""
    h, w = img.shape[:2]
    font = cv2.FONT_HERSHEY_SIMPLEX
    font_scale = max(0.5, w / 1200)
    thickness = max(1, int(w / 1000))
    text_h = max(cv2.getTextSize(line, font, font_scale, thickness)[0][1] for line in lines)

    # Wrap long lines.
    rows = []
    for line in lines:
        current = ""
        for seg in line.split(" | "):
            candidate = f"{current} | {seg}" if current else seg
            if current and cv2.getTextSize(candidate, font, font_scale, thickness)[0][0] + 40 > w:
                rows.append(current)
                # Continuation line prefix.
                current = f"| {seg}"
            else:
                current = candidate
        rows.append(current)

    line_h = int(text_h * 1.8)
    footer_h = max(40, int(h * 0.05))
    if len(rows) > 1:
        footer_h = max(footer_h, line_h * len(rows))

    if img.ndim == 2:
        footer = np.zeros((footer_h, w), dtype=np.uint8)
        text_color = 255
    else:
        footer = np.zeros((footer_h, w, 3), dtype=np.uint8)
        text_color = (255, 255, 255)

    # Center rows vertically.
    top_pad = (footer_h - line_h * len(rows)) / 2
    for i, row in enumerate(rows):
        text_y = int(top_pad + (i + 0.5) * line_h + text_h / 2)
        cv2.putText(footer, row, (20, text_y), font, font_scale, text_color, thickness, cv2.LINE_AA)
    return cv2.vconcat([img, footer])


@app.get("/")
async def root():
    """Landing page."""
    return FileResponse("static/home.html")


@app.get("/reftest")
async def reftest_page():
    """Ref/Test photo analysis page."""
    return FileResponse("static/index.html")


@app.get("/video")
async def video_page():
    """Video mode page."""
    return FileResponse("static/video.html")


@app.post("/analyze")
async def analyze(
    reference: UploadFile = File(...),
    test: UploadFile = File(...),
    colormap: str = Form("JET"),
    gain: float = Form(1.0),
    threshold: int = Form(DEFAULT_COVERAGE_THRESHOLD),
    noise_floor: int = Form(0),
    align: bool = Form(False),
    denoise: bool = Form(False),
    roi_x: float = Form(0.0),
    roi_y: float = Form(0.0),
    roi_w: float = Form(0.0),
    roi_h: float = Form(0.0),
    rois: str = Form(""),
    gas_type: str = Form("None"),
    flow_rate: str = Form(""),
    plasma_status: str = Form("OFF"),
    plasma_condition: str = Form(""),
    is_control: str = Form("OFF"),
    control_peak: float = Form(None),
    control_mean: float = Form(None),
    CamType: str = Form(""),
    Focus: str = Form(""),
    Iso: str = Form(""),
    Shutter: str = Form(""),
    Aperture: str = Form(""),
    NozDist: str = Form(""),
    Light: str = Form(""),
    Notes: str = Form(""),
):
    """Runs BOS analysis and logs the run."""
    ref_bytes = await reference.read()
    test_bytes = await test.read()

    # Empty ROI means whole image.
    roi_norm = (roi_x, roi_y, roi_w, roi_h) if roi_w > 0 and roi_h > 0 else None

    try:
        result, diff_full = run_bos(
            ref_bytes, test_bytes, colormap, gain=gain, threshold=threshold,
            noise_floor=noise_floor, roi_norm=roi_norm, align=align, denoise=denoise,
            control_peak=control_peak, control_mean=control_mean,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    # Reuses diff_full from run_bos.
    roi_result = None
    if rois:
        try:
            roi_list = json.loads(rois)
        except (ValueError, TypeError):
            raise HTTPException(status_code=400, detail="rois must be a valid JSON list.")
        if isinstance(roi_list, list) and roi_list:
            try:
                roi_result = analyze_roi_list(diff_full, roi_list, threshold)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc))

    # Log the run.
    now = datetime.now()
    run_id = now.strftime("%Y%m%d_%H%M%S_%f")
    timestamp = now.strftime("%Y-%m-%d %H:%M:%S")

    _append_csv(RUNS_FILE, RUNS_HEADER, [[
        run_id, timestamp, gas_type, flow_rate, plasma_status, plasma_condition,
        is_control, CamType, Iso, Shutter, Aperture, NozDist,
        Light, Notes, reference.filename, test.filename, colormap, gain, noise_floor,
        threshold, "ON" if align else "OFF",
        result["stats"]["peak"], result["stats"]["mean"], result["stats"]["coverage"],
        "ON" if denoise else "OFF",
    ]])

    if roi_result:
        _append_csv(ROI_REGIONS_FILE, ROI_REGIONS_HEADER, [
            [run_id, r["name"], r["role"], r["mean"], r["peak"], r["std"], r["coverage"],
             "" if r["snr_mean"] is None else r["snr_mean"],
             "" if r["snr_std"] is None else r["snr_std"]]
            for r in roi_result["rois"]
        ])

    result["run_id"] = run_id
    result["datetime"] = timestamp
    result["rois"] = roi_result
    return result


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


@app.post("/suggest_params")
async def suggest_params(
    reference: UploadFile = File(...),
    test: UploadFile = File(...),
    roi_x: float = Form(0.0),
    roi_y: float = Form(0.0),
    roi_w: float = Form(0.0),
    roi_h: float = Form(0.0),
    align: bool = Form(False),
    denoise: bool = Form(False),
):
    """Suggests noise_floor and threshold from the diff."""
    ref_bytes = await reference.read()
    test_bytes = await test.read()

    # Empty ROI means whole image.
    roi_norm = (roi_x, roi_y, roi_w, roi_h) if roi_w > 0 and roi_h > 0 else None

    try:
        diff, _ = compute_diff(ref_bytes, test_bytes, None, align=align, denoise=denoise)
        if roi_norm is not None:
            diff = _crop_diff(diff, roi_norm)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    floor, thresh = _suggest_levels(diff)
    return {"noise_floor": floor, "threshold": thresh}


def _crop_diff(diff, roi_norm: tuple):
    """Crops a diff to a normalized ROI."""
    nx, ny, nw, nh = roi_norm
    H, W = diff.shape
    rx = max(0, min(int(nx * W), W - 1))
    ry = max(0, min(int(ny * H), H - 1))
    rw = min(max(1, int(nw * W)), W - rx)
    rh = min(max(1, int(nh * H)), H - ry)
    return diff[ry:ry + rh, rx:rx + rw]


def _roi_stats(sub, threshold: int) -> dict:
    """Computes stats for one ROI."""
    return {
        "mean": round(float(sub.mean()), 2),
        "peak": int(round(float(np.percentile(sub, 99)))),
        "std": round(float(sub.std()), 2),
        "coverage": round(float(np.count_nonzero(sub > threshold)) / sub.size * 100.0, 2),
        "pixels": int(sub.size),
    }


def analyze_roi_list(diff, roi_list: list, threshold: int) -> dict:
    """Computes stats and SNR for a list of named ROIs."""
    rows = []
    bg_means, bg_stds = [], []
    for i, roi in enumerate(roi_list):
        try:
            roi_norm = (float(roi["x"]), float(roi["y"]), float(roi["w"]), float(roi["h"]))
        except (KeyError, TypeError, ValueError):
            raise ValueError(f"ROI #{i + 1} needs numeric x, y, w, h.")
        role = roi.get("role", "signal")
        name = str(roi.get("name") or f"ROI {i + 1}")

        stats = _roi_stats(_crop_diff(diff, roi_norm), threshold)
        stats["name"] = name
        stats["role"] = role
        rows.append(stats)
        if role == "background":
            bg_means.append(stats["mean"])
            bg_stds.append(stats["std"])

    bg_mean = round(sum(bg_means) / len(bg_means), 2) if bg_means else None
    bg_std = round(sum(bg_stds) / len(bg_stds), 2) if bg_stds else None

    for row in rows:
        row["snr_mean"] = round(row["mean"] / bg_mean, 2) if bg_mean else None
        row["snr_std"] = round(row["mean"] / bg_std, 2) if bg_std else None

    return {
        "rois": rows,
        "background": {"mean": bg_mean, "std": bg_std},
        "threshold": threshold,
    }


@app.post("/analyze_rois")
async def analyze_rois(
    reference: UploadFile = File(...),
    test: UploadFile = File(...),
    rois: str = Form(...),
    threshold: int = Form(DEFAULT_COVERAGE_THRESHOLD),
    align: bool = Form(False),
    denoise: bool = Form(False),
):
    """Analyzes named ROIs against one diff. Display-only."""
    ref_bytes = await reference.read()
    test_bytes = await test.read()

    try:
        roi_list = json.loads(rois)
    except (ValueError, TypeError):
        raise HTTPException(status_code=400, detail="rois must be a valid JSON list.")
    if not isinstance(roi_list, list) or not roi_list:
        raise HTTPException(status_code=400, detail="rois must be a non-empty list.")

    try:
        diff, _ = compute_diff(ref_bytes, test_bytes, None, align=align, denoise=denoise)
        return analyze_roi_list(diff, roi_list, threshold)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/diff_preview")
async def diff_preview(
    reference: UploadFile = File(...),
    test: UploadFile = File(...),
    align: bool = Form(False),
):
    """Returns a contrast-stretched diff preview."""
    ref_bytes = await reference.read()
    test_bytes = await test.read()

    try:
        diff, _ = compute_diff(ref_bytes, test_bytes, None, align=align)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    diff = cv2.medianBlur(diff, MEDIAN_KSIZE)

    # Contrast stretch.
    lo, hi = np.percentile(diff, (2, 98))
    if hi <= lo:
        hi = lo + 1.0
    stretched = np.clip((diff.astype(np.float32) - lo) * (255.0 / (hi - lo)), 0, 255).astype(np.uint8)

    _, buf = cv2.imencode(".png", stretched)
    H, W = diff.shape
    return {
        "preview": base64.b64encode(buf).decode(),
        "width": W,
        "height": H,
    }


# ===== Video mode =====

def _video_path(video_id: str) -> str:
    """Resolves a video_id to its file path."""
    folder = os.path.join(VIDEOS_DIR, video_id)
    if not os.path.isdir(folder):
        raise HTTPException(status_code=404, detail="Unknown video_id. Upload the video first.")
    for name in os.listdir(folder):
        if name.startswith("source."):
            return os.path.join(folder, name)
    raise HTTPException(status_code=404, detail="Video file missing on server.")


def _open_capture(video_id: str):
    """Opens a VideoCapture for a video_id."""
    path = _video_path(video_id)
    cap = cv2.VideoCapture(path)
    if not cap.isOpened():
        cap.release()
        raise HTTPException(status_code=400, detail="Could not open video file.")
    return cap, path


def _read_frame(cap, index: int) -> np.ndarray:
    """Reads one frame by index."""
    frame_count = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
    if frame_count > 0:
        index = max(0, min(index, frame_count - 1))
    else:
        index = max(0, index)
    cap.set(cv2.CAP_PROP_POS_FRAMES, index)
    ok, frame = cap.read()
    if not ok or frame is None:
        raise HTTPException(status_code=400, detail=f"Could not read frame {index} from video.")
    return frame


def _encode_png_bytes(frame: np.ndarray) -> bytes:
    ok, buf = cv2.imencode(".png", frame)
    if not ok:
        raise HTTPException(status_code=500, detail="Failed to encode frame.")
    return buf.tobytes()


@app.post("/video/upload")
async def video_upload(video: UploadFile = File(...)):
    """Saves an uploaded video and returns its metadata."""
    video_id = uuid.uuid4().hex
    folder = os.path.join(VIDEOS_DIR, video_id)
    os.makedirs(folder, exist_ok=True)
    ext = os.path.splitext(video.filename or "")[1] or ".mp4"
    dest = os.path.join(folder, f"source{ext}")
    with open(dest, "wb") as f:
        f.write(await video.read())

    cap = cv2.VideoCapture(dest)
    if not cap.isOpened():
        cap.release()
        shutil.rmtree(folder, ignore_errors=True)
        raise HTTPException(status_code=400, detail="Could not open uploaded video. Check the file format.")

    fps = cap.get(cv2.CAP_PROP_FPS) or 0.0
    frame_count = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
    width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
    height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    cap.release()

    if frame_count <= 0:
        # Fallback: scan frames manually.
        cap = cv2.VideoCapture(dest)
        frame_count = 0
        while True:
            ok, _ = cap.read()
            if not ok:
                break
            frame_count += 1
        cap.release()

    if frame_count <= 0:
        shutil.rmtree(folder, ignore_errors=True)
        raise HTTPException(status_code=400, detail="Video has no readable frames.")

    return {
        "video_id": video_id,
        "filename": video.filename,
        "fps": round(fps, 3) if fps else None,
        "frame_count": frame_count,
        "width": width,
        "height": height,
        "duration": round(frame_count / fps, 2) if fps else None,
    }


@app.get("/video/{video_id}/frame/{index}")
async def video_frame(video_id: str, index: int):
    """Returns one video frame as JPEG."""
    cap, _ = _open_capture(video_id)
    try:
        frame = _read_frame(cap, index)
    finally:
        cap.release()
    ok, buf = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 88])
    if not ok:
        raise HTTPException(status_code=500, detail="Failed to encode frame.")
    return Response(content=buf.tobytes(), media_type="image/jpeg")


@app.post("/video/{video_id}/analyze_frame")
async def video_analyze_frame(
    video_id: str,
    ref_frame: int = Form(...),
    test_frame: int = Form(...),
    colormap: str = Form("JET"),
    gain: float = Form(1.0),
    threshold: int = Form(DEFAULT_COVERAGE_THRESHOLD),
    noise_floor: int = Form(0),
    align: bool = Form(False),
    denoise: bool = Form(False),
    roi_x: float = Form(0.0),
    roi_y: float = Form(0.0),
    roi_w: float = Form(0.0),
    roi_h: float = Form(0.0),
):
    """Diffs two frames of a video. Display-only."""
    cap, _ = _open_capture(video_id)
    try:
        fps = cap.get(cv2.CAP_PROP_FPS) or 0.0
        ref_arr = _read_frame(cap, ref_frame)
        test_arr = _read_frame(cap, test_frame)
    finally:
        cap.release()

    ref_seconds = (ref_frame / fps) if fps else None
    roi_norm = (roi_x, roi_y, roi_w, roi_h) if roi_w > 0 and roi_h > 0 else None
    try:
        result, _ = run_bos(
            _encode_png_bytes(ref_arr), _encode_png_bytes(test_arr), colormap,
            gain=gain, threshold=threshold, noise_floor=noise_floor,
            roi_norm=roi_norm, align=align, denoise=denoise, ref_seconds=ref_seconds,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    result["ref_frame"] = ref_frame
    result["test_frame"] = test_frame
    return result


@app.post("/video/{video_id}/suggest_params")
async def video_suggest_params(
    video_id: str,
    ref_frame: int = Form(...),
    test_frame: int = Form(...),
    roi_x: float = Form(0.0),
    roi_y: float = Form(0.0),
    roi_w: float = Form(0.0),
    roi_h: float = Form(0.0),
    align: bool = Form(False),
    denoise: bool = Form(False),
):
    """Suggests noise_floor and threshold for the whole clip.

    The chosen floor and threshold get applied to every frame on export, so
    one frame pair is a weak basis. This diffs the reference against several
    frames spread across the clip and takes the median of each suggestion,
    which lands on levels that hold up across the whole video.
    """
    cap, _ = _open_capture(video_id)
    try:
        frame_count = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
        # Sample the current test frame plus a few spread across the clip.
        sample_frames = {test_frame}
        if frame_count > 1:
            for i in range(1, SUGGEST_SAMPLE_COUNT + 1):
                sample_frames.add(int(round(i * (frame_count - 1) / (SUGGEST_SAMPLE_COUNT + 1))))
        sample_frames.discard(ref_frame)
        if not sample_frames:
            sample_frames = {test_frame}

        ref_bytes = _encode_png_bytes(_read_frame(cap, ref_frame))
        roi_norm = (roi_x, roi_y, roi_w, roi_h) if roi_w > 0 and roi_h > 0 else None

        floors, threshs = [], []
        for idx in sorted(sample_frames):
            try:
                test_arr = _read_frame(cap, idx)
                diff, _ = compute_diff(ref_bytes, _encode_png_bytes(test_arr), None, align=align, denoise=denoise)
                if roi_norm is not None:
                    diff = _crop_diff(diff, roi_norm)
            except (ValueError, HTTPException):
                continue
            f, t = _suggest_levels(diff)
            floors.append(f)
            threshs.append(t)
    finally:
        cap.release()

    if not floors:
        raise HTTPException(status_code=400, detail="Could not read frames to suggest values.")

    return {
        "noise_floor": int(round(float(np.median(floors)))),
        "threshold": int(round(float(np.median(threshs)))),
    }


def _run_export_job(job_id: str, video_id: str, params: dict):
    """Renders the diff video(s) in a background thread, updating job progress."""
    job = EXPORT_JOBS[job_id]
    frame_indices = params["frame_indices"]
    roi_norm = params["roi_norm"]
    include_color = params["include_color"]
    include_gray = params["include_gray"]
    out_fps = params["out_fps"]

    cap = cv2.VideoCapture(params["path"])
    export_fps = cap.get(cv2.CAP_PROP_FPS) or 0.0
    ref_seconds = (params["ref_frame"] / export_fps) if export_fps else None
    color_path = os.path.join(VIDEOS_DIR, video_id, f"export_color_{job_id}.mp4")
    gray_path = os.path.join(VIDEOS_DIR, video_id, f"export_gray_{job_id}.mp4")
    fourcc = cv2.VideoWriter_fourcc(*"mp4v")
    color_writer = None
    gray_writer = None
    stats_rows = []
    peaks, means, coverages = [], [], []

    try:
        ref_bytes = params["ref_bytes"]
        for i, idx in enumerate(frame_indices):
            if job.get("cancelled"):
                return
            ok = cap.set(cv2.CAP_PROP_POS_FRAMES, idx)
            read_ok, test_arr = cap.read()
            if not read_ok or test_arr is None:
                job["error"] = f"Could not read frame {idx}."
                return
            result, _ = run_bos(
                ref_bytes, _encode_png_bytes(test_arr), params["colormap"],
                gain=params["gain"], threshold=params["threshold"], noise_floor=params["noise_floor"],
                roi_norm=roi_norm, align=params["align"], denoise=params["denoise"], ref_seconds=ref_seconds,
            )

            if include_color:
                color_img = cv2.imdecode(np.frombuffer(base64.b64decode(result["color"]), np.uint8), cv2.IMREAD_COLOR)
                if color_writer is None:
                    ch, cw = color_img.shape[:2]
                    color_writer = cv2.VideoWriter(color_path, fourcc, out_fps, (cw, ch))
                color_writer.write(color_img)
            if include_gray:
                gray_img = cv2.imdecode(np.frombuffer(base64.b64decode(result["grayscale"]), np.uint8), cv2.IMREAD_GRAYSCALE)
                gray_bgr = cv2.cvtColor(gray_img, cv2.COLOR_GRAY2BGR)
                if gray_writer is None:
                    gh, gw = gray_bgr.shape[:2]
                    gray_writer = cv2.VideoWriter(gray_path, fourcc, out_fps, (gw, gh))
                gray_writer.write(gray_bgr)

            stats = result["stats"]
            shift = result.get("align_shift") or {}
            stats_rows.append([idx, stats["peak"], stats["mean"], stats["coverage"],
                               shift.get("dx", ""), shift.get("dy", "")])
            peaks.append(stats["peak"]); means.append(stats["mean"]); coverages.append(stats["coverage"])
            job["progress"] = i + 1
    except Exception as exc:  # noqa: BLE001 - surface any render error to the client
        job["error"] = str(exc)
        return
    finally:
        cap.release()
        if color_writer is not None:
            color_writer.release()
        if gray_writer is not None:
            gray_writer.release()
        # Drop partial temp files if the render was cancelled or errored out.
        if job.get("cancelled") or job.get("error"):
            for p in (color_path, gray_path):
                try:
                    os.remove(p)
                except OSError:
                    pass

    if job.get("cancelled"):
        return

    csv_buf = io.StringIO()
    writer = csv.writer(csv_buf)
    writer.writerow(["frame_index", "peak", "mean", "coverage", "align_dx", "align_dy"])
    writer.writerows(stats_rows)

    zip_buf = io.BytesIO()
    with zipfile.ZipFile(zip_buf, "w", zipfile.ZIP_DEFLATED) as zf:
        if include_color and os.path.isfile(color_path):
            zf.write(color_path, "diff_color.mp4")
        if include_gray and os.path.isfile(gray_path):
            zf.write(gray_path, "diff_gray.mp4")
        zf.writestr("frame_stats.csv", csv_buf.getvalue())

    for p in (color_path, gray_path):
        try:
            os.remove(p)
        except OSError:
            pass

    now = datetime.now()
    run_id = now.strftime("%Y%m%d_%H%M%S_%f")
    _append_csv(VIDEO_RUNS_FILE, VIDEO_RUNS_HEADER, [[
        run_id, now.strftime("%Y-%m-%d %H:%M:%S"), os.path.basename(params["path"]),
        params["ref_frame"], frame_indices[0], frame_indices[-1], params["frame_step"],
        round(out_fps, 3), len(frame_indices), params["colormap"], params["gain"],
        params["noise_floor"], params["threshold"], "ON" if params["align"] else "OFF",
        "ON" if params["denoise"] else "OFF",
        max(peaks) if peaks else "", round(sum(means) / len(means), 2) if means else "",
        round(sum(coverages) / len(coverages), 2) if coverages else "",
        params["gas_type"], params["flow_rate"], params["plasma_status"], params["plasma_condition"],
        params["CamType"], params["Focus"], params["Iso"], params["Shutter"], params["Aperture"],
        params["NozDist"], params["Light"], params["Notes"],
    ]])

    job["zip"] = zip_buf.getvalue()
    job["filename"] = f"bos_video_diff_{run_id}.zip"
    job["done"] = True


@app.post("/video/{video_id}/export_start")
async def video_export_start(
    video_id: str,
    ref_frame: int = Form(...),
    start_frame: int = Form(...),
    end_frame: int = Form(...),
    frame_step: int = Form(1),
    fps_out: float = Form(None),
    include_color: bool = Form(True),
    include_gray: bool = Form(True),
    colormap: str = Form("JET"),
    gain: float = Form(1.0),
    threshold: int = Form(DEFAULT_COVERAGE_THRESHOLD),
    noise_floor: int = Form(0),
    align: bool = Form(False),
    denoise: bool = Form(False),
    roi_x: float = Form(0.0),
    roi_y: float = Form(0.0),
    roi_w: float = Form(0.0),
    roi_h: float = Form(0.0),
    gas_type: str = Form("None"),
    flow_rate: str = Form(""),
    plasma_status: str = Form("OFF"),
    plasma_condition: str = Form(""),
    CamType: str = Form(""),
    Focus: str = Form(""),
    Iso: str = Form(""),
    Shutter: str = Form(""),
    Aperture: str = Form(""),
    NozDist: str = Form(""),
    Light: str = Form(""),
    Notes: str = Form(""),
):
    """Validates the request, starts a background render, and returns a job_id."""
    if not include_color and not include_gray:
        raise HTTPException(status_code=400, detail="Select at least one output: color or grayscale.")

    frame_step = max(1, frame_step)
    if end_frame < start_frame:
        raise HTTPException(status_code=400, detail="end_frame must be >= start_frame.")

    frame_indices = list(range(start_frame, end_frame + 1, frame_step))
    if not frame_indices:
        raise HTTPException(status_code=400, detail="No frames selected.")
    if len(frame_indices) > MAX_EXPORT_FRAMES:
        raise HTTPException(
            status_code=400,
            detail=f"{len(frame_indices)} frames selected, max is {MAX_EXPORT_FRAMES}. Increase Frame step.",
        )

    cap, path = _open_capture(video_id)
    src_fps = cap.get(cv2.CAP_PROP_FPS) or 10.0
    out_fps = fps_out if fps_out and fps_out > 0 else max(1.0, src_fps / frame_step)
    try:
        ref_arr = _read_frame(cap, ref_frame)
    finally:
        cap.release()
    ref_bytes = _encode_png_bytes(ref_arr)

    roi_norm = (roi_x, roi_y, roi_w, roi_h) if roi_w > 0 and roi_h > 0 else None

    job_id = uuid.uuid4().hex
    with EXPORT_JOBS_LOCK:
        EXPORT_JOBS[job_id] = {"progress": 0, "total": len(frame_indices), "done": False, "error": None}

    params = {
        "path": path, "ref_frame": ref_frame, "ref_bytes": ref_bytes, "frame_indices": frame_indices,
        "frame_step": frame_step, "out_fps": out_fps, "roi_norm": roi_norm,
        "include_color": include_color, "include_gray": include_gray,
        "colormap": colormap, "gain": gain, "threshold": threshold, "noise_floor": noise_floor,
        "align": align, "denoise": denoise,
        "gas_type": gas_type, "flow_rate": flow_rate, "plasma_status": plasma_status,
        "plasma_condition": plasma_condition, "CamType": CamType, "Focus": Focus, "Iso": Iso,
        "Shutter": Shutter, "Aperture": Aperture, "NozDist": NozDist, "Light": Light, "Notes": Notes,
    }
    threading.Thread(target=_run_export_job, args=(job_id, video_id, params), daemon=True).start()

    return {"job_id": job_id, "total": len(frame_indices)}


@app.get("/video/{video_id}/export_status/{job_id}")
async def video_export_status(video_id: str, job_id: str):
    """Reports render progress for a job."""
    job = EXPORT_JOBS.get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Unknown or expired job.")
    return {
        "progress": job["progress"], "total": job["total"],
        "done": job["done"], "error": job["error"], "ready": job["done"] and job.get("zip") is not None,
    }


@app.post("/video/{video_id}/export_cancel/{job_id}")
async def video_export_cancel(video_id: str, job_id: str):
    """Flags a running render job to stop and frees it."""
    job = EXPORT_JOBS.get(job_id)
    if job is None:
        return {"cancelled": True}
    job["cancelled"] = True
    with EXPORT_JOBS_LOCK:
        EXPORT_JOBS.pop(job_id, None)
    return {"cancelled": True}


@app.get("/video/{video_id}/export_download/{job_id}")
async def video_export_download(video_id: str, job_id: str):
    """Returns the finished ZIP and frees the job."""
    job = EXPORT_JOBS.get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Unknown or expired job.")
    if job["error"]:
        raise HTTPException(status_code=400, detail=job["error"])
    if not job["done"] or job.get("zip") is None:
        raise HTTPException(status_code=409, detail="Render not finished yet.")
    with EXPORT_JOBS_LOCK:
        EXPORT_JOBS.pop(job_id, None)
    return Response(
        content=job["zip"],
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{job["filename"]}"'},
    )


app.mount("/static", StaticFiles(directory="static"), name="static")
