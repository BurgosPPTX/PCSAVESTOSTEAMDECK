import asyncio
import json
import os
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "py_modules"))

import decky  # noqa: E402
import deck_paths  # noqa: E402
from deck_paths import TransferError  # noqa: E402

SETTINGS_FILE = os.path.join(decky.DECKY_PLUGIN_SETTINGS_DIR, "settings.json")
BACKUP_ROOT = os.path.join(decky.DECKY_PLUGIN_RUNTIME_DIR, "backups")
HOME = decky.DECKY_USER_HOME
PLUGIN_VERSION = "0.3.0"


def _load_settings():
    try:
        with open(SETTINGS_FILE, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {"host": "", "port": 8765, "token": ""}


def _request(path, timeout=15, to_file=None, upload_file=None, method=None, json_body=None):
    s = _load_settings()
    if not s.get("host"):
        raise TransferError("Configura primero la IP del PC")
    url = f"http://{s['host'].strip()}:{int(s.get('port') or 8765)}{path}"
    headers = {"X-Token": s.get("token", "").strip().upper(), "X-Plugin-Version": PLUGIN_VERSION}
    body = None
    if json_body is not None:
        body = json.dumps(json_body).encode("utf-8")
        headers["Content-Type"] = "application/json"
        method = "POST"
    elif upload_file:
        headers["Content-Type"] = "application/zip"
        headers["Content-Length"] = str(os.path.getsize(upload_file))
        body = open(upload_file, "rb")
    elif method == "POST":
        body = b""
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            if to_file:
                with open(to_file, "wb") as f:
                    while chunk := r.read(1 << 16):
                        f.write(chunk)
                return None
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        try:
            msg = json.loads(e.read().decode("utf-8")).get("error")
        except Exception:
            msg = None
        raise TransferError(msg or f"El PC respondio HTTP {e.code}")
    except (urllib.error.URLError, OSError) as e:
        raise TransferError(f"No se pudo conectar con el PC ({getattr(e, 'reason', e)})")
    finally:
        if upload_file and body:
            body.close()


def _report(action, msg):
    """Avisa al PC de un error para que aparezca en su panel (si hay conexion)."""
    try:
        _request("/api/report", timeout=4, json_body={"action": action, "msg": msg})
    except Exception:
        pass


def _wrap(fn, action=None):
    """Ejecuta fn en un hilo y devuelve {ok, ...} o {ok: False, error}."""
    async def runner(*args):
        try:
            res = await asyncio.to_thread(fn, *args)
            return dict(res or {}, ok=True)
        except TransferError as e:
            msg = str(e)
        except Exception as e:
            decky.logger.exception("Error inesperado")
            msg = f"Error inesperado: {e.__class__.__name__}: {e}"
        decky.logger.error(f"{action or fn.__name__}: {msg}")
        if action and not msg.startswith(("No se pudo conectar", "Configura primero")):
            await asyncio.to_thread(_report, action, msg)
        return {"ok": False, "error": msg}
    return runner


def _save_settings(s):
    os.makedirs(decky.DECKY_PLUGIN_SETTINGS_DIR, exist_ok=True)
    with open(SETTINGS_FILE, "w", encoding="utf-8") as f:
        json.dump(s, f)


def _ids(deck_id, pc_id):
    """Normaliza los ids recibidos de la interfaz ('' = no existe en ese lado)."""
    d = str(int(deck_id)) if str(deck_id or "").isdigit() else None
    p = str(int(pc_id)) if str(pc_id or "").isdigit() else None
    if not p:
        raise TransferError("Este juego no está vinculado con ninguno del PC")
    return d, p


def _list_games():
    """Une los juegos de la Deck y del PC.

    Los juegos de Steam se emparejan por AppID. Los accesos directos (no-Steam)
    tienen un id distinto en cada equipo, así que se emparejan por nombre o por
    un vínculo manual guardado en los ajustes.
    """
    root = deck_paths.steam_root(HOME)
    deck = deck_paths.installed_games(root)
    links = _load_settings().get("links", {})
    try:
        pc = {g["appid"]: g for g in _request("/api/games")["games"]}
        pc_error = None
    except TransferError as e:
        pc, pc_error = {}, str(e)

    pc_by_name = {}
    for k, g in pc.items():
        n = deck_paths.norm_name(g["name"])
        # preferir accesos directos y juegos con el mismo nombre exacto
        if n not in pc_by_name or g.get("shortcut"):
            pc_by_name[n] = k

    games, used_pc = [], set()
    for deck_id, d in deck.items():
        if deck_id in deck_paths.SKIP_APPIDS:
            continue
        pc_id, how = None, None
        if deck_id in links and links[deck_id] in pc:
            pc_id, how = links[deck_id], "manual"
        elif deck_id in pc:
            pc_id, how = deck_id, "appid"
        elif d.get("shortcut"):
            cand = pc_by_name.get(deck_paths.norm_name(d["name"]))
            if cand and cand not in deck:
                pc_id, how = cand, "nombre"
        if pc_id:
            used_pc.add(pc_id)
        games.append({
            "key": deck_id, "deckId": deck_id, "pcId": pc_id, "name": d["name"],
            "pcName": pc[pc_id]["name"] if pc_id else None, "link": how,
            "onDeck": True, "onPc": bool(pc_id), "shortcut": bool(d.get("shortcut")),
            "hasPrefix": bool(deck_paths.find_prefix(root, deck_id)),
        })
    for pc_id, g in pc.items():
        if pc_id in used_pc or pc_id in deck_paths.SKIP_APPIDS:
            continue
        games.append({
            "key": "pc" + pc_id, "deckId": None, "pcId": pc_id, "name": g["name"], "pcName": g["name"],
            "link": None, "onDeck": False, "onPc": True, "shortcut": bool(g.get("shortcut")), "hasPrefix": False,
        })
    games.sort(key=lambda g: (not (g["onDeck"] and g["onPc"]), g["name"].lower()))
    return {"games": games, "pcError": pc_error}


def _context(deck_id, pc_id):
    return deck_paths.Context(HOME, deck_id or pc_id)


def _preview(deck_id, pc_id):
    deck_id, pc_id = _ids(deck_id, pc_id)
    remote = _request(f"/api/saves/{pc_id}", timeout=60)
    res = {k: remote.get(k) for k in ("name", "source", "steamCloud", "patterns", "totalSize")}
    res["count"] = len(remote["files"])
    res["pcNewest"] = max((f["mtime"] for f in remote["files"]), default=None)
    res["locations"] = sorted({f["token"] for f in remote["files"]})
    ctx = _context(deck_id, pc_id)
    # PC -> Deck
    try:
        if not deck_id:
            raise TransferError("El juego no está en la Deck")
        pairs, conflicts = deck_paths.plan(ctx, remote["files"])
        res["conflicts"] = len(conflicts)
        res["targets"] = sorted({os.path.dirname(d).replace(HOME, "~", 1) for _, d in pairs})[:6]
        res["canTransfer"] = res["count"] > 0
    except TransferError as e:
        res["canTransfer"] = False
        res["blocker"] = str(e)
    # Deck -> PC
    deck_files = deck_paths.expand_patterns(ctx, remote.get("searchPatterns") or remote.get("patterns") or []) \
        if deck_id else []
    pc_keys = {(f["token"], f["rel"].lower()) for f in remote["files"]}
    res["deckCount"] = len(deck_files)
    res["deckSize"] = sum(f["size"] for f in deck_files)
    res["deckNewest"] = max((f["mtime"] for f in deck_files), default=None)
    res["pcConflicts"] = sum(1 for f in deck_files if (f["token"], f["rel"].lower()) in pc_keys)
    res["canUpload"] = len(deck_files) > 0
    if not deck_files:
        res["uploadBlocker"] = ("No hay guardados de este juego en la Deck"
                                + ("" if ctx.drive_c or not deck_id else " (ni prefijo de Proton)"))
    return res


def _transfer(deck_id, pc_id):
    deck_id, pc_id = _ids(deck_id, pc_id)
    if not deck_id:
        raise TransferError("El juego no está en la Deck")
    ctx = _context(deck_id, pc_id)  # valida antes de descargar
    fd, tmp = tempfile.mkstemp(suffix=".zip")
    os.close(fd)
    try:
        _request(f"/api/archive/{pc_id}", timeout=600, to_file=tmp)
        res = deck_paths.apply_archive(ctx, tmp, os.path.join(BACKUP_ROOT, deck_id), expected_appid=pc_id)
        decky.logger.info(f"Transferidos {res['written']} archivos de {pc_id} -> {deck_id}")
        return res
    finally:
        os.remove(tmp)


def _upload(deck_id, pc_id):
    deck_id, pc_id = _ids(deck_id, pc_id)
    if not deck_id:
        raise TransferError("El juego no está en la Deck")
    remote = _request(f"/api/saves/{pc_id}", timeout=60)
    ctx = _context(deck_id, pc_id)
    files = deck_paths.expand_patterns(ctx, remote.get("searchPatterns") or remote.get("patterns") or [])
    if not files:
        raise TransferError("No hay guardados de este juego en la Deck")
    fd, tmp = tempfile.mkstemp(suffix=".zip")
    os.close(fd)
    try:
        deck_paths.write_zip(files, tmp, {"appid": pc_id, "name": remote.get("name"),
                                          "from": "steamdeck", "created": time.time()})
        res = _request(f"/api/upload/{pc_id}", timeout=600, upload_file=tmp)
        decky.logger.info(f"Subidos {res.get('written')} archivos de {deck_id} -> {pc_id} al PC")
        return res
    finally:
        os.remove(tmp)


def _verify(deck_id, pc_id):
    """Compara archivo a archivo (SHA-256) los guardados del PC y de la Deck."""
    deck_id, pc_id = _ids(deck_id, pc_id)
    if not deck_id:
        raise TransferError("El juego no está en la Deck")
    remote_saves = _request(f"/api/saves/{pc_id}", timeout=60)
    remote = _request(f"/api/hashes/{pc_id}", timeout=300)
    ctx = _context(deck_id, pc_id)
    deck_files = deck_paths.expand_patterns(
        ctx, remote_saves.get("searchPatterns") or remote_saves.get("patterns") or [])
    res = deck_paths.compare(remote["files"], deck_files)
    try:
        _request("/api/verify-result", timeout=5, json_body={
            "name": remote.get("name"), "identical": res["identical"], "different": len(res["different"]),
            "onlyPc": len(res["onlyPc"]), "onlyDeck": len(res["onlyDeck"])})
    except TransferError:
        pass
    for k in ("different", "onlyPc", "onlyDeck"):
        res[k + "Count"] = len(res[k])
        res[k] = res[k][:5]
    return res


def _set_link(deck_id, pc_id):
    s = _load_settings()
    links = s.setdefault("links", {})
    if pc_id:
        links[str(int(deck_id))] = str(int(pc_id))
    else:
        links.pop(str(int(deck_id)), None)
    _save_settings(s)
    return {}


class Plugin:
    async def get_settings(self):
        return _load_settings()

    async def set_settings(self, host, port, token):
        s = _load_settings()
        s.update({"host": host.strip(), "port": int(port or 8765), "token": token.strip().upper()})
        _save_settings(s)
        return True

    async def test_connection(self):
        def ping():
            r = _request("/api/ping", timeout=5)
            if not r.get("auth"):
                raise TransferError(f"Conectado a {r.get('host')}, pero el codigo no es correcto")
            return {"host": r.get("host"), "version": r.get("version")}
        return await _wrap(ping)()

    async def list_games(self):
        return await _wrap(_list_games)()

    async def preview(self, deck_id, pc_id):
        return await _wrap(_preview, "preparar la vista previa")(deck_id, pc_id)

    async def transfer(self, deck_id, pc_id):
        return await _wrap(_transfer, "copiar PC → Deck")(deck_id, pc_id)

    async def upload(self, deck_id, pc_id):
        return await _wrap(_upload, "enviar Deck → PC")(deck_id, pc_id)

    async def verify(self, deck_id, pc_id):
        return await _wrap(_verify, "verificar")(deck_id, pc_id)

    async def set_link(self, deck_id, pc_id):
        return await _wrap(_set_link)(deck_id, pc_id)

    async def list_pc_backups(self, pc_id):
        return await _wrap(lambda a: _request(f"/api/backups/{a}"))(str(int(pc_id)))

    async def restore_pc_backup(self, pc_id, name):
        return await _wrap(lambda a, n: _request(f"/api/restore/{a}/{urllib.parse.quote(n)}", method="POST"))(
            str(int(pc_id)), name)

    async def list_backups(self, deck_id):
        if not str(deck_id or "").isdigit():
            return {"ok": True, "backups": []}
        return await _wrap(lambda a: {"backups": deck_paths.list_backups(os.path.join(BACKUP_ROOT, a))})(str(int(deck_id)))

    async def restore_backup(self, deck_id, name):
        return await _wrap(lambda a, n: deck_paths.restore_backup(os.path.join(BACKUP_ROOT, a), n))(str(int(deck_id)), name)

    async def _main(self):
        decky.logger.info("PC Saves to Deck cargado")

    async def _unload(self):
        pass
