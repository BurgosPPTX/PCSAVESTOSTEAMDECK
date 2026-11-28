"""Empaqueta el plugin en out/PC Saves to Deck.zip (instalable desde Decky en modo desarrollador)."""
import os
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
NAME = "PC Saves to Deck"
FILES = ["main.py", "plugin.json", "package.json", "LICENSE", "dist/index.js"]

if not os.path.exists(os.path.join(HERE, "dist", "index.js")):
    raise SystemExit("Primero ejecuta: pnpm install && pnpm build")
os.makedirs(os.path.join(HERE, "out"), exist_ok=True)
out = os.path.join(HERE, "out", NAME + ".zip")
with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
    for f in FILES:
        if os.path.exists(os.path.join(HERE, f)):
            z.write(os.path.join(HERE, f), f"{NAME}/{f}")
    for dp, dirs, fs in os.walk(os.path.join(HERE, "py_modules")):
        dirs[:] = [d for d in dirs if d != "__pycache__"]
        for f in fs:
            full = os.path.join(dp, f)
            z.write(full, f"{NAME}/" + os.path.relpath(full, HERE).replace(os.sep, "/"))
print("Creado:", out)
