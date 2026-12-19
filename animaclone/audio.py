"""Lecture du son d'une animation (QtMultimedia). Sans effet si QtMultimedia est absent."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QObject, QUrl

try:
    from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer

    HAVE_AUDIO = True
except ImportError:  # pragma: no cover
    HAVE_AUDIO = False


class AudioPlayer(QObject):
    def __init__(self, path: Path, loop: bool, parent: QObject | None = None):
        super().__init__(parent)
        self._out = QAudioOutput(self)
        self._player = QMediaPlayer(self)
        self._player.setAudioOutput(self._out)
        if loop:
            self._player.setLoops(QMediaPlayer.Loops.Infinite)
        self._player.setSource(QUrl.fromLocalFile(str(path)))

    def set_volume(self, v: float) -> None:
        self._out.setVolume(max(0.0, min(1.0, v)))

    def play(self) -> None:
        if self._player.playbackState() != QMediaPlayer.PlaybackState.PlayingState:
            self._player.play()

    def pause(self) -> None:
        self._player.pause()

    def restart(self) -> None:
        self._player.setPosition(0)
        self._player.play()

    def shutdown(self) -> None:
        self._player.stop()
        self._player.setSource(QUrl())
