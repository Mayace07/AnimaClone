"""Petites fonctions propres à Windows (sans effet ailleurs)."""

from __future__ import annotations

import sys

IS_WINDOWS = sys.platform == "win32"

# SHQUERYUSERNOTIFICATIONSTATE
_BUSY, _D3D_FULLSCREEN, _PRESENTATION = 2, 3, 4


def fullscreen_app_running() -> bool:
    """True si une appli/jeu plein écran (ou une présentation) est au premier plan."""
    if not IS_WINDOWS:
        return False
    try:
        import ctypes

        state = ctypes.c_int(0)
        if ctypes.windll.shell32.SHQueryUserNotificationState(ctypes.byref(state)) != 0:
            return False
        return state.value in (_BUSY, _D3D_FULLSCREEN, _PRESENTATION)
    except Exception:
        return False


_RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
_RUN_NAME = "AnimaClone"


def set_autostart(enabled: bool) -> None:
    if not IS_WINDOWS:
        return
    import winreg

    if getattr(sys, "frozen", False):  # version .exe (PyInstaller)
        cmd = f'"{sys.executable}" --background'
    else:
        exe = sys.executable.replace("python.exe", "pythonw.exe")
        cmd = f'"{exe}" -m animaclone --background'
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
        if enabled:
            winreg.SetValueEx(k, _RUN_NAME, 0, winreg.REG_SZ, cmd)
        else:
            try:
                winreg.DeleteValue(k, _RUN_NAME)
            except FileNotFoundError:
                pass


def set_topmost(hwnd: int, on: bool) -> None:
    """Met une fenêtre au-dessus de toutes les autres (ou la remet normale), sans la recréer."""
    if not IS_WINDOWS or not hwnd:
        return
    try:
        import ctypes

        HWND_TOPMOST, HWND_NOTOPMOST = -1, -2
        SWP_NOSIZE, SWP_NOMOVE, SWP_NOACTIVATE = 0x0001, 0x0002, 0x0010
        user32 = ctypes.windll.user32
        user32.SetWindowPos.argtypes = [ctypes.c_void_p, ctypes.c_void_p] + [ctypes.c_int] * 4 + [ctypes.c_uint]
        user32.SetWindowPos(
            ctypes.c_void_p(hwnd),
            ctypes.c_void_p(HWND_TOPMOST if on else HWND_NOTOPMOST),
            0, 0, 0, 0,
            SWP_NOSIZE | SWP_NOMOVE | SWP_NOACTIVATE,
        )
    except Exception:
        pass


def window_hidden(hwnd: int) -> bool:
    """True si Windows a masqué ou minimisé la fenêtre (ex. Win+D) sans que Qt l'ait demandé."""
    if not IS_WINDOWS or not hwnd:
        return False
    try:
        import ctypes

        user32 = ctypes.windll.user32
        return not user32.IsWindowVisible(ctypes.c_void_p(hwnd)) or bool(user32.IsIconic(ctypes.c_void_p(hwnd)))
    except Exception:
        return False


def show_no_activate(hwnd: int) -> None:
    """Réaffiche une fenêtre masquée / minimisée sans lui donner le focus (si possible)."""
    if not IS_WINDOWS or not hwnd:
        return
    try:
        import ctypes

        user32 = ctypes.windll.user32
        h = ctypes.c_void_p(hwnd)
        user32.ShowWindow(h, 4)           # SW_SHOWNOACTIVATE
        if user32.IsIconic(h):
            user32.ShowWindow(h, 9)       # SW_RESTORE (peut prendre le focus, mais seulement en dernier recours)
    except Exception:
        pass
