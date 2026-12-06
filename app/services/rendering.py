"""Image result rendering helpers."""

import cv2
import numpy as np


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
