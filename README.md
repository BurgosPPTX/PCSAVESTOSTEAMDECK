# PC Saves to Deck

> [!WARNING]
> **Proyecto "vibecodeado".** Prácticamente todo el código lo escribió una IA (Claude) a partir de
> instrucciones en lenguaje natural, con revisión humana limitada. Se probó sobre todo con un PC
> y una Steam Deck *simulados*, no a fondo en hardware real.
>
> Puede tener errores que afecten a tus partidas. Antes de usarlo, **haz copia de seguridad de tus
> guardados**. El plugin y el servidor guardan una copia antes de sobrescribir y permiten
> deshacer, pero no confíes solo en eso. Úsalo bajo tu propia responsabilidad (ver la
> [licencia](LICENSE)).

Plugin de [Decky Loader](https://decky.xyz) para copiar los guardados de un juego de Steam
entre tu **PC con Windows** y la **Steam Deck / SteamOS**, en los dos sentidos: **PC → Deck** y
**Deck → PC**. Las ubicaciones de los guardados salen de **PCGamingWiki**.

```
 PC (Windows)                                   Steam Deck
 ┌──────────────────────────────┐   LAN/HTTP   ┌─────────────────────────────┐
 │ pc-companion/pcsaves_server  │ ◄──────────► │ Plugin Decky                │
 │  · PCGamingWiki → patrones   │  código de   │  · elige juego              │
 │  · busca archivos en el PC   │ emparejamiento│  · traduce rutas a Proton   │
 │  · los empaqueta en un .zip  │              │  · copia + backup + deshacer│
 └──────────────────────────────┘              └─────────────────────────────┘
```

## Cómo se localizan los guardados

1. **Manifiesto de Ludusavi** (fuente principal). Se genera a partir de las tablas
   *"Save game data location"* de PCGamingWiki y está indexado por Steam AppID.
   Se descarga una vez (~17 MB), se indexa y se cachea durante 7 días en
   `%LOCALAPPDATA%\PCSavesToDeck\cache`.
2. **API de PCGamingWiki** (respaldo, para juegos que no están en el manifiesto). Lee la
   plantilla `{{Game data/saves|Windows|...}}` de la página del juego. La API suele estar
   detrás de una comprobación antibots de Cloudflare: si responde con un bloqueo, se omite
   este paso.

Solo se copian las entradas etiquetadas como `save`; la configuración no se copia.

## Traducción de rutas PC → Deck

| Marcador (PC)                     | Destino en la Deck |
|-----------------------------------|--------------------|
| `%APPDATA%`                       | `compatdata/<appid>/pfx/drive_c/users/steamuser/AppData/Roaming` |
| `%LOCALAPPDATA%`                  | `…/steamuser/AppData/Local` |
| `AppData\LocalLow`                | `…/steamuser/AppData/LocalLow` |
| Documentos (también si están en OneDrive) | `…/steamuser/Documents` |
| `Saved Games`                     | `…/steamuser/Saved Games` |
| `%PUBLIC%`, `%PROGRAMDATA%`       | `…/drive_c/users/Public`, `…/drive_c/ProgramData` |
| `Steam\userdata\<id>\<appid>`     | `~/.local/share/Steam/userdata/<id de la Deck>/<appid>` |
| Carpeta del juego                 | Carpeta de instalación en la Deck (también en la microSD) |

Las carpetas que ya existen se reutilizan aunque cambien las mayúsculas, porque Wine no distingue
mayúsculas y minúsculas.

## Instalación

### 1. En el PC (Windows, Python 3.8+)

No hace falta instalar dependencias: todo usa la librería estándar.

Haz doble clic en **`iniciar.bat`**. El servidor arranca sin ventana de consola y abre en tu
navegador el **panel web** `http://localhost:8765/`, que muestra:

- la **IP**, el **puerto** y el **código de emparejamiento** (haz clic en un valor para copiarlo),
  y un botón para generar un código nuevo;
- si la **Deck está conectada** y cuándo se comunicó por última vez;
- tus **juegos de Steam** con portada, número de archivos de guardado, tamaño y fecha. También un
  botón para **abrir la carpeta** de guardados y otro para ver las **copias de seguridad** y
  deshacerlas;
- la **actividad en vivo**: consultas de la Deck, envíos, recepciones y deshacer;
- botones para **actualizar la base de datos** de PCGamingWiki y **detener** el servidor.

Haz **clic derecho sobre un juego** para ver más opciones:

- **Ocultar juego**: desaparece del panel y de la lista de la Deck. Útil para herramientas como
  Lossless Scaling. Con **Mostrar ocultos** puedes verlos otra vez y volver a mostrarlos.
- **Añadir ubicación de guardado…**: para juegos que PCGamingWiki no tiene, o si falta alguna
  carpeta. Escribe la ruta (admite variables como `%APPDATA%`) o pulsa **Examinar…** para
  elegirla. Se guarda como ruta portable, por ejemplo `<winAppData>/Estudio/Juego`, y funciona en
  los dos sentidos. Debe estar dentro de tu perfil de usuario, de `Steam\userdata` o de la carpeta
  del juego, que son las carpetas que también existen en la Deck. No se aceptan carpetas
  demasiado generales (como `AppData` entera) ni de más de 2 GB.
- **Editar nombre e imagen…**: cambia el nombre (también en la lista de la Deck) y la portada.
  Puedes poner un enlace `https://…` o subir un archivo PNG, JPG, GIF o WEBP de hasta 8 MB.
  **Usar portada de Steam** y **Restablecer nombre original** deshacen los cambios.
- **Quitar de la lista**: solo para juegos añadidos a mano. Los instalados se pueden ocultar.
- **Abrir carpeta de guardados** y **Ver en PCGamingWiki**.

Con **＋ Añadir juego** puedes añadir un juego de Steam que no está instalado en este PC, por
ejemplo porque lo desinstalaste pero sus guardados siguen aquí. Búscalo por nombre entre los
juegos que conoce PCGamingWiki o escribe su AppID. Al añadirlo se abre el editor de nombre e
imagen. Las imágenes subidas se guardan en `%LOCALAPPDATA%\PCSavesToDeck\images\`.

Los juegos ocultos y las ubicaciones personalizadas se guardan en
`%LOCALAPPDATA%\PCSavesToDeck\config.json`.

El panel solo se puede abrir desde el propio PC. Desde otro equipo de la red responde con un
error 403. Si el servidor ya está en marcha, abrir `iniciar.bat` otra vez solo abre el panel.

Si prefieres ver el registro en una consola, usa `iniciar-con-consola.bat`, o ejecuta:

```powershell
python pc-companion\pcsaves_server.py
```

La primera vez, Windows preguntará si quieres permitir el acceso a la red: permítelo solo en
**redes privadas**.

Para comprobar qué encontraría para un juego sin arrancar el servidor:

```powershell
python pcsaves_server.py --check 1091500
```

Opciones: `--port N`, `--refresh` (vuelve a descargar el manifiesto), `--bind IP`,
`--no-browser` (no abre el panel al arrancar).

### 2. En la Steam Deck

Compila el plugin (en el PC o en la Deck):

```powershell
cd decky-plugin
pnpm install
pnpm build
python package.py
```

Esto genera `decky-plugin/out/PC Saves to Deck.zip`. En la Deck, ve a *Decky → Ajustes →
Desarrollador* e instálalo con **Install plugin from ZIP**. También puedes copiar la carpeta
descomprimida en `~/homebrew/plugins/`.

## Uso

1. Abre el menú de acceso rápido (`…`) → Decky → **PC Saves to Deck**.
2. Introduce la IP, el puerto y el código, y pulsa **Guardar y probar**.
3. Elige el juego. Aparecen primero los que están instalados en los dos sitios.
4. La vista previa muestra, para el **PC** y para la **Deck**, cuántos archivos hay, cuánto ocupan
   y la fecha del más reciente. Así sabes qué lado tiene la partida más nueva.
5. Pulsa **PC → Deck** o **Deck → PC**. Si vas a sobrescribir guardados más recientes, el
   diálogo de confirmación te avisa.
6. Antes de escribir, el lado que recibe guarda una copia de seguridad:
   - en la Deck, en `~/homebrew/data/PC Saves to Deck/backups/<appid>/`;
   - en el PC, en `%LOCALAPPDATA%\PCSavesToDeck\backups\<appid>\`.

   Los botones **Deshacer en Deck** y **Deshacer en PC** restauran los archivos anteriores y
   borran los que se añadieron.

Para saber si la copia se hizo, mira la **Actividad** del panel web del PC. Debe aparecer
"Enviados a la Deck…" (PC → Deck) o "Recibidos de la Deck…" (Deck → PC), con un aviso emergente.
En la Deck aparece
**"Última operación: ✔ …"**.

### Juegos no-Steam (accesos directos)

Se detectan automáticamente los juegos añadidos a Steam como acceso directo (emuladores, juegos
de GOG/Epic…), tanto en el PC como en la Deck. Se leen de `userdata/<cuenta>/config/shortcuts.vdf`
y aparecen con la marca **⧉**.

- **Dónde guardan:** como no tienen AppID de Steam, se buscan **por nombre** en PCGamingWiki; por
  ejemplo, "Cemu" → `<base>/mlc01/usr/save`. `<base>` es la carpeta de inicio del acceso directo
  en cada equipo. Si no aparece, añade la ubicación a mano desde el panel del PC (clic derecho).
- **Emparejamiento:** Steam da a cada acceso directo un id distinto en cada equipo, así que el
  plugin empareja el del PC con el de la Deck **por nombre**. Si se llaman distinto, elige en la
  Deck **Juego del PC** para vincularlos a mano. También puedes cambiar el nombre en el panel del
  PC para que coincidan.
- **Proton:** si el acceso directo usa Proton en la Deck, las rutas de Windows (`AppData`,
  `Documentos`…) se traducen a su prefijo `compatdata/<id>`. Las rutas dentro de la carpeta del
  juego (`<base>`) funcionan también con versiones nativas de Linux, si usan la misma estructura
  de carpetas.

### Verificar que hay los mismos archivos

- **Verificar que coinciden** (en la Deck): compara archivo por archivo, con SHA-256, los
  guardados del PC y de la Deck. Indica cuántos son idénticos, cuáles son distintos y cuáles
  están solo en un lado. El resultado también aparece en la actividad del panel del PC.
- **Después de cada copia** en cualquier sentido, el equipo que recibe comprueba que cada archivo
  escrito es idéntico al enviado ("verificados N/N ✔"). Si alguno no coincide, se avisa.

### Deck → PC

La Deck busca los guardados con los mismos patrones de PCGamingWiki, traducidos a su prefijo de
Proton, y sin distinguir mayúsculas y minúsculas, como hace Windows. Después el PC los escribe en
sus carpetas reales, incluidos Documentos en OneDrive y `Steam\userdata\<tu cuenta>`. Si un
guardado está en la carpeta del juego (`<base>`), el juego tiene que estar instalado en el PC.

### Requisitos y avisos

- **El juego debe haberse abierto al menos una vez en la Deck**, para que exista su prefijo de
  Proton. Si el juego es nativo de Linux, fuerza Proton en *Propiedades → Compatibilidad*. Los
  guardados de un juego nativo usan otras rutas y esta versión no los traduce.
- **Steam Cloud**: si el juego lo usa, normalmente no necesitas este plugin. Si lo usas, al abrir
  el juego Steam puede detectar un conflicto: elige la versión **local**.
- Algunos juegos guardan en una subcarpeta con tu SteamID (por ejemplo, Elden Ring u Horizon).
  Se copia tal cual, así que funciona si usas la misma cuenta de Steam en el PC y en la Deck.
- Los guardados que están en el registro de Windows (`HKCU\…`) no se copian.
- Cierra el juego en los dos equipos antes de copiar.

## Seguridad

- El servidor del PC solo atiende a quien envía el código de emparejamiento. Solo **envía**
  archivos que coinciden con las rutas de guardado del juego según PCGamingWiki.
- Al **recibir** desde la Deck, el PC comprueba cada archivo y rechaza el paquete entero si alguna
  ruta no encaja con las ubicaciones de guardado de ese juego. También rechaza las rutas con
  `..`, las absolutas y los paquetes de más de 4 GB.
- Úsalo solo en tu red local. No abras el puerto a Internet. El tráfico va por HTTP sin cifrar.
- El código está en `%LOCALAPPDATA%\PCSavesToDeck\config.json`. Borra ese archivo para generar
  uno nuevo.

## Estructura

```
pc-companion/       servidor para Windows (Python, librería estándar)
  pcsaves_server.py   servidor HTTP + CLI
  savedb.py           manifiesto PCGW/Ludusavi, YAML mínimo, respaldo con la API de PCGW
  resolver.py         expande patrones y los convierte a rutas portables
  steam_windows.py    Steam, bibliotecas, accesos directos, carpetas conocidas (OneDrive)
  vdf.py              lector de VDF de Valve (texto y binario: shortcuts.vdf)
  web/index.html      panel web local
  iniciar.bat         arranca el servidor sin consola y abre el panel
decky-plugin/       plugin de Decky
  main.py             backend (llamadas desde la UI)
  py_modules/deck_paths.py  traducción a Proton, backup y restauración
  src/index.tsx       interfaz (@decky/ui)
  package.py          genera out/PC Saves to Deck.zip
```

### Extensiones opcionales

El servidor del PC carga los módulos `pc-companion/ext_*.py` que haya, y el panel carga los
scripts de `pc-companion/web/ext/*.js`. Así se pueden añadir funciones propias sin tocar el núcleo.
Una extensión de Python puede definir `setup(app, ctx)` y los ganchos `handle_get`,
`handle_local_get` y `handle_local_post`. Un script del panel puede añadir entradas al menú de
clic derecho con `ctxExtras.push({icon, label, enabled, run})`.

## Licencia

Código: BSD-3-Clause. Los datos de ubicación provienen de PCGamingWiki (CC BY-NC-SA 3.0) a través
de [ludusavi-manifest](https://github.com/mtkennerly/ludusavi-manifest).
