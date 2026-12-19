"""Galerie d'animations : une carte par fichier, aperçu animé (3 premières secondes) au survol.

Tout ce qui est lent (lecture des fichiers) se fait dans des threads : la galerie reste fluide
même avec une grande bibliothèque. Les miniatures ne sont chargées que pour les cartes visibles.
"""

from __future__ import annotations

from collections import OrderedDict
from pathlib import Path

from PySide6.QtCore import QObject, QPoint, QRect, QRunnable, QSize, Qt, QThreadPool, QTimer, Signal, Slot
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPalette, QPen, QPixmap
from PySide6.QtWidgets import (
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from .library import norm
from .loader import load_preview

CARD_W, CARD_H = 188, 190
THUMB_H = 126
SPACING = 12
THUMB_SIDE = 200   # miniature fixe (1re image)
CLIP_SIDE = 256    # aperçu animé
CLIP_CACHE = 6     # aperçus gardés en mémoire (les plus récents)


# ====================================================================== chargement des aperçus
class _Bridge(QObject):
    done = Signal(object, object, object)  # job, Preview | None, erreur | None

    def __init__(self, callback) -> None:
        super().__init__()
        self._callback = callback
        self.done.connect(self._dispatch)

    @Slot(object, object, object)
    def _dispatch(self, job, res, err) -> None:
        self._callback(job, res, err)


class _Job(QRunnable):
    def __init__(self, bridge: _Bridge, key: str, path: Path, kind: str) -> None:
        super().__init__()
        self.bridge, self.key, self.path, self.kind = bridge, key, path, kind
        self.cancelled = False

    def run(self) -> None:
        if self.cancelled:  # l'utilisateur a quitté la carte avant que le travail commence
            self.bridge.done.emit(self, None, None)
            return
        try:
            if self.kind == "thumb":
                res = load_preview(self.path, THUMB_SIDE, first_only=True)
            else:
                res = load_preview(self.path, CLIP_SIDE)
        except Exception as e:
            self.bridge.done.emit(self, None, e)
            return
        self.bridge.done.emit(self, res, None)


class PreviewService(QObject):
    """Miniatures et aperçus animés, chargés à la demande et gardés en cache."""

    ready = Signal(str, str)  # clé du fichier, "thumb" | "clip"

    def __init__(self) -> None:
        super().__init__()
        self.thumbs: dict[str, QPixmap | None] = {}   # None = illisible
        self.sizes: dict[str, tuple[int, int]] = {}   # taille d'origine
        self.clips: OrderedDict[str, tuple[list[QPixmap], list[int]]] = OrderedDict()
        self._pools = {"thumb": QThreadPool(), "clip": QThreadPool()}
        self._pools["thumb"].setMaxThreadCount(2)
        self._pools["clip"].setMaxThreadCount(1)
        self._jobs: dict[tuple[str, str], _Job] = {}
        self._bridge = _Bridge(self._on_done)

    def request(self, path: Path | str, kind: str) -> None:
        key = norm(path)
        if kind == "thumb" and key in self.thumbs:
            return
        if kind == "clip" and key in self.clips:
            self.clips.move_to_end(key)
            return
        old = self._jobs.get((key, kind))
        if old is not None and not old.cancelled:
            return
        job = _Job(self._bridge, key, Path(path), kind)
        self._jobs[(key, kind)] = job
        self._pools[kind].start(job)

    def cancel_clip(self, path: Path | str) -> None:
        job = self._jobs.get((norm(path), "clip"))
        if job:
            job.cancelled = True

    def clear(self) -> None:
        self.thumbs.clear()
        self.sizes.clear()
        self.clips.clear()

    def shutdown(self) -> None:
        for pool in self._pools.values():
            pool.clear()
            pool.waitForDone(3000)

    def _on_done(self, job: _Job, res, err) -> None:
        if self._jobs.get((job.key, job.kind)) is job:
            del self._jobs[(job.key, job.kind)]
        if job.cancelled and res is None:
            return
        if job.kind == "thumb":
            if res is None:
                self.thumbs[job.key] = None
            else:
                self.thumbs[job.key] = QPixmap.fromImage(res.frames[0])
                self.sizes[job.key] = res.size
        else:
            if res is None:
                return
            frames = [QPixmap.fromImage(i) for i in res.frames]
            self.clips[job.key] = (frames, res.delays)
            self.sizes.setdefault(job.key, res.size)
            if self.thumbs.get(job.key) is None:
                self.thumbs[job.key] = frames[0]
            while len(self.clips) > CLIP_CACHE:
                self.clips.popitem(last=False)
        self.ready.emit(job.key, job.kind)


# ====================================================================== une carte
def _fit(src: QSize, box: QRect) -> QRect:
    s = src.scaled(box.size(), Qt.AspectRatioMode.KeepAspectRatio)
    return QRect(box.center().x() - s.width() // 2, box.center().y() - s.height() // 2, s.width(), s.height())


class Card(QWidget):
    clicked = Signal(object)
    display_toggled = Signal(object)
    sound_toggled = Signal(object)
    context_requested = Signal(object, QPoint)

    def __init__(self, path: Path, service: PreviewService, has_audio: bool) -> None:
        super().__init__()
        self.path = path
        self.key = norm(path)
        self.service = service
        self.has_audio = has_audio
        self.enabled = False
        self.sound = False
        self.selected = False
        self.hover = False
        self._frames: list[QPixmap] | None = None
        self._delays: list[int] = []
        self._i = 0
        self._dbl = False

        self.setFixedSize(CARD_W, CARD_H)
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip(f"{path.name}\n{path}\n\nClic : régler · Double-clic ou rond en haut à gauche : afficher / masquer")
        self._badge_display = QRect(14, 14, 24, 24)
        self._badge_sound = QRect(CARD_W - 38, 14, 24, 24)

        self._delay = QTimer(self)  # petit délai avant de lancer l'aperçu (pas de chargement si on ne fait que passer)
        self._delay.setSingleShot(True)
        self._delay.setInterval(150)
        self._delay.timeout.connect(self._begin_preview)
        self._tick = QTimer(self)
        self._tick.setSingleShot(True)
        self._tick.timeout.connect(self._advance)

    def matches(self, text: str) -> bool:
        return text in self.path.name.lower()

    # ------------------------------------------------------------ aperçu au survol
    def enterEvent(self, ev) -> None:
        self.hover = True
        self._delay.start()
        self.update()

    def leaveEvent(self, ev) -> None:
        self.hover = False
        self._delay.stop()
        self._tick.stop()
        self._frames = None
        self._i = 0
        if self.key not in self.service.clips:
            self.service.cancel_clip(self.path)
        self.update()

    def _begin_preview(self) -> None:
        if not self.hover:
            return
        clip = self.service.clips.get(self.key)
        if clip:
            self.start_playback(clip)
        else:
            self.service.request(self.path, "clip")

    def clip_ready(self) -> None:
        if self.hover and self._frames is None:
            clip = self.service.clips.get(self.key)
            if clip:
                self.start_playback(clip)

    def start_playback(self, clip: tuple[list[QPixmap], list[int]]) -> None:
        self._frames, self._delays = clip
        self._i = 0
        if len(self._frames) > 1:
            self._tick.start(self._delays[0])
        self.update()

    def _advance(self) -> None:
        if not self._frames or not self.hover:
            return
        self._i = (self._i + 1) % len(self._frames)
        self._tick.start(self._delays[self._i])
        self.update()

    # ------------------------------------------------------------ dessin
    def paintEvent(self, ev) -> None:
        if self.key not in self.service.thumbs:
            self.service.request(self.path, "thumb")  # chargé seulement quand la carte est visible
        pal = self.palette()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)

        card = self.rect().adjusted(2, 2, -2, -2)
        p.setBrush(pal.color(QPalette.ColorRole.AlternateBase if self.hover else QPalette.ColorRole.Base))
        if self.selected:
            p.setPen(QPen(pal.color(QPalette.ColorRole.Highlight), 2.5))
        else:
            p.setPen(QPen(pal.color(QPalette.ColorRole.Mid), 1))
        p.drawRoundedRect(card, 10, 10)

        area = QRect(10, 10, CARD_W - 20, THUMB_H)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(pal.color(QPalette.ColorRole.Window))
        p.drawRoundedRect(area, 8, 8)

        if self._frames:
            pm = self._frames[self._i]
        else:
            pm = self.service.thumbs.get(self.key)
        if pm is not None and not pm.isNull():
            box = area.adjusted(-6, -6, 6, 6) if self.hover else area.adjusted(4, 4, -4, -4)  # léger zoom au survol
            p.drawPixmap(_fit(pm.size(), box), pm)
        else:
            p.setPen(pal.color(QPalette.ColorRole.PlaceholderText))
            p.setFont(QFont(self.font().family(), 16))
            failed = self.key in self.service.thumbs
            p.drawText(area, Qt.AlignmentFlag.AlignCenter, "?" if failed else "…")

        # pastille « afficher sur le bureau »
        self._badge(p, self._badge_display, "✓", self.enabled)
        if self.has_audio:
            self._badge(p, self._badge_sound, "♪", self.sound)

        # nom + infos
        name_font = QFont(self.font())
        name_font.setBold(True)
        fm = QFontMetrics(name_font)
        p.setFont(name_font)
        p.setPen(pal.color(QPalette.ColorRole.Text))
        p.drawText(QRect(12, THUMB_H + 16, CARD_W - 24, 20), Qt.AlignmentFlag.AlignVCenter,
                   fm.elidedText(self.path.stem, Qt.TextElideMode.ElideMiddle, CARD_W - 24))
        info = QFont(self.font())
        info.setPointSizeF(max(7.0, info.pointSizeF() - 1.5))
        p.setFont(info)
        p.setPen(pal.color(QPalette.ColorRole.PlaceholderText))
        w_h = self.service.sizes.get(self.key)
        bits = [f"{w_h[0]}×{w_h[1]}"] if w_h and w_h[0] else []
        bits.append(self.path.suffix.lstrip(".").upper())
        if self.has_audio:
            bits.append("son")
        p.drawText(QRect(12, THUMB_H + 36, CARD_W - 24, 18), Qt.AlignmentFlag.AlignVCenter, " · ".join(bits))
        p.end()

    def _badge(self, p: QPainter, rect: QRect, glyph: str, on: bool) -> None:
        pal = self.palette()
        if on:
            p.setBrush(pal.color(QPalette.ColorRole.Highlight))
            p.setPen(QPen(QColor("white"), 1.5))
        else:
            p.setBrush(QColor(0, 0, 0, 120))
            p.setPen(QPen(QColor(255, 255, 255, 200), 1.5))
        p.drawEllipse(rect)
        if on or glyph == "♪":
            f = QFont(self.font())
            f.setBold(True)
            p.setFont(f)
            p.setPen(QColor("white") if on else QColor(255, 255, 255, 200))
            p.drawText(rect, Qt.AlignmentFlag.AlignCenter, glyph)

    # ------------------------------------------------------------ souris
    def _hit(self, pos: QPoint) -> str:
        if self._badge_display.contains(pos):
            return "display"
        if self.has_audio and self._badge_sound.contains(pos):
            return "sound"
        return "body"

    def mouseReleaseEvent(self, ev) -> None:
        if ev.button() != Qt.MouseButton.LeftButton:
            return
        if self._dbl:  # le 2e clic d'un double-clic a déjà été traité
            self._dbl = False
            return
        what = self._hit(ev.position().toPoint())
        if what == "display":
            self.display_toggled.emit(self)
        elif what == "sound":
            self.sound_toggled.emit(self)
        else:
            self.clicked.emit(self)

    def mouseDoubleClickEvent(self, ev) -> None:
        if ev.button() != Qt.MouseButton.LeftButton:
            return
        self._dbl = True
        what = self._hit(ev.position().toPoint())
        if what == "sound":
            self.sound_toggled.emit(self)
        else:
            self.display_toggled.emit(self)

    def contextMenuEvent(self, ev) -> None:
        self.context_requested.emit(self, ev.globalPos())


# ====================================================================== sections + galerie
class Section(QWidget):
    def __init__(self, title: str, cards: list[Card]) -> None:
        super().__init__()
        self.title = title
        self.cards = cards
        self.show_all = QPushButton("Tout afficher")
        self.hide_all = QPushButton("Tout masquer")
        for b in (self.show_all, self.hide_all):
            b.setFlat(True)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
        name = QLabel(f"<b>{title}</b>")
        count = QLabel(f"{len(cards)} animation{'s' if len(cards) > 1 else ''}")
        count.setStyleSheet("color: gray;")
        head = QHBoxLayout()
        head.setContentsMargins(0, 0, 0, 0)
        head.addWidget(name)
        head.addWidget(count)
        head.addStretch(1)
        head.addWidget(self.show_all)
        head.addWidget(self.hide_all)

        self.grid = QGridLayout()
        self.grid.setContentsMargins(0, 0, 0, 0)
        self.grid.setSpacing(SPACING)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 6)
        lay.addLayout(head)
        lay.addLayout(self.grid)

    def layout_cards(self, cols: int, text: str) -> None:
        while self.grid.count():
            self.grid.takeAt(0)
        shown = [c for c in self.cards if c.matches(text)]
        for c in self.cards:
            c.setVisible(c in shown)
        for i, c in enumerate(shown):
            self.grid.addWidget(c, i // cols, i % cols, Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        self.grid.setColumnStretch(cols, 1)
        self.setVisible(bool(shown))


class Gallery(QScrollArea):
    selected = Signal(str)
    display_toggled = Signal(str)
    sound_toggled = Signal(str)
    section_action = Signal(list, bool)       # chemins, afficher ?
    context_requested = Signal(str, QPoint)

    def __init__(self, service: PreviewService) -> None:
        super().__init__()
        self.service = service
        self.service.ready.connect(self._on_ready)
        self.setWidgetResizable(True)
        self.setFrameShape(QScrollArea.Shape.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._inner = QWidget()
        self._lay = QVBoxLayout(self._inner)
        self._lay.setContentsMargins(6, 6, 6, 6)
        self._lay.setSpacing(10)
        self.setWidget(self._inner)
        self._sections: list[Section] = []
        self._cards: dict[str, Card] = {}
        self._text = ""
        self._cols = 0
        self._selected_key: str | None = None
        self._empty = QLabel()
        self._empty.setWordWrap(True)
        self._empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._empty.setStyleSheet("color: gray; padding: 40px;")

    # ------------------------------------------------------------ contenu
    def populate(self, sections: list[tuple[str, list[Path]]], has_audio, empty_text: str) -> None:
        for s in self._sections:
            s.setParent(None)
            s.deleteLater()
        self._empty.setParent(None)
        while self._lay.count():
            self._lay.takeAt(0)
        self._sections.clear()
        self._cards.clear()

        for title, paths in sections:
            cards = []
            for path in paths:
                c = Card(path, self.service, has_audio(path))
                c.clicked.connect(lambda card: self._select_card(card))
                c.display_toggled.connect(lambda card: self.display_toggled.emit(str(card.path)))
                c.sound_toggled.connect(lambda card: self.sound_toggled.emit(str(card.path)))
                c.context_requested.connect(lambda card, pos: self.context_requested.emit(str(card.path), pos))
                self._cards[c.key] = c
                cards.append(c)
            sec = Section(title, cards)
            sec.show_all.clicked.connect(lambda _=False, ps=paths: self.section_action.emit([str(p) for p in ps], True))
            sec.hide_all.clicked.connect(lambda _=False, ps=paths: self.section_action.emit([str(p) for p in ps], False))
            self._sections.append(sec)
            self._lay.addWidget(sec)
        if not self._sections:
            self._empty.setText(empty_text)
            self._lay.addWidget(self._empty)
        self._lay.addStretch(1)
        self._cols = 0
        self.relayout()
        if self._selected_key in self._cards:
            self._cards[self._selected_key].selected = True

    def has(self, path: Path | str) -> bool:
        return norm(path) in self._cards

    def set_filter(self, text: str) -> None:
        self._text = text.strip().lower()
        self.relayout(force=True)

    def refresh_states(self, find) -> None:
        """find(path) -> AnimConfig | None"""
        for c in self._cards.values():
            cfg = find(c.path)
            on, snd = bool(cfg and cfg.enabled), bool(cfg and cfg.sound)
            if (c.enabled, c.sound) != (on, snd):
                c.enabled, c.sound = on, snd
                c.update()

    # ------------------------------------------------------------ sélection
    def _select_card(self, card: Card) -> None:
        self.select(card.path)

    def select(self, path: Path | str, scroll: bool = False) -> None:
        key = norm(path)
        self._selected_key = key
        for k, c in self._cards.items():
            if c.selected != (k == key):
                c.selected = k == key
                c.update()
        card = self._cards.get(key)
        if card and scroll:
            self.ensureWidgetVisible(card)
        if card:
            self.selected.emit(str(card.path))

    def clear_selection(self) -> None:
        self._selected_key = None
        for c in self._cards.values():
            if c.selected:
                c.selected = False
                c.update()

    # ------------------------------------------------------------ mise en page
    def relayout(self, force: bool = False) -> None:
        width = self.viewport().width() - 12
        cols = max(1, (width + SPACING) // (CARD_W + SPACING))
        if cols == self._cols and not force:
            return
        self._cols = cols
        for s in self._sections:
            s.layout_cards(cols, self._text)

    def resizeEvent(self, ev) -> None:
        super().resizeEvent(ev)
        self.relayout()

    def _on_ready(self, key: str, kind: str) -> None:
        card = self._cards.get(key)
        if card is None:
            return
        if kind == "clip":
            card.clip_ready()
        card.update()
