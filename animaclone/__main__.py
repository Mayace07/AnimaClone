"""Point d'entrée : python -m animaclone [--background] [fichiers...]"""

from __future__ import annotations

import sys

from PySide6.QtWidgets import QApplication

from .config import Config
from .manager import Manager, build_tray
from .panel import ControlPanel
from .single_instance import SingleInstance


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    background = "--background" in argv
    files = [a for a in argv if not a.startswith("--")]

    app = QApplication(sys.argv[:1])
    app.setQuitOnLastWindowClosed(False)  # l'appli vit dans la barre des tâches
    app.setApplicationName("AnimaClone")

    # Une seule instance à la fois : on remplace l'ancienne (ou on la ramène devant) AVANT de charger la config.
    guard = SingleInstance()
    if not guard.acquire():
        return 0

    mgr = Manager(Config())
    for f in files:
        mgr.set_enabled(f, True)
    panel = ControlPanel(mgr)
    tray = build_tray(app, mgr, panel)  # noqa: F841 (garde une référence)
    guard.quit_requested.connect(app.quit)
    guard.show_requested.connect(lambda: (panel.show(), panel.raise_(), panel.activateWindow()))

    if not background:
        panel.show()
    code = app.exec()
    panel.shutdown()
    mgr.shutdown()
    return code


if __name__ == "__main__":
    raise SystemExit(main())
