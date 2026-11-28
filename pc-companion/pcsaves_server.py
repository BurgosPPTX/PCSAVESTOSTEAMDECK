"""Servidor compañero (PC con Windows) para el plugin de Decky "PC Saves to Deck".

Uso:  python pcsaves_server.py [--port 8765] [--refresh] [--no-browser]

Al arrancar abre un panel web en http://localhost:8765/ (solo accesible desde este PC).

Expone, solo a quien tenga el codigo de emparejamiento, los guardados de los
juegos de Steam de este PC, localizados segun PCGamingWiki.
"""

import argparse
import collections
import hmac
import json
import os
import secrets
import socket
import string
import sys
import tempfile
import threading
import time
import urllib.parse
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import resolver as resolver_mod  # noqa: E402
from resolver import ApplyError, Resolver, sha256_file  # noqa: E402
import steam_windows  # noqa: E402
from savedb import SaveDB  # noqa: E402

VERSION = "0.3.0"
MIN_PLUGIN_VERSION = (0, 3, 0)


class ExclusiveServer(ThreadingHTTPServer):
    """En Windows, SO_REUSEADDR deja que dos procesos escuchen en el mismo puerto
    y se repartan las peticiones. Pedimos el puerto en exclusiva."""
    allow_reuse_address = False
    daemon_threads = True

    def server_bind(self):
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()
DATA_DIR = os.environ.get("PCSAVES_DATA_DIR") or os.path.join(
    os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"), "PCSavesToDeck")
CONFIG_PATH = os.path.join(DATA_DIR, "config.json")
IMAGE_DIR = os.path.join(DATA_DIR, "images")
MAX_IMAGE = 8 << 20
_IMAGE_TYPES = {b"\x89PNG": ("png", "image/png"), b"\xff\xd8\xff": ("jpg", "image/jpeg"),
                b"GIF8": ("gif", "image/gif"), b"RIFF": ("webp", "image/webp")}


def sniff_image(data):
    for magic, info in _IMAGE_TYPES.items():
        if data.startswith(magic):
            if info[0] == "webp" and data[8:12] != b"WEBP":
                continue
            return info
    return None
BACKUP_ROOT = os.path.join(DATA_DIR, "backups")
MAX_UPLOAD = 4 << 30
WEB_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "web")
SKIP_APPIDS = {"228980"}

EVENTS = collections.deque(maxlen=300)
_EVENT_SEQ = [0]
_EVENT_LOCK = threading.Lock()


def log(msg, kind=None):
    """Escribe en consola (si hay) y, si kind se indica, en el panel web."""
    line = time.strftime("[%H:%M:%S] ") + msg
    if sys.stdout:
        try:
            print(line, flush=True)
        except OSError:
            pass
    if kind:
        with _EVENT_LOCK:
            _EVENT_SEQ[0] += 1
            EVENTS.append({"id": _EVENT_SEQ[0], "t": time.time(), "kind": kind, "msg": msg})


def new_token():
    alphabet = string.ascii_uppercase.replace("O", "").replace("I", "") + "23456789"
    return "".join(secrets.choice(alphabet) for _ in range(8))


def load_config():
    os.makedirs(DATA_DIR, exist_ok=True)
    try:
        with open(CONFIG_PATH, encoding="utf-8") as f:
            cfg = json.load(f)
    except (OSError, ValueError):
        cfg = {}
    if not cfg.get("token"):
        cfg["token"] = new_token()
        save_config(cfg)
    return cfg


def save_config(cfg):
    os.makedirs(DATA_DIR, exist_ok=True)
    with open(CONFIG_PATH, "w", encoding="utf-8") as f:
        json.dump(cfg, f, indent=1)


def pick_folder(initial=None):
    """Abre el selector de carpetas de Windows y devuelve la ruta (o None)."""
    result = {}

    def run():
        try:
            import tkinter
            from tkinter import filedialog
            root = tkinter.Tk()
            root.withdraw()
            root.attributes("-topmost", True)
            result["path"] = filedialog.askdirectory(
                parent=root, title="Elige la carpeta de guardados",
                initialdir=initial or os.environ.get("USERPROFILE") or None, mustexist=True) or None
            root.destroy()
        except Exception as e:  # sin tkinter: el usuario puede escribir la ruta
            log(f"No se pudo abrir el selector de carpetas: {e}")
            result["path"] = None

    t = threading.Thread(target=run)
    t.start()
    t.join()
    p = result.get("path")
    return os.path.normpath(p) if p else None


EXTENSIONS = []


def load_extensions(app):
    """Carga los módulos opcionales ext_*.py de esta carpeta (si los hay).

    Cada extensión puede definir setup(app, ctx) y los ganchos handle_get,
    handle_local_get y handle_local_post(handler, parts, ...), que devuelven
    True si han atendido la petición.
    """
    import importlib
    here = os.path.dirname(os.path.abspath(__file__))
    ctx = {"log": log, "data_dir": DATA_DIR, "Resolver": Resolver}
    for name in sorted(os.listdir(here)):
        if name.startswith("ext_") and name.endswith(".py"):
            try:
                mod = importlib.import_module(name[:-3])
                if hasattr(mod, "setup"):
                    mod.setup(app, ctx)
                EXTENSIONS.append(mod)
                app.extensions.append(name[4:-3])
            except Exception as e:
                log(f"No se pudo cargar la extensión {name}: {e}", "error")


def lan_ips():
    ips = set()
    try:
        for ip in socket.gethostbyname_ex(socket.gethostname())[2]:
            if not ip.startswith("127."):
                ips.add(ip)
    except OSError:
        pass
    return sorted(ips) or ["<IP de este PC>"]


class App:
    def __init__(self, cfg, port=8765):
        self.cfg = cfg
        self.cfg.setdefault("hidden", [])
        self.cfg.setdefault("custom", {})
        self.cfg.setdefault("games", {})  # {appid: {name?, image?, added?}}
        self.token = cfg["token"]
        self.port = port
        self.db = SaveDB(os.path.join(DATA_DIR, "cache"), lambda m: log(m, "info"), log)
        self.resolver = Resolver()
        self.lock = threading.Lock()
        self.local_key = secrets.token_urlsafe(24)  # protege el panel frente a otras webs
        self.last_deck = None
        self.started = time.time()
        self.server = None
        self.extensions = []

    def save_cfg(self):
        save_config(self.cfg)

    # ---- catalogo: juegos instalados + añadidos, con nombre/imagen editables ----

    def catalog(self):
        """{appid: {name, installed, added, image}} con las personalizaciones aplicadas."""
        out = {}
        for k, v in self.resolver.games().items():
            if k in SKIP_APPIDS or "Soundtrack" in v["name"]:
                continue
            out[k] = {"name": v["name"], "installed": True, "added": False, "image": None,
                      "shortcut": bool(v.get("shortcut")), "origName": v["name"]}
        for k, meta in self.cfg["games"].items():
            g = out.setdefault(k, {"name": None, "installed": False, "added": False, "image": None,
                                   "shortcut": False, "origName": None})
            if meta.get("added"):
                g["added"] = True
            if meta.get("name"):
                g["name"] = meta["name"]
            if meta.get("image"):
                g["image"] = meta["image"]
        for k, g in list(out.items()):
            if not g["installed"] and not g["added"]:
                del out[k]  # personalizacion de un juego que ya no esta
            elif not g["name"]:
                e = (self.db.index or {}).get("games", {}).get(k)
                g["name"] = e["name"] if e else f"Juego {k}"
        return out

    def display_name(self, appid):
        g = self.catalog().get(str(appid))
        if g:
            return g["name"]
        e = (self.db.index or {}).get("games", {}).get(str(appid))
        return e["name"] if e else str(appid)

    def image_url(self, appid, image, shortcut=False):
        if not image:
            if shortcut and self.resolver.root and steam_windows.grid_image(self.resolver.root, appid):
                return f"/local/grid/{appid}"
            return None
        if image.startswith("file:"):
            path = os.path.join(IMAGE_DIR, image[5:])
            v = int(os.path.getmtime(path)) if os.path.exists(path) else 0
            return f"/local/img/{appid}?v={v}"
        return image

    def entry(self, appid):
        """Ubicaciones de PCGamingWiki + las que haya añadido el usuario."""
        appid = str(appid)
        with self.lock:
            entry = self.db.lookup(appid)
        if not entry and int(appid) >= 1 << 31:
            g = self.catalog().get(appid) or {}
            with self.lock:
                entry = self.db.lookup_name(*[n for n in (g.get("name"), g.get("origName")) if n])
            if entry:
                entry["name"] = g.get("name") or entry["name"]
        custom = list(self.cfg["custom"].get(appid, []))
        if not custom:
            return entry
        if entry:
            files = list(entry["files"]) + [c for c in custom if c not in entry["files"]]
            return dict(entry, files=files, custom=custom, source=entry["source"] + " + personalizado")
        return {"name": self.display_name(appid), "installDir": [], "files": custom, "custom": custom,
                "steamCloud": False, "source": "Ubicación personalizada"}

    def saves(self, appid):
        entry = self.entry(appid)
        if not entry:
            return None, []
        used, files = self.resolver.expand(appid, entry)
        return dict(entry, patterns=used), files


class Handler(BaseHTTPRequestHandler):
    app: App = None
    server_version = "PCSavesToDeck/" + VERSION

    def log_message(self, fmt, *args):
        log(f"{self.client_address[0]} {fmt % args}")

    def _json(self, code, obj):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _authorized(self):
        given = self.headers.get("X-Token", "")
        return hmac.compare_digest(given.strip().upper(), self.app.token)

    def _is_local(self):
        if self.client_address[0] not in ("127.0.0.1", "::1"):
            return False
        host = (self.headers.get("Host") or "").rsplit(":", 1)[0].strip("[]").lower()
        return host in ("localhost", "127.0.0.1", "::1")  # evita DNS rebinding

    def _local_ok(self):
        return self._is_local() and hmac.compare_digest(self.headers.get("X-Local-Key", ""), self.app.local_key)

    def _seen_deck(self):
        ver = self.headers.get("X-Plugin-Version") or None
        prev = self.app.last_deck or {}
        self.app.last_deck = {"ip": self.client_address[0], "t": time.time(), "version": ver}
        if prev.get("version") != ver or prev.get("ip") != self.client_address[0]:
            if not ver or tuple(int(x) for x in ver.split(".")[:3]) < MIN_PLUGIN_VERSION:
                log(f"La Deck ({self.client_address[0]}) usa una versión antigua del plugin "
                    f"({ver or 'anterior a 0.2.0'}). Reinstala el ZIP nuevo en la Deck.", "error")
            else:
                log(f"Deck conectada ({self.client_address[0]}) · plugin {ver}", "deck")

    def _send_file(self, path, ctype, replace=None):
        with open(path, "rb") as f:
            body = f.read()
        for k, v in (replace or {}).items():
            body = body.replace(k.encode(), v.encode())
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Frame-Options", "DENY")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        url = urllib.parse.urlparse(self.path)
        parts = [p for p in url.path.split("/") if p]
        if not parts or parts[0] == "local":
            return self._local_get(parts, url)
        for ext in EXTENSIONS:  # rutas propias de extensiones opcionales
            if hasattr(ext, "handle_get") and ext.handle_get(self, parts, url):
                return None
        if parts == ["api", "ping"]:
            return self._json(200, {"ok": True, "version": VERSION, "host": socket.gethostname(),
                                    "auth": self._authorized()})
        if not self._authorized():
            return self._json(401, {"error": "Codigo de emparejamiento incorrecto"})
        self._seen_deck()
        try:
            if parts == ["api", "games"]:
                hidden = set(self.app.cfg["hidden"])
                return self._json(200, {"games": [{"appid": k, "name": v["name"], "shortcut": v["shortcut"]}
                                                  for k, v in self.app.catalog().items() if k not in hidden]})
            if len(parts) == 3 and parts[:2] == ["api", "hashes"] and parts[2].isdigit():
                entry, files = self.app.saves(parts[2])
                if entry is None:
                    return self._json(404, {"error": "Sin ubicaciones de guardado para este juego"})
                return self._json(200, {"name": entry["name"], "files": [
                    {"token": f["token"], "rel": f["rel"], "size": f["size"], "mtime": f["mtime"],
                     "sha256": sha256_file(f["path"])} for f in files]})
            if len(parts) == 3 and parts[:2] == ["api", "saves"] and parts[2].isdigit():
                entry, files = self.app.saves(parts[2])
                if entry is None:
                    log(f"La Deck consultó el juego {parts[2]}: PCGamingWiki no tiene datos", "warn")
                    return self._json(404, {"error": "PCGamingWiki no tiene ubicaciones de guardado para este juego. "
                                                     "Puedes añadirla a mano en el panel del PC (clic derecho en el juego)."})
                log(f"La Deck consultó '{entry['name']}': {len(files)} archivos en este PC", "deck")
                return self._json(200, {
                    "appid": parts[2], "name": entry["name"], "source": entry["source"],
                    "steamCloud": entry.get("steamCloud", False), "patterns": entry["patterns"],
                    "searchPatterns": entry["files"],
                    "files": [{k: f[k] for k in ("token", "rel", "size", "mtime")} for f in files],
                    "totalSize": sum(f["size"] for f in files),
                })
            if len(parts) == 3 and parts[:2] == ["api", "archive"] and parts[2].isdigit():
                return self._archive(parts[2])
            if len(parts) == 3 and parts[:2] == ["api", "backups"] and parts[2].isdigit():
                return self._json(200, {"backups": resolver_mod.list_backups(os.path.join(BACKUP_ROOT, parts[2]))})
            return self._json(404, {"error": "Ruta desconocida"})
        except Exception as e:  # informar al plugin en vez de cortar la conexion
            log(f"Error: {e!r}", "error")
            return self._json(500, {"error": str(e)})

    def do_POST(self):
        url = urllib.parse.urlparse(self.path)
        parts = [p for p in url.path.split("/") if p]
        if parts and parts[0] == "local":
            return self._local_post(parts)
        if not self._authorized():
            return self._json(401, {"error": "Codigo de emparejamiento incorrecto"})
        self._seen_deck()
        try:
            if len(parts) == 3 and parts[:2] == ["api", "upload"] and parts[2].isdigit():
                return self._upload(parts[2])
            if parts == ["api", "verify-result"]:
                b = self._read_json()
                name = str(b.get("name", ""))[:120]
                same, diff = int(b.get("identical", 0)), int(b.get("different", 0))
                only_pc, only_deck = int(b.get("onlyPc", 0)), int(b.get("onlyDeck", 0))
                if diff or only_pc or only_deck:
                    log(f"Verificación de '{name}': {same} idénticos, {diff} distintos, "
                        f"{only_pc} solo en el PC, {only_deck} solo en la Deck", "warn")
                else:
                    log(f"Verificación de '{name}': los {same} archivos son idénticos en el PC y la Deck ✔", "ok")
                return self._json(200, {"ok": True})
            if parts == ["api", "report"]:
                body = self._read_json()
                msg = str(body.get("msg", ""))[:500]
                what = str(body.get("action", ""))[:40]
                log(f"La Deck informa de un error{(' al ' + what) if what else ''}: {msg}", "error")
                return self._json(200, {"ok": True})
            if len(parts) == 4 and parts[:2] == ["api", "restore"] and parts[2].isdigit():
                name = urllib.parse.unquote(parts[3])
                res = resolver_mod.restore_backup(os.path.join(BACKUP_ROOT, parts[2]), name)
                log(f"Deshecho en el PC desde la Deck ({self._game_name(parts[2])}): "
                    f"{res['restored']} restaurados, {res['removed']} eliminados", "undo")
                return self._json(200, res)
            return self._json(404, {"error": "Ruta desconocida"})
        except ApplyError as e:
            log(f"Rechazado: {e}", "error")
            return self._json(400, {"error": str(e)})
        except Exception as e:
            log(f"Error: {e!r}", "error")
            return self._json(500, {"error": str(e)})

    # ---------------------------------------------------------- panel web --

    def _game_name(self, appid):
        return self.app.display_name(appid)

    def _local_get(self, parts, url):
        if not self._is_local():
            data = ("<h1>PC Saves to Deck</h1><p>Abre este panel en el propio PC: "
                    f"http://localhost:{self.app.port}/</p>").encode("utf-8")
            self.send_response(403)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return None
        if not parts:
            return self._send_file(os.path.join(WEB_DIR, "index.html"), "text/html; charset=utf-8",
                                   {"__LOCAL_KEY__": self.app.local_key})
        if parts == ["local", "ext.js"]:
            js = []
            ext_dir = os.path.join(WEB_DIR, "ext")
            if os.path.isdir(ext_dir):
                for name in sorted(os.listdir(ext_dir)):
                    if name.endswith(".js"):
                        with open(os.path.join(ext_dir, name), encoding="utf-8") as f:
                            js.append(f"// {name}\n" + f.read())
            data = "\n;\n".join(js).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/javascript; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)
            return None
        if len(parts) == 3 and parts[1] == "grid" and parts[2].isdigit():
            path = steam_windows.grid_image(self.app.resolver.root, parts[2]) if self.app.resolver.root else None
            if not path:
                return self._json(404, {"error": "Sin imagen"})
            with open(path, "rb") as f:
                kind = sniff_image(f.read(16))
            return self._send_file(path, kind[1] if kind else "application/octet-stream")
        if len(parts) == 3 and parts[1] == "img" and parts[2].isdigit():
            image = (self.app.cfg["games"].get(parts[2]) or {}).get("image") or ""
            path = os.path.join(IMAGE_DIR, os.path.basename(image[5:])) if image.startswith("file:") else None
            if not path or not os.path.isfile(path):
                return self._json(404, {"error": "Sin imagen"})
            with open(path, "rb") as f:
                kind = sniff_image(f.read(16))
            return self._send_file(path, kind[1] if kind else "application/octet-stream")
        if not self._local_ok():
            return self._json(403, {"error": "Clave local incorrecta: recarga la página"})
        try:
            if parts == ["local", "status"]:
                idx = self.app.db.index or {}
                return self._json(200, {
                    "version": VERSION, "host": socket.gethostname(), "ips": lan_ips(),
                    "port": self.app.port, "token": self.app.token, "steamRoot": self.app.resolver.root,
                    "dbGames": len(idx.get("games", {})), "dbDate": idx.get("created"),
                    "lastDeck": self.app.last_deck, "now": time.time(), "started": self.app.started,
                })
            for ext in EXTENSIONS:
                if hasattr(ext, "handle_local_get") and ext.handle_local_get(self, parts, url):
                    return None
            if parts == ["local", "events"]:
                since = int(urllib.parse.parse_qs(url.query).get("since", ["0"])[0])
                with _EVENT_LOCK:
                    evs = [e for e in EVENTS if e["id"] > since]
                return self._json(200, {"events": evs})
            if parts == ["local", "games"]:
                hidden = set(self.app.cfg["hidden"])
                out = [{"appid": k, "name": v["name"], "hidden": k in hidden, "added": v["added"],
                        "installed": v["installed"], "shortcut": v["shortcut"],
                        "image": self.app.image_url(k, v["image"], v["shortcut"]),
                        "customName": bool((self.app.cfg["games"].get(k) or {}).get("name"))}
                       for k, v in self.app.catalog().items()]
                out.sort(key=lambda g: g["name"].lower())
                return self._json(200, {"games": out})
            if parts == ["local", "search"]:
                q = urllib.parse.parse_qs(url.query).get("q", [""])[0].strip().lower()
                res = []
                if q.isdigit():
                    e = (self.app.db.index or {}).get("games", {}).get(q)
                    res.append({"appid": q, "name": e["name"] if e else f"Juego {q}", "hasSaves": bool(e and e["files"])})
                elif len(q) >= 2:
                    for k, e in (self.app.db.index or {}).get("games", {}).items():
                        if q in e["name"].lower():
                            res.append({"appid": k, "name": e["name"], "hasSaves": bool(e["files"])})
                    res.sort(key=lambda r: (not r["name"].lower().startswith(q), not r["hasSaves"], len(r["name"])))
                    res = res[:25]
                known = self.app.catalog()
                for r in res:
                    r["inList"] = r["appid"] in known
                return self._json(200, {"results": res})
            if len(parts) == 3 and parts[1] == "saves" and parts[2].isdigit():
                appid = parts[2]
                entry, files = self.app.saves(appid)
                backups = resolver_mod.list_backups(os.path.join(BACKUP_ROOT, appid))
                if entry is None:
                    return self._json(200, {"known": False, "backups": backups, "custom": []})
                folders = sorted({os.path.dirname(f["path"]) for f in files})
                return self._json(200, {
                    "known": True, "name": entry["name"], "source": entry["source"],
                    "custom": entry.get("custom", []),
                    "steamCloud": entry.get("steamCloud", False), "patterns": entry["patterns"],
                    "count": len(files), "size": sum(f["size"] for f in files),
                    "newest": max((f["mtime"] for f in files), default=None),
                    "folders": folders[:4], "backups": backups,
                })
            return self._json(404, {"error": "Ruta desconocida"})
        except Exception as e:
            log(f"Error: {e!r}", "error")
            return self._json(500, {"error": str(e)})

    def _read_json(self):
        length = int(self.headers.get("Content-Length") or 0)
        if length > 1 << 16:
            raise ApplyError("Petición demasiado grande")
        return json.loads(self.rfile.read(length) or b"{}") if length else {}

    def _local_post(self, parts):
        if not self._local_ok():
            return self._json(403, {"error": "Clave local incorrecta: recarga la página"})
        try:
            appid = parts[2] if len(parts) >= 3 and parts[2].isdigit() else None
            if parts[1:2] == ["game-image"] and appid:
                return self._upload_image(appid)
            body = self._read_json()
            for ext in EXTENSIONS:
                if hasattr(ext, "handle_local_post") and ext.handle_local_post(self, parts, body):
                    return None
            if parts == ["local", "game-add"]:
                new_id = str(body.get("appid", "")).strip()
                if not new_id.isdigit() or len(new_id) > 10:
                    raise ApplyError("El AppID de Steam debe ser un número (lo ves en la URL de la tienda)")
                if new_id in self.app.resolver.games():
                    raise ApplyError("Ese juego ya está instalado y aparece en la lista")
                meta = self.app.cfg["games"].setdefault(new_id, {})
                meta["added"] = True
                if body.get("name"):
                    meta["name"] = str(body["name"])[:120]
                if new_id in self.app.cfg["hidden"]:
                    self.app.cfg["hidden"].remove(new_id)
                self.app.save_cfg()
                log(f"Juego añadido: {self.app.display_name(new_id)} ({new_id})", "info")
                return self._json(200, {"appid": new_id})
            if parts[1:2] == ["game-edit"] and appid:
                meta = self.app.cfg["games"].setdefault(appid, {})
                if "name" in body:
                    name = str(body["name"] or "").strip()[:120]
                    if name:
                        meta["name"] = name
                    else:
                        meta.pop("name", None)
                if body.get("imageUrl") is not None:
                    url_ = str(body["imageUrl"]).strip()
                    if url_ and not url_.lower().startswith(("https://", "http://")):
                        raise ApplyError("La imagen debe ser un enlace http(s) o un archivo subido")
                    self._drop_image_file(meta)
                    if url_:
                        meta["image"] = url_[:2000]
                    else:
                        meta.pop("image", None)
                if body.get("resetImage"):
                    self._drop_image_file(meta)
                    meta.pop("image", None)
                if not meta:
                    self.app.cfg["games"].pop(appid, None)
                self.app.save_cfg()
                return self._json(200, {"ok": True})
            if parts[1:2] == ["game-remove"] and appid:
                meta = self.app.cfg["games"].get(appid) or {}
                if not meta.get("added"):
                    raise ApplyError("Solo se pueden quitar los juegos añadidos a mano (los instalados se pueden ocultar)")
                name = self.app.display_name(appid)
                self._drop_image_file(meta)
                self.app.cfg["games"].pop(appid, None)
                self.app.save_cfg()
                log(f"Juego quitado de la lista: {name}", "info")
                return self._json(200, {"ok": True})
            if parts[1:2] in (["hide"], ["unhide"]) and appid:
                hidden = self.app.cfg["hidden"]
                if parts[1] == "hide" and appid not in hidden:
                    hidden.append(appid)
                elif parts[1] == "unhide" and appid in hidden:
                    hidden.remove(appid)
                self.app.save_cfg()
                return self._json(200, {"hidden": hidden})
            if parts == ["local", "pick-folder"]:
                return self._json(200, {"path": pick_folder(body.get("initial"))})
            if parts[1:2] == ["custom-add"] and appid:
                pattern = self.app.resolver.portable_pattern(appid, str(body.get("path", "")))
                lst = self.app.cfg["custom"].setdefault(appid, [])
                if pattern in lst:
                    raise ApplyError("Esa ubicación ya está añadida")
                # Comprobar tamaño antes de aceptarla
                _, files = self.app.resolver.expand(appid, {"files": [pattern], "installDir": []})
                size = sum(f["size"] for f in files)
                if size > 2 << 30:
                    raise ApplyError(f"Esa carpeta ocupa {size / (1 << 30):.1f} GB: no parece una carpeta de guardados")
                lst.append(pattern)
                self.app.save_cfg()
                log(f"Ubicación añadida a '{self._game_name(appid)}': {pattern} ({len(files)} archivos)", "info")
                return self._json(200, {"pattern": pattern, "count": len(files), "size": size})
            if parts[1:2] == ["custom-remove"] and appid:
                lst = self.app.cfg["custom"].get(appid, [])
                if body.get("pattern") in lst:
                    lst.remove(body["pattern"])
                    if not lst:
                        self.app.cfg["custom"].pop(appid, None)
                    self.app.save_cfg()
                    log(f"Ubicación quitada de '{self._game_name(appid)}': {body['pattern']}", "info")
                return self._json(200, {"ok": True})
            if parts == ["local", "new-token"]:
                cfg = self.app.cfg
                cfg["token"] = self.app.token = new_token()
                save_config(cfg)
                log("Nuevo código de emparejamiento: introdúcelo en la Deck", "warn")
                return self._json(200, {"token": self.app.token})
            if parts == ["local", "refresh-db"]:
                with self.app.lock:
                    self.app.db.refresh()
                return self._json(200, {"ok": True})
            if parts == ["local", "shutdown"]:
                log("Servidor detenido desde el panel", "warn")
                threading.Thread(target=self.app.server.shutdown, daemon=True).start()
                return self._json(200, {"ok": True})
            if len(parts) == 3 and parts[1] == "open" and parts[2].isdigit():
                _, files = self.app.saves(parts[2])
                if not files:
                    return self._json(404, {"error": "No hay guardados en este PC"})
                folder = os.path.dirname(min((f["path"] for f in files), key=len))
                os.startfile(folder)  # carpeta derivada de los guardados encontrados
                return self._json(200, {"ok": True, "folder": folder})
            if len(parts) == 4 and parts[1] == "restore" and parts[2].isdigit():
                name = urllib.parse.unquote(parts[3])
                res = resolver_mod.restore_backup(os.path.join(BACKUP_ROOT, parts[2]), name)
                log(f"Deshecho desde el panel ({self._game_name(parts[2])}): "
                    f"{res['restored']} restaurados, {res['removed']} eliminados", "undo")
                return self._json(200, res)
            return self._json(404, {"error": "Ruta desconocida"})
        except ApplyError as e:
            return self._json(400, {"error": str(e)})
        except Exception as e:
            log(f"Error: {e!r}", "error")
            return self._json(500, {"error": str(e)})

    def _drop_image_file(self, meta):
        img = meta.get("image") or ""
        if img.startswith("file:"):
            try:
                os.remove(os.path.join(IMAGE_DIR, os.path.basename(img[5:])))
            except OSError:
                pass

    def _upload_image(self, appid):
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0 or length > MAX_IMAGE:
            raise ApplyError("La imagen debe ocupar menos de 8 MB")
        data = self.rfile.read(length)
        kind = sniff_image(data)
        if not kind:
            raise ApplyError("Formato no admitido: usa PNG, JPG, GIF o WEBP")
        os.makedirs(IMAGE_DIR, exist_ok=True)
        meta = self.app.cfg["games"].setdefault(appid, {})
        self._drop_image_file(meta)
        fname = f"{appid}.{kind[0]}"
        with open(os.path.join(IMAGE_DIR, fname), "wb") as f:
            f.write(data)
        meta["image"] = "file:" + fname
        self.app.save_cfg()
        return self._json(200, {"ok": True})

    def _upload(self, appid):
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0 or length > MAX_UPLOAD:
            raise ApplyError("Tamaño de paquete no válido")
        entry = self.app.entry(appid)
        if not entry:
            raise ApplyError("PCGamingWiki no tiene ubicaciones de guardado para este juego")
        fd, tmp = tempfile.mkstemp(suffix=".zip")
        try:
            with os.fdopen(fd, "wb") as f:
                left = length
                while left > 0:
                    chunk = self.rfile.read(min(left, 1 << 16))
                    if not chunk:
                        raise ApplyError("Conexión cortada durante la subida")
                    f.write(chunk)
                    left -= len(chunk)
            res = self.app.resolver.apply_archive(appid, entry, tmp, os.path.join(BACKUP_ROOT, appid))
            log(f"Recibidos de la Deck {res['written']} archivos de '{entry['name']}' "
                f"({res['overwritten']} reemplazados, con copia de seguridad) · "
                f"verificados {res['verified']}/{res['written']}", "recv")
            if res["verifyFailed"]:
                log(f"¡{len(res['verifyFailed'])} archivos no coinciden tras escribir! {res['verifyFailed'][:3]}", "error")
            return self._json(200, res)
        finally:
            os.remove(tmp)

    def _archive(self, appid):
        entry, files = self.app.saves(appid)
        if not entry or not files:
            log(f"La Deck pidió los guardados de {self._game_name(appid)}, pero no hay en este PC", "error")
            return self._json(404, {"error": "No se encontraron guardados en este PC"})
        log(f"La Deck pidió copiar '{entry['name']}': preparando {len(files)} archivos…", "deck")
        fd, tmp = tempfile.mkstemp(suffix=".zip")
        os.close(fd)
        try:
            meta = {"appid": appid, "name": entry["name"], "source": entry["source"],
                    "pcHost": socket.gethostname(), "created": time.time()}
            Resolver.write_zip(files, tmp, meta)
            size = os.path.getsize(tmp)
            self.send_response(200)
            self.send_header("Content-Type", "application/zip")
            self.send_header("Content-Length", str(size))
            self.end_headers()
            with open(tmp, "rb") as f:
                while chunk := f.read(1 << 16):
                    self.wfile.write(chunk)
            log(f"Enviados a la Deck {len(files)} archivos de '{entry['name']}' ({size} bytes)", "send")
        finally:
            os.remove(tmp)


def main():
    # La consola de Windows (cp1252) no puede mostrar nombres como "レイジングループ".
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--bind", default="0.0.0.0")
    ap.add_argument("--refresh", action="store_true", help="forzar descarga del manifiesto")
    ap.add_argument("--check", metavar="APPID", help="mostrar guardados de un juego y salir")
    ap.add_argument("--no-browser", action="store_true", help="no abrir el panel web al arrancar")
    args = ap.parse_args()

    cfg = load_config()
    app = App(cfg, args.port)
    load_extensions(app)
    if args.refresh:
        app.db.refresh()
    if args.check:
        entry, files = app.saves(args.check)
        if not entry:
            print("Sin datos en PCGamingWiki para", args.check)
            return
        print(f"{entry['name']}  [{entry['source']}]  SteamCloud={entry.get('steamCloud')}")
        for p in entry["patterns"]:
            print("  patron:", p)
        for f in files:
            print(f"  {f['token']:>18} | {f['rel']}  ({f['size']} B)")
        return
    Handler.app = app
    panel = f"http://localhost:{args.port}/"
    try:
        srv = ExclusiveServer((args.bind, args.port), Handler)
    except OSError:
        # Probablemente ya esta en marcha: abrir su panel y salir.
        log(f"El puerto {args.port} ya está en uso (¿el servidor ya está abierto?)")
        if not args.no_browser:
            webbrowser.open(panel)
        return
    srv.daemon_threads = True
    app.server = srv
    log(f"Servidor iniciado · IP {', '.join(lan_ips())} · puerto {args.port}", "info")
    log(f"Panel: {panel}   Código: {app.token}   (Ctrl+C para salir)")
    def preload():
        with app.lock:
            app.db.load()
    threading.Thread(target=preload, daemon=True).start()
    if not args.no_browser:
        threading.Timer(0.6, lambda: webbrowser.open(panel)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
