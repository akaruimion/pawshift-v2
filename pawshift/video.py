"""Bounded bursts of ordered frames with explicit gaps between bursts."""

from dataclasses import dataclass
import math
from pathlib import Path

import cv2
import numpy as np

INFERENCE_SIZE = (576, 360)


@dataclass
class Window:
    timestamps: list[float]
    image: bytes | None
    missing_frames: int = 0


def contact_sheet(frames):
    width, height = 432, 270
    sheet = np.full((height * 2, width * 2, 3), 22, dtype=np.uint8)
    for index, (frame, seconds) in enumerate(frames):
        y, x = (index // 2) * height, (index % 2) * width
        old_height, old_width = frame.shape[:2]
        scale = min((width - 8) / old_width, (height - 32) / old_height)
        display_width = max(1, round(old_width * scale))
        display_height = max(1, round(old_height * scale))
        display = cv2.resize(frame, (display_width, display_height), interpolation=cv2.INTER_AREA)
        left = x + (width - display_width) // 2
        sheet[y + 26:y + 26 + display_height, left:left + display_width] = display
        cv2.putText(sheet, f"Frame {index + 1} | {seconds:.2f}s", (x + 9, y + 18),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.56, (240, 240, 240), 1, cv2.LINE_AA)
    # Keep the four views and their order while reducing the model's image token count.
    compact = cv2.resize(sheet, INFERENCE_SIZE, interpolation=cv2.INTER_AREA)
    ok, encoded = cv2.imencode(".jpg", compact, [cv2.IMWRITE_JPEG_QUALITY, 88])
    if not ok:
        raise ValueError("Unable to encode sampled frames.")
    return encoded.tobytes()


def sample(path: Path):
    if not path.is_file():
        raise ValueError("Select an existing video file.")
    capture = cv2.VideoCapture(str(path))
    try:
        if not capture.isOpened():
            raise ValueError("OpenCV could not open this file as a video.")
        fps = capture.get(cv2.CAP_PROP_FPS)
        frame_count = capture.get(cv2.CAP_PROP_FRAME_COUNT)
        if not math.isfinite(fps) or fps <= 0 or not math.isfinite(frame_count) or frame_count < 1:
            raise ValueError("Video lacks usable frame rate or length metadata.")
        frame_count = int(frame_count)
        duration = frame_count / fps
        count = min(8, frame_count, max(1, math.ceil(duration / 8)))
        if duration <= 30:
            count = min(2, count)
        windows = []
        last_second = (frame_count - 1) / fps
        for index in range(count):
            first = last_second * index / count
            last = last_second * (index + 1) / count
            span = min(2.1, last - first)
            start = (first + last - span) / 2
            targets = sorted({round((start + span * step / 3) * fps) for step in range(4)})
            frames = []
            for target in targets:
                if not capture.set(cv2.CAP_PROP_POS_FRAMES, target):
                    continue
                ok, frame = capture.read()
                if ok:
                    frames.append((frame, round(target / fps, 4)))
            windows.append(Window([seconds for _, seconds in frames],
                                  contact_sheet(frames) if frames else None,
                                  len(targets) - len(frames)))
        if not any(window.image for window in windows):
            raise ValueError("No video frames could be decoded.")
        return {"duration_seconds": round(duration, 4), "fps": fps, "frame_count": frame_count,
                "contact_sheet_pixels": list(INFERENCE_SIZE)}, windows
    finally:
        capture.release()
