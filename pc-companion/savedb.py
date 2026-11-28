"""Base de datos de ubicaciones de guardado basada en PCGamingWiki.

Fuente principal: el manifiesto de Ludusavi, generado a partir de las tablas
"Save game data location" de PCGamingWiki e indexado por Steam AppID.
Respaldo: la API de PCGamingWiki (puede estar bloqueada por Cloudflare).

Las rutas se expresan con marcadores al estilo Ludusavi:
  <base> <game> <root> <storeUserId> <storeGameId> <home> <winAppData>
  <winLocalAppData> <winLocalAppDataLow> <winDocuments> <winPublic>
  <winProgramData> <winDir> <osUserName> <xdgData> <xdgConfig>
"""

import json
import os
import re
import time
import urllib.parse
import urllib.request

MANIFEST_URL = "https://raw.githubusercontent.com/mtkennerly/ludusavi-manifest/master/data/manifest.yaml"
PCGW_API = "https://www.pcgamingwiki.com/w/api.php"
USER_AGENT = "pcsaves-to-deck/0.1 (+https://github.com/)"
INDEX_VERSION = 2
MAX_AGE = 7 * 24 * 3600


# --------------------------------------------------------------------------
# YAML minimo: suficiente para el formato regular que genera ludusavi-manifest
# (mapas y listas por indentacion, escalares simples o entrecomillados, {} y []).
# --------------------------------------------------------------------------

def _scalar(s):
    s = s.strip()
    if not s:
        return None
    if s[0] == '"':
        try:
            return json.loads(s)
        except ValueError:
            return s[1:-1]
    if s[0] == "'":
        return s[1:-1].replace("''", "'")
    if s == "{}":
        return {}
    if s == "[]":
        return []
    if s in ("true", "false"):
        return s == "true"
    if s in ("null", "~"):
        return None
    if re.fullmatch(r"-?\d+", s):
        return int(s)
    return s


def _split_key(text):
    """Devuelve (clave, resto) si la linea es 'clave: valor', o None."""
    if text[0] in "\"'":
        q = text[0]
        i = 1
        while i < len(text):
            c = text[i]
            if q == '"' and c == "\\":
                i += 2
                continue
            if c == q:
                if q == "'" and i + 1 < len(text) and text[i + 1] == "'":
                    i += 2
                    continue
                break
            i += 1
        rest = text[i + 1:]
        if rest.startswith(":") and (len(rest) == 1 or rest[1] == " "):
            return _scalar(text[: i + 1]), rest[1:].strip()
        return None
    idx = text.find(": ")
    if idx > 0:
        return text[:idx], text[idx + 2:].strip()
    if text.endswith(":"):
        return text[:-1], ""
    return None


def yaml_loads(text):
    lines = []
    for raw in text.splitlines():
        stripped = raw.strip()
        if not stripped or stripped.startswith("#") or stripped == "---":
            continue
        lines.append([len(raw) - len(raw.lstrip(" ")), stripped])
    pos = [0]

    def block(indent):
        if lines[pos[0]][1].startswith("- ") or lines[pos[0]][1] == "-":
            return seq(indent)
        return mapping(indent)

    def child_value(parent_indent):
        if pos[0] >= len(lines):
            return None
        ind, txt = lines[pos[0]]
        if ind > parent_indent or (ind == parent_indent and txt.startswith("- ")):
            return block(ind)
        return None

    def mapping(indent):
        out = {}
        while pos[0] < len(lines):
            ind, txt = lines[pos[0]]
            if ind != indent or txt.startswith("- "):
                break
            kv = _split_key(txt)
            pos[0] += 1
            if kv is None:
                continue
            k, rest = kv
            out[k] = _scalar(rest) if rest else child_value(indent)
        return out

    def seq(indent):
        out = []
        while pos[0] < len(lines):
            ind, txt = lines[pos[0]]
            if ind != indent or not (txt.startswith("- ") or txt == "-"):
                break
            item = txt[2:].strip()
            if not item:
                pos[0] += 1
                out.append(child_value(indent))
            elif _split_key(item) is not None:
                lines[pos[0]] = [indent + 2, item]
                out.append(mapping(indent + 2))
            else:
                pos[0] += 1
                out.append(_scalar(item))
        return out

    return block(lines[0][0]) if lines else {}


# --------------------------------------------------------------------------
# Indice por Steam AppID
# --------------------------------------------------------------------------

def _applies_windows_steam(conds):
    if not conds:
        return True
    for c in conds:
        c = c or {}
        if c.get("os") in (None, "windows") and c.get("store") in (None, "steam"):
            return True
    return False


def norm_name(name):
    """Nombre normalizado para comparar juegos (sin mayusculas, simbolos ni espacios)."""
    return re.sub(r"[\W_]+", "", (name or "").lower().replace("™", "").replace("®", ""))


def _applies_windows(conds):
    if not conds:
        return True
    return any((c or {}).get("os") in (None, "windows") for c in conds)


def _save_files(game, cond_check):
    files = []
    for path, meta in (game.get("files") or {}).items():
        meta = meta or {}
        tags = meta.get("tags") or []
        if tags and "save" not in tags:
            continue  # solo guardados (no config ni logs)
        if not cond_check(meta.get("when")):
            continue
        files.append(path)
    return files


def build_index(manifest):
    """Devuelve (por Steam AppID, por nombre normalizado)."""
    index = {}
    names = {}
    aliases = {}
    for name, game in manifest.items():
        if not isinstance(game, dict):
            continue
        if game.get("alias"):
            aliases[norm_name(name)] = norm_name(game["alias"])
            continue
        steam = game.get("steam") or {}
        appid = steam.get("id") if isinstance(steam, dict) else None
        cloud = game.get("cloud") or {}
        install_dirs = list((game.get("installDir") or {}).keys())
        if appid:
            index[str(appid)] = {
                "name": name, "installDir": install_dirs,
                "files": _save_files(game, _applies_windows_steam),
                "steamCloud": bool(cloud.get("steam")),
            }
        # Para accesos directos (juegos no-Steam): por nombre, cualquier tienda
        files = _save_files(game, _applies_windows)
        if files:
            names[norm_name(name)] = {"name": name, "installDir": install_dirs, "files": files,
                                      "steamCloud": False}
    for alias, target in aliases.items():
        if target in names and alias not in names:
            names[alias] = names[target]
    return index, names


class SaveDB:
    def __init__(self, cache_dir, log=print, quiet_log=print):
        self.cache_dir = cache_dir
        self.log = log              # mensajes importantes (descarga del indice)
        self.quiet_log = quiet_log  # detalles (respaldo de la API de PCGW)
        self._pcgw_cache = {}
        self._pcgw_down = False
        os.makedirs(cache_dir, exist_ok=True)
        self.index_path = os.path.join(cache_dir, "index.json")
        self.index = None

    def _download_manifest(self):
        self.log("Descargando manifiesto (datos de PCGamingWiki via Ludusavi)...")
        req = urllib.request.Request(MANIFEST_URL, headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(req, timeout=120) as r:
            return r.read().decode("utf-8")

    def refresh(self):
        t0 = time.time()
        text = self._download_manifest()
        manifest = yaml_loads(text)
        index, names = build_index(manifest)
        data = {"version": INDEX_VERSION, "created": time.time(), "games": index, "names": names}
        tmp = self.index_path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f)
        os.replace(tmp, self.index_path)
        self.index = data
        self.log(f"Indice listo: {len(index)} juegos de Steam ({time.time() - t0:.1f}s)")

    def load(self):
        if self.index is not None:
            return
        try:
            with open(self.index_path, encoding="utf-8") as f:
                data = json.load(f)
            if data.get("version") == INDEX_VERSION:
                self.index = data
        except (OSError, ValueError):
            pass
        stale = self.index is None or time.time() - self.index["created"] > MAX_AGE
        if stale:
            try:
                self.refresh()
            except Exception as e:  # sin red: usar lo que haya
                self.log(f"No se pudo actualizar el manifiesto: {e}")
                if self.index is None:
                    self.index = {"version": INDEX_VERSION, "created": 0, "games": {}, "names": {}}

    def lookup_name(self, *names):
        """Busca por nombre (para accesos directos de juegos no-Steam)."""
        self.load()
        for n in names:
            entry = self.index.get("names", {}).get(norm_name(n))
            if entry:
                return dict(entry, source=f"PCGamingWiki por nombre («{entry['name']}»)")
        return None

    def lookup(self, appid):
        """Devuelve {name, files, steamCloud, source} o None."""
        self.load()
        if int(appid) >= 1 << 31:  # acceso directo no-Steam: no tiene pagina por AppID
            return None
        entry = self.index["games"].get(str(appid))
        if entry and entry["files"]:
            return dict(entry, source="PCGamingWiki (manifiesto Ludusavi)")
        pcgw = None
        if not self._pcgw_down:
            if str(appid) not in self._pcgw_cache:
                try:
                    self._pcgw_cache[str(appid)] = pcgw_lookup(appid, self.quiet_log, raise_on_error=True)
                except Exception as e:
                    # Probablemente bloqueada por Cloudflare: no reintentar en esta sesion.
                    self._pcgw_down = True
                    self.quiet_log(f"API de PCGamingWiki no disponible ({e.__class__.__name__}); se omite el respaldo")
            pcgw = self._pcgw_cache.get(str(appid))
        if pcgw:
            return pcgw
        if entry:
            return dict(entry, source="PCGamingWiki (manifiesto Ludusavi)")
        return None


# --------------------------------------------------------------------------
# Respaldo: API de PCGamingWiki, plantilla {{Game data/saves|Windows|...}}
# --------------------------------------------------------------------------

_PCGW_MAP = {
    "game": "<base>",
    "steam": "<root>",
    "uid": "<storeUserId>",
    "userprofile": "<home>",
    "userprofile\\documents": "<winDocuments>",
    "userprofile\\appdata\\locallow": "<winLocalAppDataLow>",
    "appdata": "<winAppData>",
    "localappdata": "<winLocalAppData>",
    "public": "<winPublic>",
    "allusersprofile": "<winProgramData>",
    "programdata": "<winProgramData>",
    "windir": "<winDir>",
    "username": "<osUserName>",
}


def _pcgw_get(params):
    url = PCGW_API + "?" + urllib.parse.urlencode(dict(params, format="json"))
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.loads(r.read().decode("utf-8"))


def pcgw_template_to_path(raw):
    """Convierte '{{p|appdata}}\\Foo\\Bar' en '<winAppData>/Foo/Bar' (o None)."""
    raw = re.sub(r"<ref[^>]*>.*?</ref>|<ref[^>]*/>", "", raw, flags=re.S)
    raw = re.sub(r"</?code>|'''?", "", raw)
    bad = []

    def repl(m):
        key = m.group(1).strip().lower()
        if key in _PCGW_MAP:
            return _PCGW_MAP[key]
        bad.append(key)
        return ""

    path = re.sub(r"\{\{\s*p\s*\|\s*([^}]+?)\s*\}\}", repl, raw, flags=re.I)
    path = re.sub(r"\{\{[^}]*\}\}", "", path).strip()
    if bad or not path.startswith("<") or "hkey" in path.lower():
        return None
    return path.replace("\\", "/").rstrip("/")


def pcgw_lookup(appid, log=print, raise_on_error=False):
    try:
        res = _pcgw_get({
            "action": "cargoquery",
            "tables": "Infobox_game",
            "fields": "Infobox_game._pageName=Page",
            "where": f'Infobox_game.Steam_AppID HOLDS "{int(appid)}"',
        })
        rows = res.get("cargoquery") or []
        if not rows:
            return None
        page = rows[0]["title"]["Page"]
        wt = _pcgw_get({"action": "parse", "page": page, "prop": "wikitext", "formatversion": 2})
        text = wt["parse"]["wikitext"]
    except Exception as e:
        if raise_on_error:
            raise
        log(f"API de PCGamingWiki no disponible ({e.__class__.__name__}); se omite el respaldo")
        return None
    files = []
    for m in re.finditer(r"\{\{\s*Game data/saves\s*\|\s*(Windows|Steam)\s*\|(.*?)\}\}\s*$", text, re.M | re.I):
        for part in re.split(r"<br\s*/?>", m.group(2)):
            p = pcgw_template_to_path(part)
            if p:
                files.append(p)
    if not files:
        return None
    return {"name": page, "installDir": [], "files": files, "steamCloud": False,
            "source": "PCGamingWiki (API)"}
