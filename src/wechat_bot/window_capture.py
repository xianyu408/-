from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageGrab, ImageStat


def capture_window(hwnd: int, output_path: Path) -> Path:
    """Capture a window by HWND using PrintWindow.

    This captures the target window instead of the visible screen region, so it
    is less affected by other windows covering it.
    """
    import win32con
    import win32gui
    import win32ui
    import ctypes

    left, top, right, bottom = win32gui.GetWindowRect(hwnd)
    width = right - left
    height = bottom - top
    if width <= 0 or height <= 0:
        raise RuntimeError(f"Invalid window rect for hwnd={hwnd}: {(left, top, right, bottom)}")

    hwnd_dc = win32gui.GetWindowDC(hwnd)
    mfc_dc = win32ui.CreateDCFromHandle(hwnd_dc)
    save_dc = mfc_dc.CreateCompatibleDC()
    bitmap = win32ui.CreateBitmap()
    bitmap.CreateCompatibleBitmap(mfc_dc, width, height)
    save_dc.SelectObject(bitmap)
    try:
        result = ctypes.windll.user32.PrintWindow(hwnd, save_dc.GetSafeHdc(), 3)
        if result != 1:
            result = ctypes.windll.user32.PrintWindow(hwnd, save_dc.GetSafeHdc(), 0)
        bmpinfo = bitmap.GetInfo()
        bmpstr = bitmap.GetBitmapBits(True)
        image = Image.frombuffer(
            "RGB",
            (bmpinfo["bmWidth"], bmpinfo["bmHeight"]),
            bmpstr,
            "raw",
            "BGRX",
            0,
            1,
        )
        if _is_nearly_black(image):
            image = _capture_visible_region(hwnd)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        image.save(output_path)
        return output_path
    finally:
        win32gui.DeleteObject(bitmap.GetHandle())
        save_dc.DeleteDC()
        mfc_dc.DeleteDC()
        win32gui.ReleaseDC(hwnd, hwnd_dc)


def _capture_visible_region(hwnd: int) -> Image.Image:
    import time
    import win32gui

    win32gui.ShowWindow(hwnd, 5)
    win32gui.SetForegroundWindow(hwnd)
    time.sleep(0.2)
    left, top, right, bottom = win32gui.GetWindowRect(hwnd)
    return ImageGrab.grab((left, top, right, bottom))


def _is_nearly_black(image: Image.Image) -> bool:
    stat = ImageStat.Stat(image.convert("L"))
    return stat.mean[0] < 3 and stat.extrema[0][1] < 20
