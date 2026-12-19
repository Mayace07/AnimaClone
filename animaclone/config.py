"""Configuration persistante (JSON) : une entrée par animation posée sur le bureau."""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path


def config_dir() -> Path:
    base = os.environ.get("APPDATA") or str(Path.home() / ".config")
    p = Path(base) / "AnimaClone"
    p.mkdir(parents=True, exist_ok=True)
    return p


# Réglages mémorisables comme « modèle » pour les nouvelles animations (la position n'en fait pas partie).
TEMPLATE_KEYS = ("opacity", "fps_cap", "flip", "click_through", "on_top", "intelli_hide")


@dataclass
class AnimConfig:
    # Chemin relatif au dossier « animations » si le fichier y est, absolu sinon.
    path: str
    x: int = 100
    y: int = 100
    scale: float = 1.0
    opacity: float = 1.0
    fps_cap: int = 0            # 0 = vitesse native de l'animation
    flip: bool = False          # miroir horizontal
    click_through: bool = True  # les clics passent à travers
    intelli_hide: bool = True   # disparaît quand la souris est dessus
    sound: bool = False         # joue le son de l'animation (si elle en a un)
    on_top: bool = True         # au-dessus des autres fenêtres (sinon : parmi les fenêtres normales)
    key_color: str = ""         # "#RRGGBB" : couleur rendue transparente (vidéos sans alpha)
    enabled: bool = True
    auto_scale: bool = False    # fraîchement ajoutée : la taille est ajustée à l'écran au 1er chargement


@dataclass
class Settings:
    pause_on_fullscreen: bool = True
    snap_edges: bool = True     # mode placement : aimante aux bords de l'écran
    sound_enabled: bool = True   # interrupteur général du son (activé : on choisit le son animation par animation)
    sound_default_applied: bool = True  # migration : l'ancien défaut (désactivé) est passé à « activé » une seule fois
    volume: int = 50             # 0-100
    autostart: bool = False
    template: dict = field(default_factory=dict)   # réglages appliqués aux nouvelles animations
    template_with_scale: bool = False              # le modèle impose aussi la taille (sinon : taille auto)
    window_size: list = field(default_factory=list)  # [largeur, hauteur] du panneau
    items: list[AnimConfig] = field(default_factory=list)


class Config:
    def __init__(self, path: Path | None = None):
        self.path = path or (config_dir() / "config.json")
        self.settings = Settings()
        self.load()

    def load(self) -> None:
        if not self.path.exists():
            return
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return
        known = {f.name for f in fields(AnimConfig)}
        items = []
        for d in raw.get("items", []):
            if "path" in d:
                items.append(AnimConfig(**{k: v for k, v in d.items() if k in known}))
        self.settings = Settings(
            pause_on_fullscreen=raw.get("pause_on_fullscreen", True),
            snap_edges=raw.get("snap_edges", True),
            # Une ancienne config avait le son général coupé par défaut : on l'active une fois (migration).
            sound_enabled=raw.get("sound_enabled", True) if raw.get("sound_default_applied", False) else True,
            sound_default_applied=True,
            volume=int(raw.get("volume", 50)),
            autostart=raw.get("autostart", False),
            template={k: v for k, v in dict(raw.get("template") or {}).items() if k in TEMPLATE_KEYS + ("scale",)},
            template_with_scale=bool(raw.get("template_with_scale", False)),
            window_size=[int(v) for v in (raw.get("window_size") or [])][:2],
            items=items,
        )

    def save(self) -> None:
        try:
            self.path.write_text(
                json.dumps(asdict(self.settings), indent=2, ensure_ascii=False),
                encoding="utf-8",
            )
        except OSError:
            pass
