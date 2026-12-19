"""Instance unique : relancer AnimaClone ne doit pas empiler une 2e copie (et donc les GIF) sur la 1re.

Fonctionnement : chaque instance ouvre un petit serveur local (tube nommé sous Windows).
Au démarrage, une nouvelle instance regarde si ce serveur répond :
  - REPLACE_OLD = True  : elle demande à l'ancienne de quitter, attend qu'elle ait disparu, puis prend sa place ;
  - REPLACE_OLD = False : elle demande à l'ancienne d'afficher son panneau, puis s'arrête.
"""

from __future__ import annotations

from PySide6.QtCore import QObject, QThread, Signal
from PySide6.QtNetwork import QLocalServer, QLocalSocket

SERVER_NAME = "AnimaClone-single-instance-v1"

# True  : relancer l'exe ferme l'ancienne instance et la remplace (pratique après une recompilation).
# False : relancer l'exe ramène simplement le panneau de l'instance déjà ouverte.
REPLACE_OLD = True


def _send(message: bytes, wait_exit_ms: int = 5000) -> bool:
    """Envoie un message à l'instance en cours. False s'il n'y en a pas.

    Avec « quit », l'ancienne instance ne ferme pas la connexion : elle disparaît avec son processus,
    donc waitForDisconnected() ne rend la main que quand elle est vraiment partie (pas de chevauchement).
    """
    sock = QLocalSocket()
    sock.connectToServer(SERVER_NAME)
    if not sock.waitForConnected(500):
        return False
    sock.write(message)
    sock.flush()
    sock.waitForBytesWritten(1000)
    sock.waitForDisconnected(wait_exit_ms)
    return True


class SingleInstance(QObject):
    quit_requested = Signal()   # une nouvelle instance nous remplace
    show_requested = Signal()   # une nouvelle instance demande à voir notre panneau

    def __init__(self) -> None:
        super().__init__()
        self._server = QLocalServer(self)
        self._server.newConnection.connect(self._on_connection)

    def acquire(self) -> bool:
        """True : on est l'instance unique, on peut démarrer. False : une instance existante a pris le relais."""
        reached = _send(b"quit" if REPLACE_OLD else b"show")
        if reached and not REPLACE_OLD:
            return False
        if not reached:
            QLocalServer.removeServer(SERVER_NAME)  # reste éventuel d'un plantage (utile hors Windows)
        for _ in range(50):  # l'ancienne instance libère le nom juste avant de quitter
            if self._server.listen(SERVER_NAME):
                return True
            QThread.msleep(100)
        return True  # impossible d'écouter : on démarre quand même plutôt que de ne rien lancer

    # ------------------------------------------------------------ côté instance déjà ouverte
    def _on_connection(self) -> None:
        while self._server.hasPendingConnections():
            sock = self._server.nextPendingConnection()
            sock.readyRead.connect(lambda s=sock: self._on_ready(s))
            if sock.bytesAvailable():
                self._on_ready(sock)

    def _on_ready(self, sock: QLocalSocket) -> None:
        msg = bytes(sock.readAll()).strip()
        if msg == b"quit":
            self._server.close()  # libère le nom tout de suite pour le successeur
            self.quit_requested.emit()
        elif msg == b"show":
            self.show_requested.emit()
            sock.disconnectFromServer()
