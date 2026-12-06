"""Background video export and shared job state."""

import base64
import csv
import io
import os
import threading
import zipfile
from datetime import datetime

import cv2
import numpy as np

from app import config
from app.config import VIDEO_RUNS_HEADER
from app.services.bos import run_bos
from app.services.video import _encode_png_bytes
from app.storage.csv_logger import _append_csv

EXPORT_JOBS = {}
EXPORT_JOBS_LOCK = threading.Lock()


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
    color_path = os.path.join(config.VIDEOS_DIR, video_id, f"export_color_{job_id}.mp4")
    gray_path = os.path.join(config.VIDEOS_DIR, video_id, f"export_gray_{job_id}.mp4")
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
    _append_csv(config.VIDEO_RUNS_FILE, VIDEO_RUNS_HEADER, [[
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
