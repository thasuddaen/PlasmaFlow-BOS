"""Still-image analysis endpoints."""

import base64
import json
from datetime import datetime

import cv2
import numpy as np
from fastapi import APIRouter, File, Form, HTTPException, UploadFile

from app import config
from app.config import DEFAULT_COVERAGE_THRESHOLD, MEDIAN_KSIZE, ROI_REGIONS_HEADER, RUNS_HEADER
from app.services.bos import _suggest_levels, compute_diff, run_bos
from app.services.roi import _crop_diff, analyze_roi_list
from app.storage.csv_logger import _append_csv

router = APIRouter()


@router.post("/analyze")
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

    _append_csv(config.RUNS_FILE, RUNS_HEADER, [[
        run_id, timestamp, gas_type, flow_rate, plasma_status, plasma_condition,
        is_control, CamType, Iso, Shutter, Aperture, NozDist,
        Light, Notes, reference.filename, test.filename, colormap, gain, noise_floor,
        threshold, "ON" if align else "OFF",
        result["stats"]["peak"], result["stats"]["mean"], result["stats"]["coverage"],
        "ON" if denoise else "OFF",
    ]])

    if roi_result:
        _append_csv(config.ROI_REGIONS_FILE, ROI_REGIONS_HEADER, [
            [run_id, r["name"], r["role"], r["mean"], r["peak"], r["std"], r["coverage"],
             "" if r["snr_mean"] is None else r["snr_mean"],
             "" if r["snr_std"] is None else r["snr_std"]]
            for r in roi_result["rois"]
        ])

    result["run_id"] = run_id
    result["datetime"] = timestamp
    result["rois"] = roi_result
    return result


@router.post("/suggest_params")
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


@router.post("/analyze_rois")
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


@router.post("/diff_preview")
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
