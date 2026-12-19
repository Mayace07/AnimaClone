"""Fenêtre transparente sans bordure qui joue une animation sur le bureau.

Économie de ressources :
- images pré-décodées et pré-redimensionnées (aucun calcul pendant la lecture) ;
- un seul QTimer « coarse » par animation, réglé sur le délai de l'image suivante ;
- aucun timer actif en pause, masquée, ou pour une image fixe ;
- l'opacité est gérée par l'OS (setWindowOpacity), pas par le rendu.
"""

from __future__ import annotations

from pathlib import Path
from typing import Callable

import numpy as np
from PySide6.QtCore import QPoint, QRect, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QCursor, QGuiApplication, QImage, QPainter, QPen
from PySide6.QtWidgets import QWidget

from . import winutils
from .audio import HAVE_AUDIO, AudioPlayer
from .config import AnimConfig
from .loader import Clip, scaled_frames

SNAP_PX = 28          # distance (en pixels) à partir de laquelle l'animation se colle au bord
ALPHA_MIN = 12        # alpha à partir duquel un pixel compte comme « visible »
BBOX_SAMPLES = 40     # nombre d'images analysées pour trouver la zone visible


def content_bbox(clip: Clip) -> tuple[int, int, int, int]:
    """Rectangle (x0, y0, x1, y1) englobant les pixels visibles, toutes images confondues."""
    w, h = clip.width, clip.height
    n = len(clip.frames)
    step = max(1, n // BBOX_SAMPLES)
    cols = np.zeros(w, dtype=bool)
    rows = np.zeros(h, dtype=bool)
    for img in clip.frames[::step]:
        a = np.frombuffer(img.constBits(), np.uint8).reshape(img.height(), img.bytesPerLine() // 4, 4)
        vis = a[:, :w, 3] > ALPHA_MIN
        cols |= vis.any(axis=0)
        rows |= vis.any(axis=1)
    if not cols.any():
        return 0, 0, w, h
    xs, ys = np.flatnonzero(cols), np.flatnonzero(rows)
    return int(xs[0]), int(ys[0]), int(xs[-1]) + 1, int(ys[-1]) + 1


class Overlay(QWidget):
    changed = Signal()  # position / taille modifiées à la souris
    pressed = Signal()  # clic gauche sur l'animation en mode placement (le panneau la sélectionne)
    scale_live = Signal()  # la molette vient de changer la taille (le panneau suit en direct)

    def __init__(
        self,
        cfg: AnimConfig,
        clip: Clip,
        snap_enabled: Callable[[], bool] = lambda: False,
        audio_src: tuple[Path, str] | None = None,
        sound_on: Callable[[], bool] = lambda: False,
        volume: Callable[[], float] = lambda: 0.5,
        frames: list[QImage] | None = None,                  # images déjà redimensionnées (préparées hors interface)
        bbox: tuple[int, int, int, int] | None = None,       # zone visible déjà calculée
    ):
        super().__init__(None)
        self.cfg = cfg
        self.clip = clip
        self._snap_enabled = snap_enabled
        self._audio_src = audio_src
        self._sound_on = sound_on
        self._volume = volume
        self._audio: AudioPlayer | None = None
        self._closing = False
        self._bbox = bbox or content_bbox(clip)
        self._content = QRect()
        self._frames: list[QImage] = []
        self._idx = 0
        self._edit = False
        self._selected = False
        self._paused = False
        self._flags_key: tuple | None = None
        self._drag_off: QPoint | None = None

        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground)

        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setTimerType(Qt.TimerType.CoarseTimer)
        self._timer.timeout.connect(self._advance)

        self._hide_timer = QTimer(self)
        self._hide_timer.setInterval(80)
        self._hide_timer.timeout.connect(self._check_hover)

        # La molette peut tourner vite : on ne recalcule les images qu'une fois qu'elle s'arrête.
        self._wheel_timer = QTimer(self)
        self._wheel_timer.setSingleShot(True)
        self._wheel_timer.setInterval(90)
        self._wheel_timer.timeout.connect(self._apply_wheel)

        self.rebuild(frames)

    # ------------------------------------------------------------------ rendu
    def rebuild(self, prebuilt: list[QImage] | None = None) -> None:
        """Recalcule les images (taille, miroir) et applique les options."""
        s = max(0.05, self.cfg.scale)
        out = prebuilt if prebuilt is not None else scaled_frames(self.clip.frames, s, self.cfg.flip)
        self._frames = out
        self._idx %= len(out)
        self.resize(out[0].size())
        self._update_content_rect(s)
        self.move(self.cfg.x, self.cfg.y)
        self.setWindowOpacity(self.cfg.opacity)
        self._apply_flags()
        self.sync_audio()
        self._reschedule()
        self.update()

    def _update_content_rect(self, s: float) -> None:
        """Zone visible (sans les marges transparentes) en coordonnées de la fenêtre."""
        x0, y0, x1, y1 = self._bbox
        if self.cfg.flip:
            x0, x1 = self.clip.width - x1, self.clip.width - x0
        w, h = self.width(), self.height()
        left, top = round(x0 * s), round(y0 * s)
        right, bottom = min(w, round(x1 * s)), min(h, round(y1 * s))
        self._content = QRect(left, top, max(1, right - left), max(1, bottom - top))

    def _apply_flags(self) -> None:
        # setWindowFlags recrée la fenêtre (clignotement) : on ne le fait que si nécessaire.
        through = self.cfg.click_through and not self._edit
        key = (through, self.cfg.on_top)
        if key != self._flags_key:
            self._flags_key = key
            flags = Qt.WindowType.FramelessWindowHint | Qt.WindowType.Tool | Qt.WindowType.NoDropShadowWindowHint
            if self.cfg.on_top:
                flags |= Qt.WindowType.WindowStaysOnTopHint
            if through:
                flags |= Qt.WindowType.WindowTransparentForInput
            self.setWindowFlags(flags)
            self.show()  # une Overlay n'existe que si son animation est activée
        self.setCursor(Qt.CursorShape.SizeAllCursor if self._edit else Qt.CursorShape.ArrowCursor)
        hover = self.cfg.intelli_hide and not self._edit
        if hover and not self._hide_timer.isActive():
            self._hide_timer.start()
        elif not hover:
            self._hide_timer.stop()

    def paintEvent(self, _ev) -> None:
        p = QPainter(self)
        p.setCompositionMode(QPainter.CompositionMode.CompositionMode_Source)
        p.drawImage(0, 0, self._frames[self._idx])
        if self._edit:
            p.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)
            if self._selected:  # l'animation choisie dans le panneau : cadre plein, plus visible
                pen = QPen(QColor(255, 170, 0, 240), 3, Qt.PenStyle.SolidLine)
            else:
                pen = QPen(QColor(0, 170, 255, 230), 2, Qt.PenStyle.DashLine)
            p.setPen(pen)
            p.drawRect(QRect(1, 1, self.width() - 2, self.height() - 2))
        p.end()

    # ------------------------------------------------------------- animation
    def _delay(self) -> int:
        d = self.clip.delays[self._idx % len(self.clip.delays)]
        if self.cfg.fps_cap > 0:
            d = max(d, int(1000 / self.cfg.fps_cap))
        return d

    def _reschedule(self) -> None:
        self._timer.stop()
        if len(self._frames) > 1 and not self._paused and self.isVisible():
            self._timer.start(self._delay())

    def _advance(self) -> None:
        # Avec un plafond de fps, on saute des images pour garder la bonne vitesse.
        step = 1
        if self.cfg.fps_cap > 0:
            native = self.clip.delays[self._idx % len(self.clip.delays)]
            wait = int(1000 / self.cfg.fps_cap)
            step = max(1, round(wait / max(native, 1)))
        prev = self._idx
        self._idx = (self._idx + step) % len(self._frames)
        if self._idx < prev and self._audio and self._audio_src and self._audio_src[1] == "video":
            self._audio.restart()  # recale le son de la vidéo à chaque boucle
        self.update()
        self._timer.start(self._delay())

    def set_paused(self, paused: bool) -> None:
        self._paused = paused
        self._reschedule()
        self.sync_audio()

    # ------------------------------------------------------------------- son
    def sync_audio(self) -> None:
        """Démarre / arrête le son selon : interrupteur global, case de l'animation, pause."""
        want = HAVE_AUDIO and self._audio_src is not None and self._sound_on() and self.cfg.sound
        if want and self._audio is None:
            path, kind = self._audio_src
            self._audio = AudioPlayer(path, loop=(kind == "sidecar"), parent=self)
        elif not want and self._audio is not None:
            self._audio.shutdown()
            self._audio.deleteLater()
            self._audio = None
        if self._audio:
            self._audio.set_volume(self._volume())
            if self._paused:
                self._audio.pause()
            else:
                self._audio.play()

    def shutdown(self) -> None:
        self._closing = True
        if self._audio:
            self._audio.shutdown()
            self._audio = None
        self._timer.stop()
        self._hide_timer.stop()
        self._wheel_timer.stop()
        self.hide()

    def ensure_visible(self) -> None:
        """Filet de sécurité : si Windows a masqué / minimisé l'animation (Win+D), on la réaffiche."""
        if self._closing or not self.cfg.on_top:
            return
        hwnd = int(self.winId())
        if winutils.window_hidden(hwnd):
            winutils.show_no_activate(hwnd)

    def set_topmost(self, on: bool) -> None:
        """Passe temporairement au-dessus / sous les autres fenêtres (utilisé quand le panneau est actif)."""
        if self.cfg.on_top:
            winutils.set_topmost(int(self.winId()), on)

    def showEvent(self, ev) -> None:
        super().showEvent(ev)
        self._reschedule()

    def hideEvent(self, ev) -> None:
        super().hideEvent(ev)
        self._timer.stop()

    # ------------------------------------------------------------- intelli-hide
    def _check_hover(self) -> None:
        inside = self.frameGeometry().contains(QCursor.pos())
        self.setWindowOpacity(0.0 if inside else self.cfg.opacity)

    # ------------------------------------------------------------ mode édition
    def set_edit_mode(self, on: bool) -> None:
        if self._edit == on:
            return
        self._edit = on
        self.setWindowOpacity(self.cfg.opacity)
        self._apply_flags()
        self.update()

    def set_selected(self, on: bool) -> None:
        if self._selected != on:
            self._selected = on
            if self._edit:
                self.update()

    def snap(self, pos: QPoint) -> QPoint:
        """Colle la zone visible de l'animation aux bords de l'écran si elle en est proche."""
        if not self._snap_enabled():
            return pos
        centre = pos + QPoint(self.width() // 2, self.height() // 2)
        screen = QGuiApplication.screenAt(centre) or QGuiApplication.primaryScreen()
        if screen is None:
            return pos
        area = screen.availableGeometry()  # sans la barre des tâches
        c = self._content
        x, y = pos.x(), pos.y()

        left, right = x + c.left(), x + c.left() + c.width()
        a_left, a_right = area.left(), area.left() + area.width()
        if abs(left - a_left) <= SNAP_PX:
            x += a_left - left
        elif abs(right - a_right) <= SNAP_PX:
            x += a_right - right

        top, bottom = y + c.top(), y + c.top() + c.height()
        a_top, a_bottom = area.top(), area.top() + area.height()
        if abs(top - a_top) <= SNAP_PX:
            y += a_top - top
        elif abs(bottom - a_bottom) <= SNAP_PX:
            y += a_bottom - bottom
        return QPoint(x, y)

    def mousePressEvent(self, ev) -> None:
        if self._edit and ev.button() == Qt.MouseButton.LeftButton:
            self._drag_off = ev.globalPosition().toPoint() - self.frameGeometry().topLeft()
            self.pressed.emit()

    def mouseMoveEvent(self, ev) -> None:
        if self._edit and self._drag_off is not None:
            self.move(self.snap(ev.globalPosition().toPoint() - self._drag_off))

    def mouseReleaseEvent(self, ev) -> None:
        if self._edit and self._drag_off is not None:
            self._drag_off = None
            self.cfg.x, self.cfg.y = self.x(), self.y()
            self.changed.emit()

    def wheelEvent(self, ev) -> None:
        if not self._edit:
            return
        factor = 1.05 if ev.angleDelta().y() > 0 else 1 / 1.05
        self.cfg.scale = min(8.0, max(0.05, self.cfg.scale * factor))
        self.scale_live.emit()
        self._wheel_timer.start()

    def _apply_wheel(self) -> None:
        self.rebuild()
        self.changed.emit()
