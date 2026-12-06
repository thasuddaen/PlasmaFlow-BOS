"""Video storage lookup, frame extraction and PNG encoding."""

import os

import cv2
import numpy as np
from fastapi import HTTPException

from app import config


def _video_path(video_id: str) -> str:
    """Resolves a video_id to its file path."""
    folder = os.path.join(config.VIDEOS_DIR, video_id)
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
