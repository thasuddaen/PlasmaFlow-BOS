"""Video analysis and export endpoints."""

import os
import shutil
import threading
import uuid

import cv2
import numpy as np
from fastapi import APIRouter, File, Form, HTTPException, UploadFile
from fastapi.responses import Response

from app import config
from app.config import DEFAULT_COVERAGE_THRESHOLD, MAX_EXPORT_FRAMES, SUGGEST_SAMPLE_COUNT
from app.services.bos import _suggest_levels, compute_diff, run_bos
from app.services.export import EXPORT_JOBS, EXPORT_JOBS_LOCK, _run_export_job
from app.services.roi import _crop_diff
from app.services.video import _encode_png_bytes, _open_capture, _read_frame

router = APIRouter()


@router.post("/video/upload")
async def video_upload(video: UploadFile = File(...)):
    """Saves an uploaded video and returns its metadata."""
    video_id = uuid.uuid4().hex
    folder = os.path.join(config.VIDEOS_DIR, video_id)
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


@router.get("/video/{video_id}/frame/{index}")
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


@router.post("/video/{video_id}/analyze_frame")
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


@router.post("/video/{video_id}/suggest_params")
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


@router.post("/video/{video_id}/export_start")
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


@router.get("/video/{video_id}/export_status/{job_id}")
async def video_export_status(video_id: str, job_id: str):
    """Reports render progress for a job."""
    job = EXPORT_JOBS.get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Unknown or expired job.")
    return {
        "progress": job["progress"], "total": job["total"],
        "done": job["done"], "error": job["error"], "ready": job["done"] and job.get("zip") is not None,
    }


@router.post("/video/{video_id}/export_cancel/{job_id}")
async def video_export_cancel(video_id: str, job_id: str):
    """Flags a running render job to stop and frees it."""
    job = EXPORT_JOBS.get(job_id)
    if job is None:
        return {"cancelled": True}
    job["cancelled"] = True
    with EXPORT_JOBS_LOCK:
        EXPORT_JOBS.pop(job_id, None)
    return {"cancelled": True}


@router.get("/video/{video_id}/export_download/{job_id}")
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
