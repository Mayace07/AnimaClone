"""Panneau de contrôle : galerie d'animations à gauche, aperçu + réglages de l'animation choisie à droite."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QEvent, QTimer, QUrl, Qt
from PySide6.QtGui import QColor, QDesktopServices, QGuiApplication
from PySide6.QtWidgets import (
    QCheckBox,
    QColorDialog,
    QDialog,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSlider,
    QSpinBox,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from . import winutils
from .audio import HAVE_AUDIO
from .config import AnimConfig
from .gallery import Gallery, PreviewService
from .library import norm, scan
from .loader import SUPPORTED_EXT, VIDEO_EXT
from .manager import Manager, auto_scale, make_icon

SIDE_W = 360
PANE_W, PANE_H = 300, 160
BULK_CONFIRM = 8  # « Tout afficher » demande confirmation au-delà


class ControlPanel(QWidget):
    def __init__(self, mgr: Manager):
        super().__init__()
        self.mgr = mgr
        self.service = PreviewService()
        self._loading = False
        self._sel: Path | None = None
        self._scale_user = False  # la taille a été touchée à la main depuis la sélection
        self._apply_cfg: AnimConfig | None = None
        self._pane_scaled: tuple[list, list[int]] | None = None
        self._pane_i = 0

        self.setWindowTitle("AnimaClone")
        self.setWindowIcon(make_icon())
        self.setAcceptDrops(True)
        self.setMinimumSize(900, 580)
        self._restore_size()
        mgr.on_shown = self._raise_self
        mgr.on_load_failed = self._on_load_failed
        mgr.on_overlay_scaled = self._on_overlay_scaled
        mgr.on_overlay_pressed = self._select_cfg

        # ------------------------------------------------------------ barre du haut
        self.search = QLineEdit()
        self.search.setPlaceholderText("Rechercher une animation…")
        self.search.setClearButtonEnabled(True)
        b_add = QPushButton("Ajouter un fichier…")
        b_add.clicked.connect(self._add)
        b_refresh = QPushButton("Actualiser")
        b_refresh.clicked.connect(lambda: self._refresh(clear_cache=True))
        b_open = QPushButton("Dossier animations")
        b_open.clicked.connect(self._open_folder)
        b_hide_all = QPushButton("Tout masquer")
        b_hide_all.setToolTip("Retire toutes les animations du bureau (leurs réglages sont gardés).")
        b_hide_all.clicked.connect(self._hide_all)
        b_opts = QPushButton("Options…")
        b_opts.clicked.connect(self._open_options)
        top = QHBoxLayout()
        top.addWidget(self.search, 1)
        for b in (b_add, b_refresh, b_open, b_hide_all, b_opts):
            top.addWidget(b)

        # ------------------------------------------------------------ galerie
        self.gallery = Gallery(self.service)
        self.gallery.selected.connect(self._on_selected)
        self.gallery.display_toggled.connect(self._toggle_display)
        self.gallery.sound_toggled.connect(self._toggle_sound)
        self.gallery.section_action.connect(self._section_action)
        self.gallery.context_requested.connect(self._card_menu)
        self.search.textChanged.connect(self.gallery.set_filter)
        self.service.ready.connect(self._on_preview_ready)

        # ------------------------------------------------------------ colonne de droite
        self.pane = QLabel("Clique sur une animation pour la régler")
        self.pane.setFixedSize(PANE_W, PANE_H)
        self.pane.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.pane.setWordWrap(True)
        self.pane.setStyleSheet("background: palette(window); border-radius: 8px; color: gray;")
        self._pane_timer = QTimer(self)
        self._pane_timer.setSingleShot(True)
        self._pane_timer.timeout.connect(self._tick_pane)

        self.pane_title = QLabel()
        self.pane_title.setStyleSheet("font-weight: bold;")
        self.pane_title.setWordWrap(True)
        self.pane_info = QLabel()
        self.pane_info.setStyleSheet("color: gray;")

        self.b_show = QPushButton("Afficher sur le bureau")
        self.b_show.setCheckable(True)
        self.b_show.setMinimumHeight(36)
        self.b_show.clicked.connect(lambda: self._sel and self._toggle_display(str(self._sel)))

        self.scale = self._slider(5, 800)
        self.opacity = self._slider(5, 100)
        self.fps = QSpinBox()
        self.fps.setRange(0, 120)
        self.fps.setSpecialValueText("natif")
        self.fps.setSuffix(" fps max")
        self.cb_through = QCheckBox("Les clics passent à travers")
        self.cb_top = QCheckBox("Toujours au premier plan")
        self.cb_top.setToolTip("Décoché : l'animation se comporte comme une fenêtre normale.")
        self.cb_hide = QCheckBox("Disparaît quand la souris la survole")
        self.cb_flip = QCheckBox("Miroir horizontal")
        self.b_key = QPushButton("Couleur transparente (vidéos)…")
        self.b_key_clear = QPushButton("Retirer")
        key_row = QHBoxLayout()
        key_row.addWidget(self.b_key, 1)
        key_row.addWidget(self.b_key_clear)

        self.scale.valueChanged.connect(self._on_scale_changed)
        self.opacity.valueChanged.connect(lambda _: self._push())
        self.fps.valueChanged.connect(lambda _: self._push())
        for cb in (self.cb_through, self.cb_top, self.cb_hide, self.cb_flip):
            cb.toggled.connect(lambda _: self._push())
        self.b_key.clicked.connect(self._pick_key)
        self.b_key_clear.clicked.connect(self._clear_key)

        self.lbl_scale = QLabel()
        self.lbl_opacity = QLabel()
        form = QFormLayout()
        form.addRow("Taille", self._with_label(self.scale, self.lbl_scale))
        form.addRow("Opacité", self._with_label(self.opacity, self.lbl_opacity))
        form.addRow("Vitesse", self.fps)
        form.addRow(self.cb_through)
        form.addRow(self.cb_top)
        form.addRow(self.cb_hide)
        form.addRow(self.cb_flip)
        form.addRow(key_row)
        self.group = QGroupBox("Réglages")
        self.group.setLayout(form)
        self.group.setEnabled(False)

        # --- modèle de réglages (évite de tout reconfigurer à chaque nouvelle animation)
        self.b_template = QToolButton()
        self.b_template.setText("Réglages par défaut ▾")
        self.b_template.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.b_template.setToolTip("Garde ces réglages pour les prochaines animations que tu ajoutes.")
        tmenu = QMenu(self.b_template)
        a_save = tmenu.addAction("Utiliser ces réglages pour les nouvelles animations")
        self.act_scale = tmenu.addAction("   … en incluant la taille (sinon : taille adaptée à l'écran)")
        self.act_scale.setCheckable(True)
        self.act_scale.setChecked(self.mgr.config.settings.template_with_scale)
        tmenu.addSeparator()
        a_all = tmenu.addAction("Appliquer ces réglages à toutes les animations")
        a_reset = tmenu.addAction("Revenir aux réglages d'origine pour les nouvelles")
        a_save.triggered.connect(self._save_template)
        a_all.triggered.connect(self._apply_all)
        a_reset.triggered.connect(self._reset_template)
        self.b_template.setMenu(tmenu)
        self.b_forget = QPushButton("Oublier les réglages")
        self.b_forget.setToolTip("Retire cette animation de la config (et la masque du bureau).")
        self.b_forget.clicked.connect(lambda: self._sel and self._forget(str(self._sel)))
        tools = QHBoxLayout()
        tools.addWidget(self.b_template)
        tools.addStretch(1)
        tools.addWidget(self.b_forget)

        side = QWidget()
        sl = QVBoxLayout(side)
        sl.setContentsMargins(4, 0, 8, 0)
        sl.addWidget(self.pane, 0, Qt.AlignmentFlag.AlignHCenter)
        sl.addWidget(self.pane_title)
        sl.addWidget(self.pane_info)
        sl.addWidget(self.b_show)
        sl.addWidget(self.group)
        sl.addLayout(tools)
        sl.addStretch(1)
        side_scroll = QScrollArea()
        side_scroll.setWidget(side)
        side_scroll.setWidgetResizable(True)
        side_scroll.setFrameShape(QFrame.Shape.NoFrame)
        side_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        side_scroll.setFixedWidth(SIDE_W)

        # ------------------------------------------------------------ barre du bas
        self.cb_edit = QCheckBox("Mode placement : déplacer à la souris, molette = taille")
        self.cb_edit.toggled.connect(self.mgr.set_edit_mode)
        self.lbl_status = QLabel()
        self.lbl_status.setStyleSheet("color: gray;")
        self.lbl_count = QLabel()
        bottom = QHBoxLayout()
        bottom.addWidget(self.cb_edit)
        bottom.addStretch(1)
        bottom.addWidget(self.lbl_status)
        bottom.addWidget(self.lbl_count)

        body = QHBoxLayout()
        body.addWidget(self.gallery, 1)
        body.addWidget(side_scroll)
        lay = QVBoxLayout(self)
        lay.addLayout(top)
        lay.addLayout(body, 1)
        lay.addLayout(bottom)

        self._build_options()

        # Erreurs de chargement : regroupées en une seule fenêtre même si plusieurs fichiers échouent d'un coup.
        self._err_timer = QTimer(self)
        self._err_timer.setSingleShot(True)
        self._err_timer.setInterval(300)
        self._err_timer.timeout.connect(self._show_errors)

        # Les réglages (taille surtout) ne sont appliqués qu'une fois le curseur lâché un instant.
        self._apply_timer = QTimer(self)
        self._apply_timer.setSingleShot(True)
        self._apply_timer.setInterval(150)
        self._apply_timer.timeout.connect(self._flush_apply)

        self._refresh()

    # ====================================================================== options générales
    def _build_options(self) -> None:
        st = self.mgr.config.settings
        self.opts = QDialog(self)
        self.opts.setWindowTitle("Options")
        self.cb_snap = QCheckBox("Aimanter aux bords de l'écran pendant le déplacement")
        self.cb_snap.setChecked(st.snap_edges)
        self.cb_snap.toggled.connect(self._set_snap)
        self.cb_sound = QCheckBox("Activer le son (interrupteur général)")
        self.cb_sound.setChecked(st.sound_enabled)
        self.cb_sound.toggled.connect(self.mgr.set_sound)
        self.vol = self._slider(0, 100)
        self.vol.setValue(st.volume)
        self.vol.valueChanged.connect(self._set_volume)
        self.lbl_vol = QLabel(f"{self.vol.value()} %")
        vol_row = self._with_label(self.vol, self.lbl_vol)
        vol_row.layout().insertWidget(0, QLabel("Volume"))
        if not HAVE_AUDIO:
            self.cb_sound.setEnabled(False)
            self.cb_sound.setToolTip("QtMultimedia n'est pas disponible")
            vol_row.setEnabled(False)
        self.cb_fs = QCheckBox("Mettre en pause quand un jeu / une appli plein écran est actif")
        self.cb_fs.setChecked(st.pause_on_fullscreen)
        self.cb_fs.toggled.connect(self._set_fs)
        self.cb_auto = QCheckBox("Lancer avec Windows")
        self.cb_auto.setChecked(st.autostart)
        self.cb_auto.setEnabled(winutils.IS_WINDOWS)
        self.cb_auto.toggled.connect(self._set_auto)
        formats = " ".join(sorted(e.lstrip(".") for e in SUPPORTED_EXT))
        hint = QLabel(
            f"Dossier : {self.mgr.library}\nFormats : {formats}\nSprite sheet : nom_8x4.png ou nom_8x4_fps24.png\n"
            "Astuce : glisse des fichiers dans la fenêtre pour les afficher."
        )
        hint.setStyleSheet("color: gray;")
        hint.setWordWrap(True)
        hint.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        lay = QVBoxLayout(self.opts)
        for w in (self.cb_snap, self.cb_sound, vol_row, self.cb_fs, self.cb_auto, hint):
            lay.addWidget(w)
        self.opts.setMinimumWidth(480)

    def _open_options(self) -> None:
        self.opts.show()
        self.opts.raise_()
        self.opts.activateWindow()

    # ====================================================================== helpers
    @staticmethod
    def _slider(lo: int, hi: int) -> QSlider:
        s = QSlider(Qt.Orientation.Horizontal)
        s.setRange(lo, hi)
        return s

    @staticmethod
    def _with_label(slider: QSlider, label: QLabel) -> QWidget:
        w = QWidget()
        h = QHBoxLayout(w)
        h.setContentsMargins(0, 0, 0, 0)
        label.setMinimumWidth(48)
        h.addWidget(slider, 1)
        h.addWidget(label)
        return w

    def _restore_size(self) -> None:
        screen = QGuiApplication.primaryScreen()
        avail = screen.availableGeometry() if screen else None
        w, h = 1120, 760
        saved = self.mgr.config.settings.window_size
        if len(saved) == 2 and saved[0] >= 600 and saved[1] >= 400:
            w, h = saved
        if avail:
            w, h = min(w, avail.width()), min(h, avail.height())
        self.resize(w, h)

    def _save_size(self) -> None:
        st = self.mgr.config.settings
        size = [self.width(), self.height()]
        if self.isVisible() and st.window_size != size:
            st.window_size = size
            self.mgr.config.save()

    def _flash(self, text: str) -> None:
        self.lbl_status.setText(text)
        QTimer.singleShot(3500, lambda: self.lbl_status.setText("") if self.lbl_status.text() == text else None)

    def _raise_self(self) -> None:
        # Une animation vient d'apparaître / de changer : le panneau se met à jour, et reste devant s'il est utilisé.
        self._sync_scale_widget()
        self._sync_ui()
        if self.isVisible() and self.isActiveWindow():
            self.mgr.set_overlays_topmost(False)
            self.raise_()

    def changeEvent(self, ev) -> None:
        super().changeEvent(ev)
        if ev.type() == QEvent.Type.ActivationChange:
            if self.isActiveWindow():
                # Panneau utilisé : les animations passent derrière lui le temps de s'en servir...
                self.mgr.set_overlays_topmost(False)
                self.raise_()
            else:
                # ... et reviennent au premier plan dès qu'on clique ailleurs (le panneau ne force rien).
                self.mgr.set_overlays_topmost(True)

    def showEvent(self, ev) -> None:
        super().showEvent(ev)
        self.raise_()

    def _on_load_failed(self) -> None:
        self._sync_ui()  # l'animation qui n'a pas pu être chargée est décochée
        self._err_timer.start()

    def _show_errors(self) -> None:
        if not self.mgr.errors:
            return
        msgs = list(self.mgr.errors)
        self.mgr.errors.clear()
        QMessageBox.warning(self, "AnimaClone", "Impossible de charger :\n\n" + "\n".join(msgs))

    # ====================================================================== galerie
    def _sections(self) -> list[tuple[str, list[Path]]]:
        root = scan(self.mgr.library)
        out: list[tuple[str, list[Path]]] = []
        if root.files:
            out.append(("Dossier animations", root.files))

        def walk(node, prefix: str) -> None:
            for sub in node.folders:
                name = f"{prefix} / {sub.name}" if prefix else sub.name
                if sub.files:
                    out.append((name, sub.files))
                walk(sub, name)

        walk(root, "")
        extra = [self.mgr.abs_path(c) for c in self.mgr.config.settings.items if not self.mgr.in_library(c)]
        if extra:
            out.append(("Fichiers ajoutés", extra))
        return out

    def _refresh(self, select: Path | None = None, clear_cache: bool = False) -> None:
        self.mgr.disable_missing()  # un GIF supprimé du disque disparaît aussi de l'écran
        if clear_cache:
            self.service.clear()
        keep = select or self._sel
        scroll = self.gallery.verticalScrollBar().value()
        empty = f"Aucune animation.\n\nMets des GIF dans le dossier :\n{self.mgr.library}\n\npuis clique sur « Actualiser », ou glisse des fichiers ici."
        self.gallery.populate(self._sections(), self.mgr.has_audio, empty)
        self.gallery.set_filter(self.search.text())
        if keep and self.gallery.has(keep):
            self.gallery.select(keep)
        else:
            self._sel = None
            self.gallery.clear_selection()
            self._load_settings_ui()
        self._sync_ui()
        QTimer.singleShot(0, lambda: self.gallery.verticalScrollBar().setValue(scroll))

    def _sync_ui(self) -> None:
        by_key = {norm(self.mgr.abs_path(c)): c for c in self.mgr.config.settings.items}
        self.gallery.refresh_states(lambda p: by_key.get(norm(p)))
        n = sum(1 for c in by_key.values() if c.enabled)
        self.lbl_count.setText(f"{n} animation{'s' if n > 1 else ''} affichée{'s' if n > 1 else ''}")
        cfg = by_key.get(norm(self._sel)) if self._sel else None
        on = bool(cfg and cfg.enabled)
        self.b_show.setChecked(on)
        self.b_show.setText("Masquer du bureau" if on else "Afficher sur le bureau")
        self.b_show.setEnabled(self._sel is not None)
        self.b_forget.setEnabled(cfg is not None)
        self.b_template.setEnabled(self._sel is not None)

    def _on_selected(self, path: str) -> None:
        self._sel = Path(path)
        self.mgr.set_selected(self.mgr.find(path))  # cadre orange sur le bureau (mode placement)
        self._load_settings_ui()
        self._set_pane()
        self._sync_ui()

    def _toggle_display(self, path: str) -> None:
        cfg = self.mgr.find(path)
        on = not (cfg and cfg.enabled)
        first_time = cfg is None or cfg.auto_scale  # jamais affichée jusqu'ici
        self.mgr.set_enabled(path, on)
        if on:
            self.gallery.select(path)  # on la sélectionne : ses réglages sont directement à droite
            if first_time:
                self._start_placement()  # on peut la placer tout de suite
        self._sync_ui()

    def _start_placement(self) -> None:
        if not self.cb_edit.isChecked():
            self.cb_edit.setChecked(True)
            self._flash("Mode placement activé : glisse l'animation où tu veux, molette = taille")

    def _select_cfg(self, cfg: AnimConfig) -> None:
        """Une animation du bureau vient d'être cliquée (ou molettée) : on la sélectionne dans le panneau."""
        path = self.mgr.abs_path(cfg)
        if (self._sel is not None and norm(self._sel) == norm(path)) or not self.gallery.has(path):
            return
        text = self.search.text().strip().lower()
        if text and text not in path.name.lower():
            self.search.clear()  # sinon sa carte serait cachée par le filtre
        self.gallery.select(path, scroll=True)

    def _toggle_sound(self, path: str) -> None:
        cfg = self.mgr.cfg_for(path, create=True)
        cfg.sound = not cfg.sound
        ov = self.mgr.overlays.get(id(cfg))
        if ov:
            ov.sync_audio()
        self.mgr.config.save()
        self._sync_ui()

    def _section_action(self, paths: list[str], on: bool) -> None:
        todo = [p for p in paths if bool((c := self.mgr.find(p)) and c.enabled) != on]
        if on and len(todo) > BULK_CONFIRM:
            r = QMessageBox.question(self, "AnimaClone", f"Afficher {len(todo)} animations d'un coup ? Cela peut ralentir le PC.")
            if r != QMessageBox.StandardButton.Yes:
                return
        for p in todo:
            self.mgr.set_enabled(p, on)
        self._sync_ui()

    def _hide_all(self) -> None:
        for cfg in list(self.mgr.config.settings.items):
            if cfg.enabled:
                self.mgr.set_enabled(self.mgr.abs_path(cfg), False)
        self._sync_ui()

    def _card_menu(self, path: str, pos) -> None:
        cfg = self.mgr.find(path)
        on = bool(cfg and cfg.enabled)
        m = QMenu(self)
        a_toggle = m.addAction("Masquer du bureau" if on else "Afficher sur le bureau")
        a_where = m.addAction("Ouvrir l'emplacement du fichier")
        m.addSeparator()
        a_forget = m.addAction("Oublier les réglages de cette animation")
        a_forget.setEnabled(cfg is not None)
        act = m.exec(pos)
        if act is a_toggle:
            self._toggle_display(path)
        elif act is a_where:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(Path(path).parent)))
        elif act is a_forget:
            self._forget(path)

    def _forget(self, path: str) -> None:
        cfg = self.mgr.find(path)
        if cfg:
            self.mgr.remove(cfg)
            self._refresh()

    def _add(self) -> None:
        exts = " ".join(f"*{e}" for e in sorted(SUPPORTED_EXT))
        files, _ = QFileDialog.getOpenFileNames(self, "Choisir des animations", "", f"Animations ({exts})")
        self._add_files(files)

    def _add_files(self, files: list[str]) -> None:
        last = None
        for f in files:
            self.mgr.set_enabled(f, True)
            last = Path(f)
        if last is not None:
            self._refresh(last)
            self._start_placement()  # image ajoutée : on peut la placer où on veut tout de suite

    def _open_folder(self) -> None:
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.mgr.library)))

    def dragEnterEvent(self, ev) -> None:
        if ev.mimeData().hasUrls():
            ev.acceptProposedAction()

    def dropEvent(self, ev) -> None:
        files = [u.toLocalFile() for u in ev.mimeData().urls() if u.isLocalFile()]
        self._add_files([f for f in files if Path(f).suffix.lower() in SUPPORTED_EXT])

    # ====================================================================== aperçu à droite
    def _set_pane(self) -> None:
        self._pane_timer.stop()
        self._pane_scaled = None
        self._pane_i = 0
        if self._sel is None:
            self.pane.clear()
            self.pane.setText("Clique sur une animation pour la régler")
            self.pane_title.setText("")
            self.pane_info.setText("")
            return
        key = norm(self._sel)
        self.pane_title.setText(self._sel.name)
        wh = self.service.sizes.get(key)
        self.pane_info.setText(f"{wh[0]}×{wh[1]} px · aperçu des 3 premières secondes" if wh and wh[0] else "Chargement de l'aperçu…")
        clip = self.service.clips.get(key)
        if clip:
            frames, delays = clip
            size = self.pane.size()
            scaled = [f.scaled(size, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation) for f in frames]
            self._pane_scaled = (scaled, delays)
            self._tick_pane()
        else:
            th = self.service.thumbs.get(key)
            if th is not None:
                self.pane.setPixmap(th.scaled(self.pane.size(), Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation))
            else:
                self.pane.clear()
                self.pane.setText("…")
            self.service.request(self._sel, "thumb")
            self.service.request(self._sel, "clip")

    def _tick_pane(self) -> None:
        if not self._pane_scaled:
            return
        frames, delays = self._pane_scaled
        self.pane.setPixmap(frames[self._pane_i])
        if len(frames) > 1:
            self._pane_timer.start(delays[self._pane_i])
            self._pane_i = (self._pane_i + 1) % len(frames)

    def _on_preview_ready(self, key: str, kind: str) -> None:
        if self._sel is None or key != norm(self._sel):
            return
        if kind == "clip" or self._pane_scaled is None:
            self._set_pane()
        if self.mgr.find(self._sel) is None and not self._scale_user:
            self._sync_scale_widget()  # la taille d'origine est connue : on montre la taille de départ prévue

    # ====================================================================== réglages
    def _view_cfg(self) -> AnimConfig | None:
        if self._sel is None:
            return None
        return self.mgr.find(self._sel) or self.mgr.make_cfg(self._sel)

    def _shown_scale(self, cfg: AnimConfig) -> float:
        """Taille à afficher : celle du cfg, ou (animation jamais réglée) la taille de départ prévue."""
        if cfg.auto_scale and self._sel is not None:
            wh = self.service.sizes.get(norm(self._sel))
            if wh and wh[0]:
                return auto_scale(wh[0], wh[1], *self.mgr.screen_area())
        return cfg.scale

    def _load_settings_ui(self) -> None:
        cfg = self._view_cfg()
        self.group.setEnabled(cfg is not None)
        self._scale_user = False
        if cfg is None:
            self.group.setTitle("Réglages")
            return
        self.group.setTitle(f"Réglages : {self._sel.name}")
        self._loading = True
        self.opacity.setValue(round(cfg.opacity * 100))
        self.fps.setValue(cfg.fps_cap)
        self.cb_through.setChecked(cfg.click_through)
        self.cb_top.setChecked(cfg.on_top)
        self.cb_hide.setChecked(cfg.intelli_hide)
        self.cb_flip.setChecked(cfg.flip)
        self.lbl_opacity.setText(f"{self.opacity.value()} %")
        is_video = self._sel.suffix.lower() in VIDEO_EXT
        self.b_key.setEnabled(is_video)
        self.b_key_clear.setEnabled(is_video)
        self._loading = False
        self._sync_scale_widget()

    def _sync_scale_widget(self) -> None:
        cfg = self._view_cfg()
        if cfg is None:
            return
        self._loading = True
        self.scale.setValue(round(self._shown_scale(cfg) * 100))
        self.lbl_scale.setText(f"{self.scale.value()} %")
        self._loading = False

    def _on_overlay_scaled(self, cfg: AnimConfig) -> None:
        """La molette vient de changer la taille d'une animation sur le bureau : elle est sélectionnée et le curseur suit."""
        self._select_cfg(cfg)
        if self._sel is not None and self.mgr.find(self._sel) is cfg:
            self._sync_scale_widget()

    def _on_scale_changed(self, _v: int) -> None:
        if self._loading:
            return
        self._scale_user = True
        self._push()

    def _push(self) -> None:
        if self._loading or self._sel is None:
            return
        cfg = self.mgr.cfg_for(self._sel, create=True)  # créée au premier réglage : on peut régler sans afficher
        cfg.opacity = self.opacity.value() / 100
        cfg.fps_cap = self.fps.value()
        cfg.click_through = self.cb_through.isChecked()
        cfg.on_top = self.cb_top.isChecked()
        cfg.intelli_hide = self.cb_hide.isChecked()
        cfg.flip = self.cb_flip.isChecked()
        if self._scale_user or not cfg.auto_scale:
            cfg.scale = self.scale.value() / 100
            cfg.auto_scale = False
        self.lbl_scale.setText(f"{self.scale.value()} %")
        self.lbl_opacity.setText(f"{self.opacity.value()} %")
        self._apply_cfg = cfg
        self._apply_timer.start()
        self._sync_ui()

    def _flush_apply(self) -> None:
        cfg, self._apply_cfg = self._apply_cfg, None
        if cfg is not None and any(c is cfg for c in self.mgr.config.settings.items):
            self.mgr.apply(cfg)

    def _pick_key(self) -> None:
        cfg = self.mgr.find(self._sel) if self._sel else None
        if not cfg:
            return
        col = QColorDialog.getColor(QColor(cfg.key_color or "#00ff00"), self, "Couleur à rendre transparente")
        if col.isValid():
            cfg.key_color = col.name()
            self.mgr.apply(cfg, reload_clip=True)

    def _clear_key(self) -> None:
        cfg = self.mgr.find(self._sel) if self._sel else None
        if cfg and cfg.key_color:
            cfg.key_color = ""
            self.mgr.apply(cfg, reload_clip=True)

    # ====================================================================== réglages par défaut
    def _template_values(self, with_scale: bool) -> dict:
        d = {
            "opacity": self.opacity.value() / 100,
            "fps_cap": self.fps.value(),
            "flip": self.cb_flip.isChecked(),
            "click_through": self.cb_through.isChecked(),
            "on_top": self.cb_top.isChecked(),
            "intelli_hide": self.cb_hide.isChecked(),
        }
        if with_scale:
            d["scale"] = self.scale.value() / 100
        return d

    def _save_template(self) -> None:
        with_scale = self.act_scale.isChecked()
        self.mgr.set_template(self._template_values(with_scale), with_scale)
        self._flash("Réglages par défaut enregistrés pour les nouvelles animations")

    def _apply_all(self) -> None:
        r = QMessageBox.question(
            self, "AnimaClone",
            "Appliquer ces réglages (opacité, vitesse, clics, premier plan, disparition au survol, miroir) "
            "à toutes les animations ? La taille et la position de chacune ne changent pas.",
        )
        if r == QMessageBox.StandardButton.Yes:
            self.mgr.apply_to_all(self._template_values(False))
            self._flash("Réglages appliqués à toutes les animations")

    def _reset_template(self) -> None:
        self.mgr.clear_template()
        self.act_scale.setChecked(False)
        self._flash("Les nouvelles animations reprennent les réglages d'origine")

    # ====================================================================== options générales
    def _set_volume(self, v: int) -> None:
        self.lbl_vol.setText(f"{v} %")
        self.mgr.set_volume(v)

    def _set_snap(self, on: bool) -> None:
        self.mgr.config.settings.snap_edges = on
        self.mgr.config.save()

    def _set_fs(self, on: bool) -> None:
        self.mgr.config.settings.pause_on_fullscreen = on
        self.mgr.config.save()

    def _set_auto(self, on: bool) -> None:
        self.mgr.config.settings.autostart = on
        self.mgr.config.save()
        try:
            winutils.set_autostart(on)
        except OSError as e:
            QMessageBox.warning(self, "AnimaClone", f"Démarrage automatique impossible : {e}")

    def hideEvent(self, ev) -> None:
        super().hideEvent(ev)
        # Panneau fermé / minimisé : les animations reviennent au premier plan (l'événement
        # « activation perdue » n'est pas toujours envoyé quand la fenêtre se cache).
        self.mgr.set_overlays_topmost(True)

    def closeEvent(self, ev) -> None:
        self._save_size()
        self.cb_edit.setChecked(False)  # on ne laisse pas le mode placement actif
        ev.ignore()
        self.hide()  # reste dans la barre des tâches
        self.mgr.set_overlays_topmost(True)

    def shutdown(self) -> None:
        self.service.shutdown()
