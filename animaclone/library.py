"""Dossier « animations » : une bibliothèque que l'on remplit avec des dossiers / sous-dossiers.

Le dossier est à côté de l'exécutable (version PyInstaller) ou à la racine du projet (python -m animaclone).
"""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass, field
from pathlib import Path

from .loader import SUPPORTED_EXT, VIDEO_EXT

MAX_DEPTH = 8
AUDIO_EXT = (".mp3", ".wav", ".ogg", ".flac", ".m4a", ".aac", ".opus")


def audio_source(p: Path) -> tuple[Path, str] | None:
    """Son d'une animation : (fichier, "video" | "sidecar") ou None.

    Un GIF / APNG / WebP ne contient pas de son : on cherche un fichier audio du même nom
    à côté (mon.gif + mon.mp3). Une vidéo utilise sa propre piste audio.
    """
    if p.suffix.lower() in VIDEO_EXT:
        return p, "video"
    for ext in AUDIO_EXT:
        for e in (ext, ext.upper()):
            c = p.with_suffix(e)
            if c.is_file():
                return c, "sidecar"
    return None


def app_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def library_dir() -> Path:
    p = app_dir() / "animations"
    try:
        p.mkdir(exist_ok=True)
    except OSError:
        pass
    return p


@dataclass
class Node:
    name: str
    path: Path
    folders: list["Node"] = field(default_factory=list)
    files: list[Path] = field(default_factory=list)

    def is_empty(self) -> bool:
        return not self.files and not self.folders


def scan(root: Path, _depth: int = 0) -> Node:
    """Arborescence des fichiers pris en charge. Les dossiers sans animation sont ignorés."""
    node = Node(root.name, root)
    if _depth > MAX_DEPTH:
        return node
    try:
        entries = sorted(os.scandir(root), key=lambda e: e.name.lower())
    except OSError:
        return node
    for e in entries:
        if e.name.startswith(".") or e.name == "__pycache__":
            continue
        p = Path(e.path)
        try:
            if e.is_dir():
                sub = scan(p, _depth + 1)
                if not sub.is_empty():
                    node.folders.append(sub)
            elif p.suffix.lower() in SUPPORTED_EXT:
                node.files.append(p)
        except OSError:
            continue
    return node


def norm(p: str | Path) -> str:
    """Clé de comparaison de chemins (insensible à la casse sous Windows)."""
    return os.path.normcase(os.path.normpath(str(p)))
