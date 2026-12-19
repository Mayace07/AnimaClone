"""Gestionnaire des animations + icône de la barre des tâches (le panneau est dans panel.py)."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from PySide6.QtCore import QObject, QRunnable, Qt, QThreadPool, QTimer, Signal, Slot
from PySide6.QtGui import QAction, QColor, QGuiApplication, QIcon, QImage, QPainter, QPixmap
from PySide6.QtWidgets import QMenu, QSystemTrayIcon, QWidget

from . import winutils
from .audio import HAVE_AUDIO
from .config import TEMPLATE_KEYS, AnimConfig, Config
from .library import audio_source, library_dir, norm
from .loader import Clip, load_clip, scaled_frames
from .overlay import Overlay, content_bbox

def make_icon() -> QIcon:
    pm = QPixmap(64, 64)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setBrush(QColor(0, 150, 255))
    p.setPen(Qt.PenStyle.NoPen)
    p.drawEllipse(4, 4, 56, 56)
    p.setBrush(QColor(255, 255, 255))
    p.drawEllipse(22, 14, 20, 20)
    p.drawEllipse(14, 36, 36, 14)
    p.end()
    return QIcon(pm)


# Taille de départ d'une animation qu'on affiche pour la première fois : elle tient dans
# cette part de l'écran (largeur, hauteur). Une petite animation n'est jamais agrandie.
AUTO_MAX_W = 0.25
AUTO_MAX_H = 0.40


def auto_scale(w: int, h: int, area_w: int, area_h: int) -> float:
    s = min(area_w * AUTO_MAX_W / max(1, w), area_h * AUTO_MAX_H / max(1, h), 1.0)
    return max(0.05, round(s, 2))


@dataclass
class _Prepared:
    """Résultat d'un chargement : tout est déjà calculé, il ne reste qu'à créer la fenêtre."""
    clip: Clip
    frames: list[QImage]
    bbox: tuple[int, int, int, int]
    scale: float
    flip: bool


class _LoadBridge(QObject):
    """Ramène le résultat d'un chargement (fait dans un autre thread) dans le thread de l'interface."""

    done = Signal(object, object, object)  # cfg, _Prepared | None, erreur | None

    def __init__(self, callback: Callable) -> None:
        super().__init__()
        self._callback = callback
        self.done.connect(self._dispatch)

    @Slot(object, object, object)
    def _dispatch(self, cfg, prep, err) -> None:
        self._callback(cfg, prep, err)


class _LoadJob(QRunnable):
    """Décode le fichier, calcule la taille de départ et redimensionne les images, hors du thread d'affichage."""

    def __init__(self, bridge: _LoadBridge, cfg: AnimConfig, path: Path, area: tuple[int, int]):
        super().__init__()
        self._bridge, self._cfg, self._path, self._area = bridge, cfg, path, area
        # Réglages « photographiés » au départ : le thread ne touche jamais à cfg.
        self._key, self._scale, self._flip, self._auto = cfg.key_color, cfg.scale, cfg.flip, cfg.auto_scale

    def run(self) -> None:
        try:
            clip = load_clip(self._path, self._key)
            scale = auto_scale(clip.width, clip.height, *self._area) if self._auto else self._scale
            frames = scaled_frames(clip.frames, max(0.05, scale), self._flip)
            prep = _Prepared(clip, frames, content_bbox(clip), scale, self._flip)
        except Exception as e:  # fichier absent, format cassé, mémoire...
            self._bridge.done.emit(self._cfg, None, e)
            return
        self._bridge.done.emit(self._cfg, prep, None)


class Manager:
    """Possède la config et les fenêtres d'animation.

    Une animation cochée = une fenêtre (et des images en mémoire).
    Décochée, elle est déchargée : une grande bibliothèque ne coûte rien.
    """

    def __init__(self, config: Config, library: Path | None = None):
        self.config = config
        self.library = library or library_dir()
        self.overlays: dict[int, Overlay] = {}   # clé : id(AnimConfig)
        self.errors: list[str] = []
        self.on_load_failed: Callable[[], None] | None = None  # un chargement a échoué (voir self.errors)
        self.on_overlay_scaled: Callable[[AnimConfig], None] | None = None  # molette sur une animation
        self.on_overlay_pressed: Callable[[AnimConfig], None] | None = None  # clic sur une animation (placement)
        self._selected_id: int | None = None  # animation choisie dans le panneau (cadre mis en évidence)
        self.edit_mode = False
        self.user_paused = False
        self.on_shown: Callable[[], None] | None = None  # appelé après (ré)affichage d'une animation
        self._fullscreen_paused = False

        # Chargements dans un thread à part, un à la fois : l'interface et les autres animations ne se figent pas.
        self._pool = QThreadPool()
        self._pool.setMaxThreadCount(1)
        self._bridge = _LoadBridge(self._on_loaded)
        self._pending: set[int] = set()  # id(AnimConfig) en cours de chargement

        self._migrate_paths()
        for cfg in self.config.settings.items:
            if cfg.enabled:
                self._load(cfg)

        # Toutes les secondes (coût négligeable) : applis plein écran + animations masquées par Windows
        self._fs_timer = QTimer()
        self._fs_timer.setInterval(1000)
        self._fs_timer.timeout.connect(self._tick)
        self._fs_timer.start()

    # ------------------------------------------------------------------ chemins
    def abs_path(self, cfg: AnimConfig) -> Path:
        p = Path(cfg.path)
        return p if p.is_absolute() else self.library / p

    def store_path(self, p: Path) -> str:
        """Relatif au dossier animations s'il y est (le dossier reste déplaçable), absolu sinon."""
        try:
            return str(Path(p).resolve().relative_to(self.library.resolve()))
        except ValueError:
            return str(p)

    def find(self, p: Path | str) -> AnimConfig | None:
        key = norm(p)
        for cfg in self.config.settings.items:
            if norm(self.abs_path(cfg)) == key:
                return cfg
        return None

    def in_library(self, cfg: AnimConfig) -> bool:
        return not Path(cfg.path).is_absolute()

    def _migrate_paths(self) -> None:
        """Anciennes configs : les chemins absolus situés dans le dossier animations deviennent relatifs."""
        for cfg in self.config.settings.items:
            p = Path(cfg.path)
            if p.is_absolute():
                rel = self.store_path(p)
                if not Path(rel).is_absolute():
                    cfg.path = rel

    # ------------------------------------------------------------------ gestion
    def _load(self, cfg: AnimConfig) -> None:
        """Lance le chargement en arrière-plan ; la fenêtre apparaît dans _on_loaded."""
        key = id(cfg)
        if key in self._pending or key in self.overlays:
            return
        self._pending.add(key)
        self._pool.start(_LoadJob(self._bridge, cfg, self.abs_path(cfg), self.screen_area()))

    def _on_loaded(self, cfg: AnimConfig, prep: _Prepared | None, err: Exception | None) -> None:
        self._pending.discard(id(cfg))
        still_there = any(c is cfg for c in self.config.settings.items)
        if not (still_there and cfg.enabled) or id(cfg) in self.overlays:
            return  # décochée / oubliée pendant le chargement : on jette le résultat
        if prep is None:
            name = self.abs_path(cfg).name
            if isinstance(err, FileNotFoundError):
                self.errors.append(f"{name} : fichier introuvable (animation désactivée)")
            else:
                self.errors.append(f"{name} : {err}")
            # Sans ça, l'animation resterait « cochée » dans la config et l'erreur reviendrait à chaque démarrage.
            cfg.enabled = False
            self.config.save()
            if self.on_load_failed:
                self.on_load_failed()
            return
        if cfg.auto_scale:  # première fois : on garde la taille de départ calculée
            cfg.scale = prep.scale
            cfg.auto_scale = False
            self.config.save()
        self._make_overlay(cfg, prep)

    def _make_overlay(self, cfg: AnimConfig, prep: _Prepared) -> None:
        path = self.abs_path(cfg)
        # Si la taille / le miroir ont changé pendant le chargement, l'Overlay recalcule lui-même ses images.
        same = cfg.scale == prep.scale and cfg.flip == prep.flip
        ov = Overlay(
            cfg,
            prep.clip,
            snap_enabled=lambda: self.config.settings.snap_edges,
            audio_src=audio_source(path),
            sound_on=lambda: self.config.settings.sound_enabled,
            volume=lambda: self.config.settings.volume / 100,
            frames=prep.frames if same else None,
            bbox=prep.bbox,
        )
        ov.changed.connect(self.config.save)
        ov.scale_live.connect(lambda c=cfg: self.on_overlay_scaled(c) if self.on_overlay_scaled else None)
        ov.pressed.connect(lambda c=cfg: self.on_overlay_pressed(c) if self.on_overlay_pressed else None)
        ov.set_selected(id(cfg) == self._selected_id)
        ov.set_paused(self.paused)
        ov.set_edit_mode(self.edit_mode)
        self.overlays[id(cfg)] = ov
        self._shown()

    def set_selected(self, cfg: AnimConfig | None) -> None:
        """Met en évidence (en mode placement) l'animation choisie dans le panneau."""
        self._selected_id = id(cfg) if cfg else None
        for key, ov in self.overlays.items():
            ov.set_selected(key == self._selected_id)

    @staticmethod
    def screen_area() -> tuple[int, int]:
        screen = QGuiApplication.primaryScreen()
        area = screen.availableGeometry() if screen else None
        return (area.width(), area.height()) if area else (1920, 1080)

    def shutdown(self) -> None:
        """À appeler avant de quitter : n'abandonne pas un chargement en plein milieu."""
        self._pool.clear()
        self._pool.waitForDone(5000)

    def _destroy(self, cfg: AnimConfig) -> None:
        ov = self.overlays.pop(id(cfg), None)
        if ov:
            ov.shutdown()
            ov.deleteLater()

    def disable_missing(self) -> None:
        """Désactive (et décharge) les animations dont le fichier a disparu du disque.

        Les réglages sont conservés : si le fichier revient, il réapparaît décoché avec ses réglages.
        """
        changed = False
        for cfg in self.config.settings.items:
            if cfg.enabled and not self.abs_path(cfg).exists():
                cfg.enabled = False
                self._destroy(cfg)
                changed = True
        if changed:
            self.config.save()

    def _shown(self) -> None:
        if self.on_shown:
            self.on_shown()

    def make_cfg(self, p: Path | str) -> AnimConfig:
        """Nouvelle config (non enregistrée) : réglages par défaut + modèle de l'utilisateur."""
        p = Path(p)
        cfg = AnimConfig(path=self.store_path(p), enabled=False, auto_scale=True)
        st = self.config.settings
        for k in TEMPLATE_KEYS:
            if k in st.template:
                setattr(cfg, k, st.template[k])
        if st.template_with_scale and "scale" in st.template:
            cfg.scale = float(st.template["scale"])
            cfg.auto_scale = False
        return cfg

    def set_template(self, values: dict, with_scale: bool) -> None:
        """Mémorise ces réglages pour toutes les animations ajoutées ensuite."""
        st = self.config.settings
        st.template = {k: v for k, v in values.items() if k in TEMPLATE_KEYS + ("scale",)}
        st.template_with_scale = with_scale
        self.config.save()

    def clear_template(self) -> None:
        self.config.settings.template = {}
        self.config.settings.template_with_scale = False
        self.config.save()

    def apply_to_all(self, values: dict) -> None:
        """Copie ces réglages (sauf la taille, qui dépend de chaque fichier) sur toutes les animations connues."""
        for cfg in self.config.settings.items:
            for k in TEMPLATE_KEYS:
                if k in values:
                    setattr(cfg, k, values[k])
            self.apply(cfg)

    def cfg_for(self, path: Path | str, create: bool = False) -> AnimConfig | None:
        """Config d'un fichier ; créée (désactivée) si besoin et demandé."""
        p = Path(path)
        cfg = self.find(p)
        if cfg is None and create:
            cfg = self.make_cfg(p)
            n = len(self.config.settings.items)
            cfg.x = cfg.y = 120 + 40 * (n % 8)
            self.config.settings.items.append(cfg)
        return cfg

    def set_enabled(self, path: Path | str, on: bool) -> bool:
        """Active / désactive une animation (crée sa config au besoin).

        Le chargement se fait en arrière-plan : en cas d'échec, l'animation est décochée plus tard
        et on_load_failed est appelé.
        """
        cfg = self.cfg_for(path, create=on)
        if cfg is None:  # désactiver une animation inconnue : rien à faire
            return True
        if on:
            cfg.enabled = True  # avant _load : sinon le résultat serait jeté
            self._load(cfg)
        else:
            cfg.enabled = False
            self._destroy(cfg)
        self.config.save()
        return True

    def has_audio(self, path: Path | str) -> bool:
        return HAVE_AUDIO and audio_source(Path(path)) is not None

    def sync_audio(self) -> None:
        for ov in self.overlays.values():
            ov.sync_audio()

    def set_sound(self, on: bool) -> None:
        self.config.settings.sound_enabled = on
        self.config.save()
        self.sync_audio()

    def set_volume(self, v: int) -> None:
        self.config.settings.volume = v
        self.config.save()
        self.sync_audio()

    def set_overlays_topmost(self, on: bool) -> None:
        for ov in self.overlays.values():
            ov.set_topmost(on)

    def remove(self, cfg: AnimConfig) -> None:
        self._destroy(cfg)
        self.config.settings.items.remove(cfg)
        self.config.save()

    def apply(self, cfg: AnimConfig, reload_clip: bool = False) -> None:
        if not cfg.enabled:
            self._destroy(cfg)
        elif id(cfg) in self._pending:
            pass  # chargement en cours : la fenêtre prendra les réglages actuels en arrivant
        elif reload_clip or id(cfg) not in self.overlays:
            self._destroy(cfg)
            self._load(cfg)
        else:
            self.overlays[id(cfg)].rebuild()
            self._shown()
        self.config.save()

    # -------------------------------------------------------------------- pause
    @property
    def paused(self) -> bool:
        return self.user_paused or self._fullscreen_paused

    def _sync_pause(self) -> None:
        for ov in self.overlays.values():
            ov.set_paused(self.paused)

    def set_user_pause(self, on: bool) -> None:
        self.user_paused = on
        self._sync_pause()

    def _tick(self) -> None:
        self._check_fullscreen()
        for ov in list(self.overlays.values()):
            ov.ensure_visible()

    def _check_fullscreen(self) -> None:
        want = self.config.settings.pause_on_fullscreen and winutils.fullscreen_app_running()
        if want != self._fullscreen_paused:
            self._fullscreen_paused = want
            self._sync_pause()

    def set_edit_mode(self, on: bool) -> None:
        self.edit_mode = on
        for ov in self.overlays.values():
            ov.set_edit_mode(on)
        self._shown()


def build_tray(app, mgr: Manager, panel: QWidget) -> QSystemTrayIcon:
    tray = QSystemTrayIcon(make_icon(), app)
    tray.setToolTip("AnimaClone")
    menu = QMenu()
    a_open = QAction("Ouvrir le panneau", menu)
    a_open.triggered.connect(lambda: (panel.show(), panel.raise_(), panel.activateWindow()))
    a_pause = QAction("Mettre en pause", menu, checkable=True)
    a_pause.toggled.connect(mgr.set_user_pause)
    a_quit = QAction("Quitter", menu)
    a_quit.triggered.connect(app.quit)
    for a in (a_open, a_pause):
        menu.addAction(a)
    menu.addSeparator()
    menu.addAction(a_quit)
    tray.setContextMenu(menu)
    tray.activated.connect(
        lambda reason: a_open.trigger() if reason == QSystemTrayIcon.ActivationReason.Trigger else None
    )
    tray.show()
    return tray
