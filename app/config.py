"""Shared defaults, limits and local storage paths."""

import cv2

COLORMAPS = {
    "JET": cv2.COLORMAP_JET,
    "TURBO": cv2.COLORMAP_TURBO,
    "VIRIDIS": cv2.COLORMAP_VIRIDIS,
}

DEFAULT_COVERAGE_THRESHOLD = 1

MEDIAN_KSIZE = 5

SUGGEST_SAMPLE_COUNT = 4

DISPLAY_FULL_SCALE = 64

RAW_DISPLAY_MAX_W = 2000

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

VIDEOS_DIR = "videos"

VIDEO_RUNS_FILE = "video_runs.csv"

VIDEO_RUNS_HEADER = [
    "run_id", "datetime", "video_filename", "ref_frame", "start_frame", "end_frame",
    "frame_step", "fps_out", "frames_exported", "colormap", "gain", "noise_floor",
    "threshold", "align", "denoise", "peak_max", "mean_avg", "coverage_avg",
    "gas_type", "flow_rate", "plasma_status", "plasma_condition", "cam_type", "focus",
    "iso", "shutter", "aperture", "nozzle_dist", "lighting", "notes",
]

MAX_EXPORT_FRAMES = 400

CORNER_FRACTION = 0.15  # corner patch size for alignment
