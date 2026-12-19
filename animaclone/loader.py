"""Chargement des animations -> liste d'images QImage + délais.

Formats : GIF, APNG, WebP animé, image fixe, sprite sheet, vidéo (mp4, webm...).

Sprite sheets : on lit la grille dans le nom du fichier
    perso_8x4.png         -> 8 colonnes, 4 lignes (12 fps par défaut)
    perso_8x4_fps24.png   -> idem à 24 fps
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from pathlib import Path

from PIL import Image, ImageSequence
from PySide6.QtCore import Qt
from PySide6.QtGui import QImage

SPRITE_RE = re.compile(r"_(\d+)x(\d+)(?:_fps(\d+))?$", re.IGNORECASE)
VIDEO_EXT = {".mp4", ".webm", ".mov", ".mkv", ".avi", ".m4v"}
IMAGE_EXT = {".gif", ".png", ".apng", ".webp", ".jpg", ".jpeg", ".bmp"}
SUPPORTED_EXT = VIDEO_EXT | IMAGE_EXT

# Mémoire maximale pour les images d'une animation (en octets, ARGB32).
MEMORY_BUDGET = 300 * 1024 * 1024
MAX_VIDEO_FRAMES = 900


@dataclass
class Clip:
    frames: list[QImage]
    delays: list[int]  # millisecondes

    @property
    def width(self) -> int:
        return self.frames[0].width()

    @property
    def height(self) -> int:
        return self.frames[0].height()


def scaled_frames(frames: list[QImage], scale: float, flip: bool) -> list[QImage]:
    """Images à la taille voulue (et en miroir si demandé). Utilisable depuis un thread."""
    out: list[QImage] = []
    for img in frames:
        if abs(scale - 1.0) > 1e-3:
            img = img.scaled(
                max(1, round(img.width() * scale)),
                max(1, round(img.height() * scale)),
                Qt.AspectRatioMode.IgnoreAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
        if flip:
            img = img.mirrored(True, False)
        out.append(img)
    return out


@dataclass
class Preview:
    frames: list[QImage]
    delays: list[int]
    size: tuple[int, int]  # taille d'origine de l'animation


def load_preview(path: str | Path, max_side: int = 256, max_ms: int = 3000,
                 max_frames: int = 90, first_only: bool = False) -> Preview:
    """Début d'une animation (3 s par défaut) en petit : pour la galerie. Utilisable depuis un thread."""
    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(str(p))

    def shrink(pil: Image.Image) -> QImage:
        pil = pil.convert("RGBA")
        pil.thumbnail((max_side, max_side), Image.Resampling.BILINEAR)
        return _to_qimage(pil)

    frames: list[QImage] = []
    delays: list[int] = []
    total = 0
    if p.suffix.lower() in VIDEO_EXT:
        try:
            import imageio.v2 as imageio
        except ImportError as e:
            raise RuntimeError("imageio manquant") from e
        reader = imageio.get_reader(str(p))
        try:
            fps = float(reader.get_meta_data().get("fps") or 24)
            delay = max(20, int(1000 / fps))
            size = (0, 0)
            for arr in reader:
                if not size[0]:
                    size = (arr.shape[1], arr.shape[0])
                frames.append(shrink(Image.fromarray(arr[..., :3])))
                delays.append(delay)
                total += delay
                if first_only or total >= max_ms or len(frames) >= max_frames:
                    break
        finally:
            reader.close()
    else:
        with Image.open(p) as im:
            size = im.size
            m = SPRITE_RE.search(p.stem)
            if m and getattr(im, "n_frames", 1) == 1 and int(m.group(1)) * int(m.group(2)) > 1:
                cols, rows = int(m.group(1)), int(m.group(2))
                size = (im.width // cols, im.height // rows)
                clip = _load_sprite_sheet(im, cols, rows, int(m.group(3) or 12))
                for img, d in zip(clip.frames, clip.delays):
                    frames.append(img.scaled(max_side, max_side, Qt.AspectRatioMode.KeepAspectRatio,
                                             Qt.TransformationMode.SmoothTransformation)
                                  if max(img.width(), img.height()) > max_side else img)
                    delays.append(d)
                    total += d
                    if first_only or total >= max_ms or len(frames) >= max_frames:
                        break
            else:
                for fr in ImageSequence.Iterator(im):
                    frames.append(shrink(fr))
                    d = _clean_delay(fr.info.get("duration", im.info.get("duration")))
                    delays.append(d)
                    total += d
                    if first_only or total >= max_ms or len(frames) >= max_frames:
                        break
    if not frames:
        raise ValueError("Aucune image lisible")
    return Preview(frames, delays, size)


def _to_qimage(im: Image.Image) -> QImage:
    im = im.convert("RGBA")
    w, h = im.size
    data = im.tobytes("raw", "RGBA")
    qimg = QImage(data, w, h, w * 4, QImage.Format.Format_RGBA8888).copy()
    return qimg.convertToFormat(QImage.Format.Format_ARGB32_Premultiplied)


def _fit_budget(n_frames: int, w: int, h: int) -> float:
    """Facteur de réduction (<= 1) pour rester sous le budget mémoire."""
    total = n_frames * w * h * 4
    if total <= MEMORY_BUDGET:
        return 1.0
    return math.sqrt(MEMORY_BUDGET / total)


def _clean_delay(ms: int | float | None) -> int:
    ms = int(ms or 0)
    if ms <= 10:      # comportement des navigateurs : 0-10 ms -> 100 ms
        return 100
    return max(ms, 20)


def _load_sprite_sheet(im: Image.Image, cols: int, rows: int, fps: int) -> Clip:
    im = im.convert("RGBA")
    fw, fh = im.width // cols, im.height // rows
    n = cols * rows
    k = _fit_budget(n, fw, fh)
    frames: list[QImage] = []
    for r in range(rows):
        for c in range(cols):
            tile = im.crop((c * fw, r * fh, (c + 1) * fw, (r + 1) * fh))
            if k < 1:
                tile = tile.resize((max(1, int(fw * k)), max(1, int(fh * k))), Image.LANCZOS)
            frames.append(_to_qimage(tile))
    return Clip(frames, [max(20, int(1000 / max(1, fps)))] * n)


def _load_pil(path: Path) -> Clip:
    with Image.open(path) as im:
        m = SPRITE_RE.search(path.stem)
        n = getattr(im, "n_frames", 1)
        if m and n == 1:
            cols, rows = int(m.group(1)), int(m.group(2))
            fps = int(m.group(3) or 12)
            if cols * rows > 1:
                return _load_sprite_sheet(im, cols, rows, fps)
        k = _fit_budget(n, *im.size)
        frames, delays = [], []
        for fr in ImageSequence.Iterator(im):
            pil = fr.convert("RGBA")
            if k < 1:
                pil = pil.resize((max(1, int(pil.width * k)), max(1, int(pil.height * k))), Image.LANCZOS)
            frames.append(_to_qimage(pil))
            delays.append(_clean_delay(fr.info.get("duration", im.info.get("duration"))))
    if not frames:
        raise ValueError("Aucune image lisible")
    return Clip(frames, delays)


def _parse_color(s: str) -> tuple[int, int, int]:
    s = s.lstrip("#")
    return int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16)


def _load_video(path: Path, key_color: str) -> Clip:
    try:
        import imageio.v2 as imageio
        import numpy as np
    except ImportError as e:  # pragma: no cover
        raise RuntimeError("Pour les vidéos : pip install imageio imageio-ffmpeg numpy") from e

    reader = imageio.get_reader(str(path))
    meta = reader.get_meta_data()
    fps = float(meta.get("fps") or 24)
    delay = max(20, int(1000 / fps))
    src_w, src_h = meta.get("size", (0, 0))
    nframes = meta.get("nframes")
    if not isinstance(nframes, (int, float)) or not math.isfinite(nframes) or nframes <= 0:
        nframes = float(meta.get("duration") or 0) * fps or MAX_VIDEO_FRAMES
    est = min(int(nframes), MAX_VIDEO_FRAMES)
    k = _fit_budget(est, src_w or 640, src_h or 360)
    key = _parse_color(key_color) if key_color else None

    frames: list[QImage] = []
    for i, arr in enumerate(reader):
        if i >= MAX_VIDEO_FRAMES:
            break
        rgb = arr[..., :3]
        if key:
            diff = np.abs(rgb.astype(np.int16) - np.array(key, dtype=np.int16)).sum(axis=2)
            # < 60 : transparent ; 60..140 : dégradé (adoucit les bords)
            alpha = np.clip((diff - 60) * 255 // 80, 0, 255).astype(np.uint8)
        else:
            alpha = np.full(rgb.shape[:2], 255, dtype=np.uint8)
        pil = Image.fromarray(np.dstack([rgb, alpha]), "RGBA")
        if k < 1:
            pil = pil.resize((max(1, int(pil.width * k)), max(1, int(pil.height * k))), Image.LANCZOS)
        frames.append(_to_qimage(pil))
    reader.close()
    if not frames:
        raise ValueError("Vidéo vide")
    return Clip(frames, [delay] * len(frames))


def load_clip(path: str | Path, key_color: str = "") -> Clip:
    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(str(p))
    ext = p.suffix.lower()
    if ext in VIDEO_EXT:
        return _load_video(p, key_color)
    if ext in IMAGE_EXT:
        return _load_pil(p)
    raise ValueError(f"Format non pris en charge : {ext}")
