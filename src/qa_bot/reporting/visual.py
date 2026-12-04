"""Lightweight visual regression testing using Pillow image diffing."""

from __future__ import annotations

from pathlib import Path
from typing import Optional, Tuple

from PIL import Image, ImageChops
from pydantic import BaseModel


class VisualDiffResult(BaseModel):
    """Structured result of a pixel-level visual regression comparison."""

    baseline_path: str
    current_path: str
    diff_path: Optional[str] = None
    passed: bool
    diff_percentage: float
    threshold_percentage: float
    changed_pixels: int
    total_pixels: int
    baseline_size: Tuple[int, int]
    current_size: Tuple[int, int]
    size_mismatch: bool = False
    notes: str = ""


def save_baseline(screenshot_path: Path, baseline_path: Path) -> Path:
    """Validate a screenshot image and save it as a PNG baseline."""
    src = Path(screenshot_path)
    if not src.is_file():
        raise FileNotFoundError(f"Screenshot file not found: {src}")

    dst = Path(baseline_path)
    dst.parent.mkdir(parents=True, exist_ok=True)
    with Image.open(src) as img:
        img.convert("RGBA").save(dst, format="PNG")
    return dst


def compare_screenshots(
    baseline_path: Path,
    current_path: Path,
    diff_output_path: Optional[Path] = None,
    threshold_percentage: float = 1.0,
    pixel_tolerance: int = 10,
) -> VisualDiffResult:
    """Compare a current screenshot against a baseline image and optionally write a diff PNG.

    Note: Pixel diff measures visual appearance changes only and is distinct from
    functional test verification.
    """
    b_path = Path(baseline_path)
    c_path = Path(current_path)
    if not b_path.is_file():
        raise FileNotFoundError(f"Baseline image not found: {b_path}")
    if not c_path.is_file():
        raise FileNotFoundError(f"Current screenshot not found: {c_path}")

    with Image.open(b_path) as raw_b, Image.open(c_path) as raw_c:
        img_b = raw_b.convert("RGBA")
        img_c = raw_c.convert("RGBA")

    b_size = img_b.size
    c_size = img_c.size
    size_mismatch = b_size != c_size

    max_w = max(b_size[0], c_size[0])
    max_h = max(b_size[1], c_size[1])
    total_pixels = max_w * max_h

    if size_mismatch:
        canvas_b = Image.new("RGBA", (max_w, max_h), (0, 0, 0, 0))
        canvas_b.paste(img_b, (0, 0))
        canvas_c = Image.new("RGBA", (max_w, max_h), (0, 0, 0, 0))
        canvas_c.paste(img_c, (0, 0))
        img_b = canvas_b
        img_c = canvas_c

    diff_img = ImageChops.difference(img_b, img_c)
    gray = diff_img.convert("L")
    tol = max(0, min(255, int(pixel_tolerance)))
    mask = gray.point(lambda p: 255 if p > tol else 0)
    hist = mask.histogram()
    changed_pixels = int(hist[255]) if len(hist) > 255 else 0
    diff_percentage = round((changed_pixels / total_pixels) * 100.0, 4) if total_pixels > 0 else 0.0
    passed = (not size_mismatch) and (diff_percentage <= threshold_percentage)

    written_diff: Optional[str] = None
    if diff_output_path is not None:
        out = Path(diff_output_path)
        out.parent.mkdir(parents=True, exist_ok=True)
        dimmed = Image.blend(img_c, Image.new("RGBA", (max_w, max_h), (255, 255, 255, 255)), 0.45)
        highlight = Image.new("RGBA", (max_w, max_h), (220, 38, 38, 255))
        visual_diff = Image.composite(highlight, dimmed, mask)
        visual_diff.save(out, format="PNG")
        written_diff = str(out)

    notes_parts = []
    if size_mismatch:
        notes_parts.append(f"Viewport/image size mismatch: baseline {b_size} vs current {c_size}.")
    else:
        notes_parts.append(
            f"{changed_pixels}/{total_pixels} pixels changed ({diff_percentage:.4f}%, threshold {threshold_percentage:.4f}%)."
        )
    notes_parts.append("Visual pixel diff only; does not determine functional correctness.")

    return VisualDiffResult(
        baseline_path=str(b_path),
        current_path=str(c_path),
        diff_path=written_diff,
        passed=passed,
        diff_percentage=diff_percentage,
        threshold_percentage=threshold_percentage,
        changed_pixels=changed_pixels,
        total_pixels=total_pixels,
        baseline_size=b_size,
        current_size=c_size,
        size_mismatch=size_mismatch,
        notes=" ".join(notes_parts),
    )
