"""Descubrimiento de Steam y carpetas de usuario en Windows."""

import glob
import os
import sys

import vdf


def steam_root():
    env = os.environ.get("PCSAVES_STEAM_ROOT")
    if env:
        return env
    if sys.platform == "win32":
        import winreg
        for hive, key, name in (
            (winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam", "SteamPath"),
            (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Valve\Steam", "InstallPath"),
        ):
            try:
                with winreg.OpenKey(hive, key) as k:
                    return os.path.normpath(winreg.QueryValueEx(k, name)[0])
            except OSError:
                continue
    default = r"C:\Program Files (x86)\Steam"
    return default if os.path.isdir(default) else None


def library_folders(root):
    libs = [root]
    path = os.path.join(root, "steamapps", "libraryfolders.vdf")
    try:
        data = vdf.get_ci(vdf.load(path), "libraryfolders", {})
    except OSError:
        return libs
    for v in data.values():
        p = vdf.get_ci(v, "path") if isinstance(v, dict) else v
        if p and os.path.isdir(p) and os.path.normcase(os.path.normpath(p)) not in (
            os.path.normcase(os.path.normpath(x)) for x in libs
        ):
            libs.append(os.path.normpath(p))
    return libs


def installed_games(root):
    """{appid: {name, installdir(abs), library}}"""
    games = {}
    for lib in library_folders(root):
        for acf in glob.glob(os.path.join(lib, "steamapps", "appmanifest_*.acf")):
            try:
                st = vdf.get_ci(vdf.load(acf), "AppState", {})
            except OSError:
                continue
            appid = vdf.get_ci(st, "appid")
            if not appid:
                continue
            games[str(appid)] = {
                "name": vdf.get_ci(st, "name", appid),
                "installdir": os.path.join(lib, "steamapps", "common", vdf.get_ci(st, "installdir", "")),
                "library": lib,
            }
    return games


def steam_user_ids(root):
    """IDs de cuenta (Steam3) presentes en userdata/."""
    out = []
    for d in glob.glob(os.path.join(root, "userdata", "*")):
        name = os.path.basename(d)
        if name.isdigit() and name != "0":
            out.append(name)
    return out


def _known_folder(guid):
    if sys.platform != "win32":
        return None
    import ctypes
    from ctypes import wintypes
    import uuid

    class GUID(ctypes.Structure):
        _fields_ = [("Data1", wintypes.DWORD), ("Data2", wintypes.WORD),
                    ("Data3", wintypes.WORD), ("Data4", ctypes.c_ubyte * 8)]

    u = uuid.UUID(guid)
    g = GUID(u.fields[0], u.fields[1], u.fields[2],
             (ctypes.c_ubyte * 8)(*u.bytes[8:]))
    p = ctypes.c_wchar_p()
    if ctypes.windll.shell32.SHGetKnownFolderPath(ctypes.byref(g), 0, None, ctypes.byref(p)) != 0:
        return None
    try:
        return p.value
    finally:
        ctypes.windll.ole32.CoTaskMemFree(p)


def user_folders():
    """Valores reales de los marcadores de carpeta de Windows (respeta OneDrive)."""
    home = os.environ.get("USERPROFILE") or os.path.expanduser("~")
    docs = _known_folder("FDD39AD0-238F-46AF-ADB4-6C85480369C7") or os.path.join(home, "Documents")
    saved = _known_folder("4C5C32FF-BB9D-43B0-B5B4-2D72E54EAAA4") or os.path.join(home, "Saved Games")
    return {
        "home": home,
        "winAppData": os.environ.get("APPDATA") or os.path.join(home, "AppData", "Roaming"),
        "winLocalAppData": os.environ.get("LOCALAPPDATA") or os.path.join(home, "AppData", "Local"),
        "winLocalAppDataLow": os.path.join(home, "AppData", "LocalLow"),
        "winDocuments": docs,
        "winSavedGames": saved,
        "winPublic": os.environ.get("PUBLIC") or r"C:\Users\Public",
        "winProgramData": os.environ.get("PROGRAMDATA") or r"C:\ProgramData",
        "winDir": os.environ.get("WINDIR") or r"C:\Windows",
        "osUserName": os.environ.get("USERNAME") or os.path.basename(home),
    }


def shortcut_games(root):
    """Accesos directos de juegos no-Steam de todas las cuentas: {appid: {...}}."""
    games = {}
    for uid in steam_user_ids(root):
        for sc in vdf.read_shortcuts(os.path.join(root, "userdata", uid, "config", "shortcuts.vdf")):
            games[sc["appid"]] = {
                "name": sc["name"],
                "installdir": os.path.normpath(sc["startdir"]) if sc["startdir"] else "",
                "library": None,
                "shortcut": True,
                "uid": uid,
                "exe": sc["exe"],
            }
    return games


def grid_image(root, appid):
    """Imagen personalizada que Steam guarda para un juego (p. ej. accesos directos)."""
    for uid in steam_user_ids(root):
        base = os.path.join(root, "userdata", uid, "config", "grid", str(appid))
        for suffix in ("", "_hero", "p"):
            for ext in (".png", ".jpg", ".jpeg", ".webp"):
                if os.path.isfile(base + suffix + ext):
                    return base + suffix + ext
    return None
