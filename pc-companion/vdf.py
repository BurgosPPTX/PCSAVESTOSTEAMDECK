"""Parser minimo de VDF/ACF de Valve (formato texto), solo libreria estandar."""

import re

_TOKEN = re.compile(r'"((?:[^"\\]|\\.)*)"|([{}])|(//[^\n]*)')


def loads(text):
    root = {}
    stack = [root]
    key = None
    for m in _TOKEN.finditer(text):
        quoted, brace, comment = m.groups()
        if comment is not None:
            continue
        if brace == "{":
            child = {}
            stack[-1][key if key is not None else ""] = child
            stack.append(child)
            key = None
        elif brace == "}":
            if len(stack) > 1:
                stack.pop()
            key = None
        else:
            value = quoted.replace('\\"', '"').replace("\\\\", "\\")
            if key is None:
                key = value
            else:
                stack[-1][key] = value
                key = None
    return root


def load(path):
    with open(path, encoding="utf-8", errors="replace") as f:
        return loads(f.read())


def get_ci(d, key, default=None):
    """Acceso sin distinguir mayusculas (VDF no es consistente)."""
    if not isinstance(d, dict):
        return default
    if key in d:
        return d[key]
    low = key.lower()
    for k, v in d.items():
        if k.lower() == low:
            return v
    return default


# ------------------------------------------------------------ VDF binario ---
# Formato de shortcuts.vdf: 0x00 = mapa, 0x01 = texto, 0x02 = entero 32 bits,
# 0x07 = entero 64 bits, 0x08 = fin de mapa.

def loads_binary(data):
    import struct
    pos = 0

    def cstr():
        nonlocal pos
        end = data.index(b"\x00", pos)
        s = data[pos:end].decode("utf-8", errors="replace")
        pos = end + 1
        return s

    def parse_map():
        nonlocal pos
        out = {}
        while pos < len(data):
            t = data[pos]
            pos += 1
            if t == 0x08:
                return out
            key = cstr()
            if t == 0x00:
                out[key] = parse_map()
            elif t == 0x01:
                out[key] = cstr()
            elif t == 0x02:
                out[key] = struct.unpack_from("<i", data, pos)[0]
                pos += 4
            elif t == 0x07:
                out[key] = struct.unpack_from("<Q", data, pos)[0]
                pos += 8
            else:
                raise ValueError(f"Tipo VDF binario desconocido {t:#x} en {pos}")
        return out

    return parse_map()


def load_binary(path):
    with open(path, "rb") as f:
        return loads_binary(f.read())


def read_shortcuts(path):
    """Accesos directos de juegos no-Steam: [{appid, name, exe, startdir}]."""
    try:
        data = load_binary(path)
    except (OSError, ValueError, IndexError):
        return []
    out = []
    for sc in (get_ci(data, "shortcuts", {}) or {}).values():
        if not isinstance(sc, dict):
            continue
        appid = get_ci(sc, "appid")
        name = get_ci(sc, "AppName") or ""
        if appid is None or not name:
            continue
        out.append({
            "appid": str(appid & 0xFFFFFFFF),
            "name": name,
            "exe": (get_ci(sc, "Exe") or "").strip('"'),
            "startdir": (get_ci(sc, "StartDir") or "").strip('"'),
        })
    return out
