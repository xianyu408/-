from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from PIL import Image, ImageChops, ImageStat

from .window_capture import capture_window


@dataclass(frozen=True)
class WindowSnapshot:
    hwnd: int
    path: Path
    signature: str
    changed_score: float = 0.0


def capture_snapshot(hwnd: int, output_path: Path) -> WindowSnapshot:
    capture_window(hwnd, output_path)
    image = Image.open(output_path).convert("RGB")
    signature = image_signature(image)
    return WindowSnapshot(hwnd=hwnd, path=output_path, signature=signature)


def crop_message_area(image: Image.Image) -> Image.Image:
    width, height = image.size
    # Ignore title bar, right-side shadow, and input box. Keep the chat history.
    return image.crop((0, int(height * 0.11), int(width * 0.98), int(height * 0.86)))


def image_signature(image: Image.Image) -> str:
    cropped = crop_message_area(image).resize((64, 64)).convert("L")
    return cropped.tobytes().hex()


def changed_score(before: Path, after: Path) -> float:
    a = crop_message_area(Image.open(before).convert("RGB")).convert("L")
    b = crop_message_area(Image.open(after).convert("RGB")).convert("L")
    if a.size != b.size:
        b = b.resize(a.size)
    diff = ImageChops.difference(a, b)
    stat = ImageStat.Stat(diff)
    return float(stat.mean[0])


def bottom_region_score(before: Path, after: Path) -> float:
    a = crop_message_area(Image.open(before).convert("RGB")).convert("L")
    b = crop_message_area(Image.open(after).convert("RGB")).convert("L")
    width, height = a.size
    a = a.crop((0, int(height * 0.55), width, height))
    b = b.crop((0, int(height * 0.55), width, height))
    diff = ImageChops.difference(a, b)
    return float(ImageStat.Stat(diff).mean[0])


def try_ocr(image_path: Path) -> list[str]:
    """Best-effort OCR hook.

    Returns an empty list when OCR dependencies are not installed. The project
    can still detect that a window changed and send a diagnostic Hook reply.
    """
    try:
        from rapidocr_onnxruntime import RapidOCR  # type: ignore
    except Exception:
        return []
    engine = RapidOCR()
    result, _ = engine(str(image_path))
    if not result:
        return []
    return [str(item[1]).strip() for item in result if len(item) > 1 and str(item[1]).strip()]
