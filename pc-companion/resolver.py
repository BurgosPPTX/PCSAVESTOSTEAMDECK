"""Resuelve las rutas de guardado de un juego en este PC y las hace portables.

Cada archivo encontrado se etiqueta con un "token" de carpeta raiz
(winAppData, winDocuments, steamUserdata, base, ...) y su ruta relativa.
La Steam Deck traduce el token a la carpeta equivalente dentro del prefijo
de Proton (o a la carpeta de Steam / instalacion del juego).
"""

import glob
import os
import re
import zipfile

import steam_windows
import vdf

# Orden = prioridad cuando dos raices coinciden con la misma longitud.
ROOT_TOKENS = [
    "steamUserdata", "base", "winSavedGames", "winDocuments", "winLocalAppDataLow",
    "winLocalAppData", "winAppData", "winPublic", "winProgramData", "winDir", "root", "home",
]
_PLACEHOLDER = re.compile(r"<([A-Za-z]+)>")


def most_recent_user(root):
    try:
        users = vdf.get_ci(vdf.load(os.path.join(root, "config", "loginusers.vdf")), "users", {})
    except OSError:
        return None
    for sid, info in users.items():
        if vdf.get_ci(info, "MostRecent") == "1" and sid.isdigit():
            return str(int(sid) - 76561197960265728)
    return None


def sha256_file(path):
    import hashlib
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(1 << 20):
            h.update(chunk)
    return h.hexdigest()


class Resolver:
    def __init__(self):
        self.root = steam_windows.steam_root()
        self.folders = steam_windows.user_folders()

    def games(self):
        """Juegos de Steam instalados + accesos directos de juegos no-Steam."""
        if not self.root:
            return {}
        games = steam_windows.installed_games(self.root)
        for k, v in steam_windows.shortcut_games(self.root).items():
            games.setdefault(k, v)
        return games

    def _values(self, appid, entry):
        vals = dict(self.folders)
        vals["storeGameId"] = str(appid)
        vals["storeUserId"] = "*"
        if self.root:
            vals["root"] = self.root
        game = self.games().get(str(appid))
        if game and os.path.isdir(game["installdir"]):
            vals["base"] = game["installdir"]
            vals["game"] = os.path.basename(game["installdir"])
        elif self.root:
            for lib in steam_windows.library_folders(self.root):
                for d in entry.get("installDir") or []:
                    p = os.path.join(lib, "steamapps", "common", d)
                    if os.path.isdir(p):
                        vals["base"], vals["game"] = p, d
        return vals

    def _roots(self, vals):
        roots = []
        for tok in ROOT_TOKENS:
            if tok == "steamUserdata":
                if self.root:
                    for uid in steam_windows.steam_user_ids(self.root):
                        roots.append(("steamUserdata", os.path.join(self.root, "userdata", uid), uid))
            elif tok in vals:
                roots.append((tok, vals[tok], None))
        # La ruta mas larga gana (p. ej. winAppData antes que home)
        roots.sort(key=lambda r: -len(os.path.normpath(r[1])))
        return roots

    def expand(self, appid, entry):
        """Devuelve (patrones usados, lista de archivos encontrados)."""
        vals = self._values(appid, entry)
        patterns = []
        for p in entry["files"]:
            patterns.append(p)
            if p.startswith("<home>/Documents/"):
                patterns.append("<winDocuments>/" + p[len("<home>/Documents/"):])
            if p.startswith("<home>/Saved Games/"):
                patterns.append("<winSavedGames>/" + p[len("<home>/Saved Games/"):])

        found = {}
        used = []
        for pat in patterns:
            names = _PLACEHOLDER.findall(pat)
            if any(n not in vals for n in names):
                continue
            g = _PLACEHOLDER.sub(lambda m: m.group(0) if m.group(1) == "storeUserId" else glob.escape(vals[m.group(1)]), pat)
            g = g.replace("<storeUserId>", "*").replace("/", os.sep)
            used.append(pat)
            for hit in glob.glob(g, recursive=True):
                if os.path.isdir(hit):
                    for dp, _, fs in os.walk(hit):
                        for f in fs:
                            full = os.path.join(dp, f)
                            found[os.path.normcase(full)] = full
                elif os.path.isfile(hit):
                    found[os.path.normcase(hit)] = hit

        roots = self._roots(vals)
        preferred_uid = most_recent_user(self.root) if self.root else None
        files = []
        for full in sorted(found.values()):
            nf = os.path.normcase(os.path.normpath(full))
            for tok, base, uid in roots:
                nb = os.path.normcase(os.path.normpath(base))
                if nf.startswith(nb + os.sep):
                    rel = os.path.relpath(full, base).replace(os.sep, "/")
                    st = os.stat(full)
                    files.append({"token": tok, "uid": uid, "rel": rel, "path": full,
                                  "size": st.st_size, "mtime": st.st_mtime})
                    break

        # Si hay varias cuentas de Steam con datos en userdata, quedarse con una.
        uids = {f["uid"] for f in files if f["token"] == "steamUserdata"}
        if len(uids) > 1:
            keep = preferred_uid if preferred_uid in uids else max(
                uids, key=lambda u: max(f["mtime"] for f in files if f["uid"] == u))
            files = [f for f in files if f["token"] != "steamUserdata" or f["uid"] == keep]
        return used, files

    @staticmethod
    def write_zip(files, out_path, meta):
        import json
        entries = []
        with zipfile.ZipFile(out_path, "w", zipfile.ZIP_DEFLATED) as z:
            for i, f in enumerate(files):
                arc = f"data/{i}"
                z.write(f["path"], arc)
                entries.append({"arc": arc, "token": f["token"], "rel": f["rel"],
                                "size": f["size"], "mtime": f["mtime"], "sha256": sha256_file(f["path"])})
            z.writestr("manifest.json", json.dumps(dict(meta, entries=entries), ensure_ascii=False, indent=1))


# ------------------------------------------- Deck -> PC: aplicar paquete ----

class ApplyError(Exception):
    pass


def _ancestors(path):
    cur = path
    while True:
        yield cur
        parent = os.path.dirname(cur)
        if parent == cur:
            return
        cur = parent


def _pc_target_roots(self, appid, entry):
    vals = self._values(appid, entry)
    roots = {tok: vals[tok] for tok in ROOT_TOKENS if tok in vals}
    if self.root:
        uids = steam_windows.steam_user_ids(self.root)
        uid = most_recent_user(self.root)
        if uid not in uids:
            uid = uids[0] if len(uids) == 1 else None
        if uid:
            roots["steamUserdata"] = os.path.join(self.root, "userdata", uid)
    return vals, roots


def _allowed_globs(self, vals, entry):
    """Patrones (resueltos en este PC) que delimitan donde se puede escribir."""
    out = []
    for pat in entry["files"]:
        variants = [pat]
        if pat.startswith("<home>/Documents/"):
            variants.append("<winDocuments>/" + pat[len("<home>/Documents/"):])
        if pat.startswith("<home>/Saved Games/"):
            variants.append("<winSavedGames>/" + pat[len("<home>/Saved Games/"):])
        for v in variants:
            names = _PLACEHOLDER.findall(v)
            if any(n not in vals and n != "storeUserId" for n in names):
                continue
            g = _PLACEHOLDER.sub(lambda m: "*" if m.group(1) == "storeUserId" else glob.escape(vals[m.group(1)]), v)
            out.append(os.path.normcase(os.path.normpath(g.replace("**", "*"))))
    return out


def apply_archive(self, appid, entry, zip_path, backup_dir):
    import fnmatch
    import json
    import shutil
    import time

    vals, roots = _pc_target_roots(self, appid, entry)
    allowed = _allowed_globs(self, vals, entry)
    with zipfile.ZipFile(zip_path) as z:
        meta = json.loads(z.read("manifest.json"))
        if str(meta.get("appid")) != str(appid):
            raise ApplyError("El paquete recibido es de otro juego")
        pairs = []
        for e in meta["entries"]:
            base = roots.get(e["token"])
            if not base:
                raise ApplyError(f"No hay destino en el PC para '{e['token']}' (¿juego no instalado?)")
            rel = e["rel"].replace("\\", "/")
            if rel.startswith("/") or ".." in rel.split("/") or ":" in rel:
                raise ApplyError(f"Ruta no permitida: {rel}")
            dest = os.path.normpath(os.path.join(base, rel))
            nd = os.path.normcase(dest)
            if not any(fnmatch.fnmatch(a, g) for a in _ancestors(nd) for g in allowed):
                raise ApplyError(f"Ruta fuera de las ubicaciones de guardado: {e['token']}/{rel}")
            pairs.append((e, dest))

        os.makedirs(backup_dir, exist_ok=True)
        stamp = time.strftime("%Y%m%d-%H%M%S")
        backup_path = os.path.join(backup_dir, f"{stamp}.zip")
        n = 1
        while os.path.exists(backup_path):
            n += 1
            backup_path = os.path.join(backup_dir, f"{stamp}-{n}.zip")
        conflicts = [d for _, d in pairs if os.path.exists(d)]
        created = [d for _, d in pairs if not os.path.exists(d)]
        with zipfile.ZipFile(backup_path, "w", zipfile.ZIP_DEFLATED) as bz:
            overwritten = []
            for i, d in enumerate(conflicts):
                bz.write(d, f"data/{i}")
                overwritten.append({"arc": f"data/{i}", "path": d, "mtime": os.path.getmtime(d)})
            bz.writestr("backup.json", json.dumps({
                "appid": str(appid), "name": entry["name"], "created": time.time(),
                "overwritten": overwritten, "createdFiles": created,
            }, ensure_ascii=False, indent=1))

        for e, dest in pairs:
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            tmp = dest + ".pcsaves-tmp"
            with z.open(e["arc"]) as src, open(tmp, "wb") as dst:
                shutil.copyfileobj(src, dst)
            os.replace(tmp, dest)
            if e.get("mtime"):
                os.utime(dest, (e["mtime"], e["mtime"]))
    # Verificar que lo escrito es identico a lo que envio la Deck
    bad = [e["rel"] for e, dest in pairs if e.get("sha256") and sha256_file(dest) != e["sha256"]]
    checked = sum(1 for e, _ in pairs if e.get("sha256"))
    return {"written": len(pairs), "overwritten": len(conflicts),
            "backup": os.path.basename(backup_path)[:-4],
            "verified": checked - len(bad), "verifyFailed": bad[:10]}


def list_backups(backup_dir):
    if not os.path.isdir(backup_dir):
        return []
    return sorted((f[:-4] for f in os.listdir(backup_dir) if f.endswith(".zip")), reverse=True)


def restore_backup(backup_dir, name):
    import json
    import shutil
    path = os.path.join(backup_dir, os.path.basename(name) + ".zip")
    if not os.path.isfile(path):
        raise ApplyError("Copia de seguridad no encontrada")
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


Resolver.apply_archive = apply_archive


# ------------------------------------------- Ubicaciones personalizadas ----

_CUSTOM_TOKENS = ["base", "winSavedGames", "winDocuments", "winLocalAppDataLow", "winLocalAppData",
                  "winAppData", "winPublic", "winProgramData", "root", "home"]


def portable_pattern(self, appid, path):
    """Convierte una ruta del PC en un patron portable '<token>/resto'.

    Solo se aceptan rutas dentro de carpetas que existen tambien en el prefijo de
    Proton de la Deck (perfil de usuario, AppData, Documentos, Steam o la carpeta
    del juego). Devuelve el patron o lanza ApplyError con el motivo.
    """
    path = os.path.normpath(os.path.expandvars(path.strip().strip('"')))
    if not os.path.isabs(path):
        raise ApplyError(r"Escribe una ruta completa, por ejemplo C:\Users\...\AppData\Roaming\Juego")
    vals = self._values(appid, {"installDir": []})
    np_ = os.path.normcase(path)

    # Steam\userdata\<cuenta>\... -> <root>/userdata/<storeUserId>/...
    if self.root:
        ud = os.path.normcase(os.path.join(self.root, "userdata")) + os.sep
        if np_.startswith(ud):
            rest = path[len(ud):].split(os.sep)
            if len(rest) < 2 or not rest[0].isdigit():
                raise ApplyError(r"Elige una carpeta dentro de userdata\<cuenta>\<juego>")
            return "<root>/userdata/<storeUserId>/" + "/".join(rest[1:])

    best = None
    for tok in _CUSTOM_TOKENS:
        base = vals.get(tok)
        if not base:
            continue
        nb = os.path.normcase(os.path.normpath(base))
        if np_ == nb or np_.startswith(nb + os.sep):
            if best is None or len(nb) > len(best[1]):
                best = (tok, nb, os.path.normpath(base))
    if best is None:
        raise ApplyError("Esa carpeta no tiene equivalente en la Deck. Debe estar dentro de tu perfil "
                         "de usuario (AppData, Documentos, Saved Games...), de Steam o de la carpeta del juego.")
    tok, nb, base = best
    rel = os.path.relpath(path, base).replace(os.sep, "/")
    if rel == ".":
        raise ApplyError("Esa carpeta es demasiado general: elige la subcarpeta concreta del juego.")
    if tok in ("home", "root") and "/" not in rel and rel.lower() in (
            "appdata", "documents", "saved games", "steamapps", "userdata", "onedrive", "desktop"):
        raise ApplyError("Esa carpeta es demasiado general: elige la subcarpeta concreta del juego.")
    return f"<{tok}>/{rel}"


Resolver.portable_pattern = portable_pattern
