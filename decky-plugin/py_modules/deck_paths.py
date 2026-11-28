"""Traduce las rutas portables (token + ruta relativa) a rutas de SteamOS.

Los juegos de Windows corren con Proton, cuyo prefijo imita un disco C:
  <libreria>/steamapps/compatdata/<appid>/pfx/drive_c/users/steamuser/...
"""

import fnmatch
import glob
import json
import re
import os
import shutil
import time
import zipfile

import vdf

STEAMID64_BASE = 76561197960265728
SKIP_APPIDS = {"228980", "1070560", "1391110", "1628350", "1493710", "1826330", "2180100"}

_PREFIX_SUBDIRS = {
    "home": "",
    "winAppData": "AppData/Roaming",
    "winLocalAppData": "AppData/Local",
    "winLocalAppDataLow": "AppData/LocalLow",
    "winDocuments": "Documents",
    "winSavedGames": "Saved Games",
}
_DRIVE_C_SUBDIRS = {
    "winPublic": "users/Public",
    "winProgramData": "ProgramData",
    "winDir": "windows",
}


class TransferError(Exception):
    pass


def norm_name(name):
    """Nombre normalizado para emparejar juegos del PC y de la Deck."""
    return re.sub(r"[\W_]+", "", (name or "").lower().replace("™", "").replace("®", ""))


def sha256_file(path):
    import hashlib
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            chunk = f.read(1 << 20)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


# ------------------------------------------------------------------ Steam ---

def steam_root(home):
    for p in (os.path.join(home, ".local", "share", "Steam"), os.path.join(home, ".steam", "steam")):
        if os.path.isdir(os.path.join(p, "steamapps")):
            return os.path.realpath(p)
    raise TransferError("No se encontro la instalacion de Steam")


def library_folders(root):
    libs = [root]
    try:
        data = vdf.get_ci(vdf.load(os.path.join(root, "steamapps", "libraryfolders.vdf")), "libraryfolders", {})
    except OSError:
        return libs
    for v in data.values():
        p = vdf.get_ci(v, "path") if isinstance(v, dict) else v
        if p and os.path.isdir(p) and os.path.realpath(p) not in map(os.path.realpath, libs):
            libs.append(p)
    return libs


def shortcut_games(root):
    """Accesos directos de juegos no-Steam de la cuenta de la Deck."""
    uid = deck_user_id(root)
    uids = [uid] if uid else [d for d in os.listdir(os.path.join(root, "userdata")) if d.isdigit()] \
        if os.path.isdir(os.path.join(root, "userdata")) else []
    games = {}
    for u in uids:
        for sc in vdf.read_shortcuts(os.path.join(root, "userdata", u, "config", "shortcuts.vdf")):
            games[sc["appid"]] = {"name": sc["name"], "library": root, "installdir": sc["startdir"],
                                  "shortcut": True, "exe": sc["exe"]}
    return games


def installed_games(root, include_shortcuts=True):
    games = {}
    if include_shortcuts:
        for k, v in shortcut_games(root).items():
            games[k] = v
    for lib in library_folders(root):
        for acf in glob.glob(os.path.join(lib, "steamapps", "appmanifest_*.acf")):
            try:
                st = vdf.get_ci(vdf.load(acf), "AppState", {})
            except OSError:
                continue
            appid = str(vdf.get_ci(st, "appid", ""))
            name = vdf.get_ci(st, "name", appid)
            if not appid or appid in SKIP_APPIDS or name.startswith(("Proton", "Steam Linux Runtime")):
                continue
            games[appid] = {
                "name": name,
                "library": lib,
                "installdir": os.path.join(lib, "steamapps", "common", vdf.get_ci(st, "installdir", "")),
            }
    return games


def deck_user_id(root):
    try:
        users = vdf.get_ci(vdf.load(os.path.join(root, "config", "loginusers.vdf")), "users", {})
        for sid, info in users.items():
            if vdf.get_ci(info, "MostRecent") == "1" and sid.isdigit():
                return str(int(sid) - STEAMID64_BASE)
    except OSError:
        pass
    ids = [d for d in os.listdir(os.path.join(root, "userdata")) if d.isdigit() and d != "0"] \
        if os.path.isdir(os.path.join(root, "userdata")) else []
    return ids[0] if len(ids) == 1 else None


def find_prefix(root, appid):
    """Carpeta drive_c del prefijo de Proton del juego, o None."""
    for lib in library_folders(root):
        drive_c = os.path.join(lib, "steamapps", "compatdata", str(appid), "pfx", "drive_c")
        if os.path.isdir(os.path.join(drive_c, "users", "steamuser")):
            return drive_c
    return None


# ------------------------------------------------------------ Mapeo -------

def _ci_join(base, rel):
    """Une rutas reutilizando carpetas existentes aunque difiera la capitalizacion
    (Windows/Wine no distingue mayusculas, Linux si)."""
    cur = base
    for part in [p for p in rel.replace("\\", "/").split("/") if p]:
        if part in (".", ".."):
            raise TransferError(f"Ruta no permitida: {rel}")
        cand = os.path.join(cur, part)
        if not os.path.exists(cand) and os.path.isdir(cur):
            low = part.lower()
            for name in os.listdir(cur):
                if name.lower() == low:
                    cand = os.path.join(cur, name)
                    break
        cur = cand
    return cur


class Context:
    def __init__(self, home, appid):
        self.appid = str(appid)
        self.root = steam_root(home)
        self.games = installed_games(self.root)
        game = self.games.get(self.appid)
        self.shortcut = bool(game and game.get("shortcut"))
        self.base = game["installdir"] if game and game["installdir"] and os.path.isdir(game["installdir"]) else None
        self.drive_c = find_prefix(self.root, self.appid)
        self.uid = deck_user_id(self.root)

    def root_for(self, token):
        if token in _PREFIX_SUBDIRS or token in _DRIVE_C_SUBDIRS:
            if not self.drive_c:
                raise TransferError(
                    "El juego no tiene prefijo de Proton en la Deck. Abrelo una vez en la Deck "
                    "(si es nativo de Linux, fuerza Proton en Propiedades > Compatibilidad)."
                )
            if token in _PREFIX_SUBDIRS:
                return _ci_join(os.path.join(self.drive_c, "users", "steamuser"), _PREFIX_SUBDIRS[token])
            return _ci_join(self.drive_c, _DRIVE_C_SUBDIRS[token])
        if token == "base":
            if not self.base:
                raise TransferError("El juego no esta instalado en la Deck")
            return self.base
        if token == "root":
            return self.root
        if token == "steamUserdata":
            if not self.uid:
                raise TransferError("No se pudo determinar la cuenta de Steam de la Deck")
            return os.path.join(self.root, "userdata", self.uid)
        raise TransferError(f"Ubicacion desconocida: {token}")

    def target(self, token, rel):
        base = self.root_for(token)
        path = _ci_join(base, rel)
        if os.path.commonpath([os.path.realpath(base), os.path.realpath(path)]) != os.path.realpath(base):
            raise TransferError(f"Ruta fuera de su carpeta: {rel}")
        return path


def plan(ctx, files):
    """[(entry, destino)] y conflictos (destinos que ya existen)."""
    out = [(f, ctx.target(f["token"], f["rel"])) for f in files]
    return out, [d for _, d in out if os.path.exists(d)]


# ------------------------------------------------- Aplicar / respaldar ----

def apply_archive(ctx, zip_path, backup_dir, expected_appid=None):
    with zipfile.ZipFile(zip_path) as z:
        meta = json.loads(z.read("manifest.json"))
        if str(meta.get("appid")) != str(expected_appid or ctx.appid):
            raise TransferError("El paquete recibido es de otro juego")
        pairs, conflicts = plan(ctx, meta["entries"])

        os.makedirs(backup_dir, exist_ok=True)
        stamp = time.strftime("%Y%m%d-%H%M%S")
        backup_path = os.path.join(backup_dir, f"{stamp}.zip")
        n = 1
        while os.path.exists(backup_path):
            n += 1
            backup_path = os.path.join(backup_dir, f"{stamp}-{n}.zip")
        created = [d for _, d in pairs if not os.path.exists(d)]
        with zipfile.ZipFile(backup_path, "w", zipfile.ZIP_DEFLATED) as bz:
            overwritten = []
            for i, d in enumerate(conflicts):
                bz.write(d, f"data/{i}")
                overwritten.append({"arc": f"data/{i}", "path": d, "mtime": os.path.getmtime(d)})
            bz.writestr("backup.json", json.dumps({
                "appid": ctx.appid, "name": meta.get("name"), "created": time.time(),
                "overwritten": overwritten, "createdFiles": created,
            }, ensure_ascii=False, indent=1))

        written = 0
        for entry, dest in pairs:
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            tmp = dest + ".pcsaves-tmp"
            with z.open(entry["arc"]) as src, open(tmp, "wb") as dst:
                shutil.copyfileobj(src, dst)
            os.replace(tmp, dest)
            if entry.get("mtime"):
                os.utime(dest, (entry["mtime"], entry["mtime"]))
            written += 1
    # Verificar que lo escrito es identico a lo que envio el PC
    bad = [e["rel"] for e, d in pairs if e.get("sha256") and sha256_file(d) != e["sha256"]]
    checked = sum(1 for e, _ in pairs if e.get("sha256"))
    return {"written": written, "overwritten": len(conflicts), "backup": os.path.basename(backup_path),
            "name": meta.get("name"), "verified": checked - len(bad), "verifyFailed": bad[:10]}


def list_backups(backup_dir):
    if not os.path.isdir(backup_dir):
        return []
    return sorted((f[:-4] for f in os.listdir(backup_dir) if f.endswith(".zip")), reverse=True)


def restore_backup(backup_dir, name):
    path = os.path.join(backup_dir, os.path.basename(name) + ".zip")
    with zipfile.ZipFile(path) as z:
        info = json.loads(z.read("backup.json"))
        for p in info.get("createdFiles", []):
            if os.path.isfile(p):
                os.remove(p)
        for e in info.get("overwritten", []):
            os.makedirs(os.path.dirname(e["path"]), exist_ok=True)
            with z.open(e["arc"]) as src, open(e["path"], "wb") as dst:
                shutil.copyfileobj(src, dst)
            os.utime(e["path"], (e["mtime"], e["mtime"]))
    return {"restored": len(info.get("overwritten", [])), "removed": len(info.get("createdFiles", []))}


# ------------------------------------------- Deck -> PC: buscar guardados ----

ROOT_TOKENS = [
    "steamUserdata", "base", "winSavedGames", "winDocuments", "winLocalAppDataLow",
    "winLocalAppData", "winAppData", "winPublic", "winProgramData", "winDir", "root", "home",
]
_PH = re.compile(r"<([A-Za-z]+)>")
_GLOB_CHARS = set("*?[")


def ci_glob(base, rel_pattern):
    """glob sin distinguir mayusculas (como Windows), con soporte de '**'."""
    parts = [p for p in rel_pattern.split("/") if p]
    out = set()

    def walk(cur, i):
        if i == len(parts):
            out.add(cur)
            return
        part = parts[i]
        try:
            entries = os.listdir(cur) if os.path.isdir(cur) else []
        except OSError:
            entries = []
        if part == "**":
            walk(cur, i + 1)
            for e in entries:
                if os.path.isdir(os.path.join(cur, e)):
                    walk(os.path.join(cur, e), i)
        elif _GLOB_CHARS & set(part):
            low = part.lower()
            for e in entries:
                if fnmatch.fnmatchcase(e.lower(), low):
                    walk(os.path.join(cur, e), i + 1)
        else:
            low = part.lower()
            for e in entries:
                if e.lower() == low:
                    walk(os.path.join(cur, e), i + 1)

    walk(base, 0)
    return sorted(out)


def _roots(ctx):
    roots = []
    for tok in ROOT_TOKENS:
        try:
            roots.append((tok, os.path.realpath(ctx.root_for(tok))))
        except TransferError:
            pass
    roots.sort(key=lambda r: -len(r[1]))
    return roots


def expand_patterns(ctx, patterns):
    """Busca en la Deck los archivos que encajan con los patrones de PCGamingWiki."""
    game_dir = os.path.basename(ctx.base) if ctx.base else None
    inline = {"storeUserId": "*", "storeGameId": ctx.appid, "osUserName": "steamuser"}
    if game_dir:
        inline["game"] = glob.escape(game_dir)
    found = set()
    for pat in patterns:
        m = re.match(r"<([A-Za-z]+)>(.*)$", pat)
        if not m:
            continue
        try:
            base = ctx.root_for(m.group(1))
        except TransferError:
            continue
        rest = m.group(2)
        if any(n not in inline for n in _PH.findall(rest)):
            continue
        rest = _PH.sub(lambda x: inline[x.group(1)], rest)
        for hit in ci_glob(base, rest):
            if os.path.isdir(hit):
                for dp, _, fs in os.walk(hit):
                    found.update(os.path.join(dp, f) for f in fs)
            elif os.path.isfile(hit):
                found.add(hit)

    roots = _roots(ctx)
    files = []
    for full in sorted(found):
        if full.endswith(".pcsaves-tmp"):
            continue
        real = os.path.realpath(full)
        for tok, base in roots:
            if real.startswith(base + os.sep):
                st = os.stat(full)
                files.append({"token": tok, "rel": os.path.relpath(real, base).replace(os.sep, "/"),
                              "path": full, "size": st.st_size, "mtime": st.st_mtime})
                break
    return files


def write_zip(files, out_path, meta):
    entries = []
    with zipfile.ZipFile(out_path, "w", zipfile.ZIP_DEFLATED) as z:
        for i, f in enumerate(files):
            arc = f"data/{i}"
            z.write(f["path"], arc)
            entries.append({"arc": arc, "token": f["token"], "rel": f["rel"],
                            "size": f["size"], "mtime": f["mtime"], "sha256": sha256_file(f["path"])})
        z.writestr("manifest.json", json.dumps(dict(meta, entries=entries), ensure_ascii=False, indent=1))


def compare(pc_files, deck_files):
    """Compara por ubicacion+ruta y SHA-256. Devuelve resumen y ejemplos."""
    pc = {(f["token"], f["rel"].lower()): f for f in pc_files}
    deck = {}
    for f in deck_files:
        deck[(f["token"], f["rel"].lower())] = dict(f, sha256=sha256_file(f["path"]))
    same, diff = [], []
    for k in pc.keys() & deck.keys():
        (same if pc[k]["sha256"] == deck[k]["sha256"] else diff).append(pc[k]["rel"])
    only_pc = sorted(pc[k]["rel"] for k in pc.keys() - deck.keys())
    only_deck = sorted(deck[k]["rel"] for k in deck.keys() - pc.keys())
    return {"identical": len(same), "different": sorted(diff), "onlyPc": only_pc, "onlyDeck": only_deck,
            "match": not diff and not only_pc and not only_deck and bool(same)}
