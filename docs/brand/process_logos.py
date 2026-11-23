#!/usr/bin/env python3
"""Process the user's ShortSage logos (supplied 2026-11-22):
1. Remove the Gemini sparkle (the small ✦ in the bottom-right corner).
2. Upscale the smallest one (mainlogo 1254px -> 2x, Lanczos + sharpen).
3. Remove the black background with the app's OWN auto-transparent
   system (backend/app/watermark.py make_transparent) — the same
   converter the render pipeline now uses for watermark logos.
4. Write the app files (favicon/logo/icon/OG + watermark logo) and
   keep full-size transparent copies in docs/brand/.

Outputs are verified by png_has_alpha() + composites on white/black.
Run: .venv/bin/python docs/brand/process_logos.py
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "backend"))
from app.watermark import make_transparent, png_has_alpha  # noqa: E402

from PIL import Image, ImageFilter  # noqa: E402

SRC = os.path.expanduser("~/workspace/user/media_library/image")
BRAND = os.path.expanduser("~/workspace/shortwave/docs/brand")
PUBLIC = os.path.expanduser("~/workspace/shortwave/frontend/public")
APP_ICON = os.path.expanduser("~/workspace/shortwave/frontend/src/app/icon.png")
WM_DIR = os.path.expanduser("~/workspace/shortwave/backend/data/watermark")

os.makedirs(BRAND, exist_ok=True)
os.makedirs(WM_DIR, exist_ok=True)


def remove_sparkle(img: Image.Image, name: str) -> Image.Image:
    """Paint out the Gemini ✦ in the bottom-right corner.

    The sparkle is a small bright mark on plain black, far from the
    logo itself. Find bright pixels in the corner box and paint them
    (plus a small margin) with the box's median background colour.
    """
    import numpy as np
    img = img.convert("RGB")
    w, h = img.size
    arr = np.asarray(img).astype(np.int32)
    lum = arr[:, :, 0] * 0.299 + arr[:, :, 1] * 0.587 + arr[:, :, 2] * 0.114
    for frac in (0.88, 0.93, 0.96):
        x0, y0 = int(w * frac), int(h * frac)
        box = lum[y0:, x0:]
        bright = box > 70
        if not bright.any():
            print(f"  {name}: no sparkle found in corner box ({frac})")
            return img
        ys, xs = np.where(bright)
        # If bright pixels touch the box's left/top edge, the logo
        # itself reaches this box — try a tighter corner.
        if xs.min() <= 2 or ys.min() <= 2:
            continue
        bg = np.median(arr[y0:, x0:][~bright])
        r = 8
        y_lo, y_hi = max(0, y0 + ys.min() - r), min(h, y0 + ys.max() + r + 1)
        x_lo, x_hi = max(0, x0 + xs.min() - r), min(w, x0 + xs.max() + r + 1)
        arr[y_lo:y_hi, x_lo:x_hi] = int(bg)
        print(f"  {name}: sparkle removed ({xs.max()-xs.min()+1}x{ys.max()-ys.min()+1}px at corner, box {frac})")
        return Image.fromarray(arr.astype("uint8"), mode="RGB")
    print(f"  {name}: WARNING — bright pixels reach the corner box edge, sparkle NOT removed")
    return img


def transparent_bytes(img: Image.Image, tmp_name: str) -> bytes:
    tmp = os.path.join(BRAND, tmp_name)
    img.save(tmp)
    try:
        return make_transparent(tmp)
    finally:
        os.unlink(tmp)


def save_png(data: bytes, path: str, label: str):
    with open(path, "wb") as f:
        f.write(data)
    ok = png_has_alpha(data)
    print(f"  {label}: {path} ({len(data)//1024} KB, real alpha: {ok})")
    assert ok, f"{label} has no real transparency!"


def composite_preview(png_path: str, out_path: str):
    """White + black background check, side by side."""
    im = Image.open(png_path).convert("RGBA")
    im.thumbnail((600, 600))
    w, h = im.size
    canvas = Image.new("RGB", (w * 2 + 30, h + 20), (128, 128, 128))
    white = Image.new("RGBA", (w, h), (255, 255, 255, 255))
    black = Image.new("RGBA", (w, h), (0, 0, 0, 255))
    canvas.paste(Image.alpha_composite(white, im).convert("RGB"), (10, 10))
    canvas.paste(Image.alpha_composite(black, im).convert("RGB"), (w + 20, 10))
    canvas.save(out_path)
    print(f"  preview: {out_path}")


def main():
    # --- 1. Mark only (favicon.jpg, 2048) -> logo/favicon/icon. ---
    print("== mark (favicon.jpg) ==")
    mark = remove_sparkle(Image.open(os.path.join(SRC, "favicon.jpg")), "favicon.jpg")
    mark_t = transparent_bytes(mark, "_tmp_mark.png")
    save_png(mark_t, os.path.join(BRAND, "shortsage-mark-transparent.png"), "brand mark 2048")
    im512 = Image.open(os.path.join(BRAND, "shortsage-mark-transparent.png")).resize((512, 512), Image.LANCZOS)
    im512.save(os.path.join(PUBLIC, "logo.png"))
    im512.save(os.path.join(PUBLIC, "favicon.png"))
    im512.save(os.path.join(PUBLIC, "icon.png"))
    im512.save(APP_ICON)
    print("  app: public/logo.png, public/favicon.png, public/icon.png, src/app/icon.png (512, transparent)")
    im512.save(os.path.join(BRAND, "shortsage-mark-512.png"))
    # favicon.ico with 16/32/48.
    ico = Image.open(os.path.join(BRAND, "shortsage-mark-transparent.png"))
    ico.save(os.path.join(PUBLIC, "favicon.ico"), format="ICO", sizes=[(16, 16), (32, 32), (48, 48)])
    print("  app: public/favicon.ico (16/32/48, transparent)")
    composite_preview(os.path.join(BRAND, "shortsage-mark-transparent.png"),
                      os.path.join(BRAND, "preview-mark.png"))

    # --- 2. Lockup (mainlogo.png, 1254) -> upscale 2x -> transparent. ---
    print("== lockup (mainlogo.png) ==")
    lock = Image.open(os.path.join(SRC, "mainlogo.png"))
    lock = lock.resize((lock.width * 2, lock.height * 2), Image.LANCZOS)
    lock = lock.filter(ImageFilter.UnsharpMask(radius=2, percent=60, threshold=3))
    print(f"  upscaled 1254 -> {lock.width}x{lock.height} (Lanczos + sharpen)")
    lock = remove_sparkle(lock, "mainlogo.png")
    lock_t = transparent_bytes(lock, "_tmp_lock.png")
    save_png(lock_t, os.path.join(BRAND, "shortsage-lockup-transparent.png"), "brand lockup 2508")
    composite_preview(os.path.join(BRAND, "shortsage-lockup-transparent.png"),
                      os.path.join(BRAND, "preview-lockup.png"))

    # --- 3. Wide lockup (Logowithname.jpg, 2752x1536) -> transparent + OG. ---
    print("== wide lockup (Logowithname.jpg) ==")
    wide = remove_sparkle(Image.open(os.path.join(SRC, "Logowithname.jpg")), "Logowithname.jpg")
    wide_t = transparent_bytes(wide, "_tmp_wide.png")
    save_png(wide_t, os.path.join(BRAND, "shortsage-lockup-wide-transparent.png"), "brand wide lockup")
    composite_preview(os.path.join(BRAND, "shortsage-lockup-wide-transparent.png"),
                      os.path.join(BRAND, "preview-wide.png"))
    # OG card: keep the black background (the white "Short" text needs
    # it), sparkle removed, 1200x630.
    og = wide.resize((1200, 670), Image.LANCZOS)
    og = og.crop((0, 20, 1200, 650))
    og.save(os.path.join(PUBLIC, "og.png"))
    og.save(os.path.join(BRAND, "shortsage-og.png"))
    print(f"  app: public/og.png (1200x630, black background kept for the white text)")

    # --- 4. White watermark mark (watermarkicon.png, 2048) -> transparent. ---
    print("== watermark mark (watermarkicon.png) ==")
    wm = remove_sparkle(Image.open(os.path.join(SRC, "watermarkicon.png")), "watermarkicon.png")
    wm_t = transparent_bytes(wm, "_tmp_wm.png")
    save_png(wm_t, os.path.join(BRAND, "shortsage-mark-white-transparent.png"), "brand white mark 2048")
    save_png(wm_t, os.path.join(WM_DIR, "logo.png"), "watermark default logo")
    composite_preview(os.path.join(BRAND, "shortsage-mark-white-transparent.png"),
                      os.path.join(BRAND, "preview-watermark.png"))

    print("\nDone. Check the preview-*.png files in docs/brand/ (white | black).")


if __name__ == "__main__":
    main()
