#!/usr/bin/env bash
# Instalador de Dictado para Linux Mint (sin sudo; las deps de sistema las instalas tú con apt).
# Uso: bash instalar-dictado.sh     (crea venv, autoarranque, entrada de menú e atajo Ctrl+Alt+D)
set -euo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$DIR"

echo "==> Comprobando dependencias del sistema"
missing=()
if ! python3 -c 'import gi; gi.require_version("Gtk", "3.0"); from gi.repository import Gtk' >/dev/null 2>&1; then
  missing+=("python3-gi")
fi
command -v parecord >/dev/null || command -v ffmpeg >/dev/null || command -v arecord >/dev/null || missing+=("pulseaudio-utils (o ffmpeg/arecord)")
command -v espeak-ng >/dev/null || command -v spd-say >/dev/null || echo "   (opcional) espeak-ng: sudo apt install espeak-ng   → voz local gratis"

if [ "${#missing[@]}" -gt 0 ]; then
  echo "Faltan paquetes del sistema. Ejecuta:"
  echo "  sudo apt install python3-gi python3-gi-cairo gir1.2-gtk-3.0 gir1.2-ayatanaappindicator3-0.1 ffmpeg pulseaudio-utils espeak-ng python3-venv python3-xlib libnotify-bin xdotool"
  exit 1
else
  echo "    GTK3 y grabador de audio: OK"
fi

echo "==> Entorno Python (venv con acceso a gi del sistema)"
PY="${PYTHON_BIN:-python3}"
if [ ! -x .venv/bin/python ]; then
  "$PY" -m venv --system-site-packages .venv
fi
if ! .venv/bin/python -m pip --version >/dev/null 2>&1; then
  .venv/bin/python -m ensurepip --upgrade >/dev/null 2>&1 || true
fi
if .venv/bin/python -m pip --version >/dev/null 2>&1; then
  .venv/bin/python -m pip install --quiet --upgrade pip >/dev/null 2>&1 || true
  .venv/bin/python -m pip install --quiet -r requirements.txt
elif command -v uv >/dev/null 2>&1; then
  uv pip install --python .venv/bin/python --quiet -r requirements.txt
else
  echo "No hay pip en el venv ni uv en el sistema. Instala python3-venv y repite." >&2
  exit 1
fi

echo "==> Configuración inicial"
.venv/bin/python dictado.py --config
chmod +x dictado-toggle

echo "==> Arranque automático al iniciar sesión"
mkdir -p "$HOME/.config/autostart"
cat > "$HOME/.config/autostart/dictado.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=DictaSTT
Comment=Dictado por voz
Exec="$DIR/.venv/bin/python" "$DIR/dictado.py"
Icon=audio-input-microphone
Terminal=false
X-GNOME-Autostart-enabled=true
X-GNOME-Autostart-Delay=5
EOF
echo "    $HOME/.config/autostart/dictado.desktop"

echo "==> Icono y entrada en el menú de aplicaciones"
ICON_DIR="$HOME/.local/share/icons/hicolor/scalable/apps"
APPS_DIR="$HOME/.local/share/applications"
mkdir -p "$ICON_DIR" "$APPS_DIR"
if [ -f "$DIR/dictado.svg" ]; then
  install -m 644 "$DIR/dictado.svg" "$ICON_DIR/dictado.svg"
  ICON="$ICON_DIR/dictado.svg"
else
  ICON="audio-input-microphone"
fi
cat > "$APPS_DIR/dictado.desktop" <<EOF
[Desktop Entry]
Type=Application
Version=1.0
Name=DictaSTT
GenericName=Dictado por voz
Comment=Habla y obtén el texto (STT local) o una respuesta del LLM
Exec="$DIR/.venv/bin/python" "$DIR/dictado.py"
Icon=$ICON
Terminal=false
Categories=Utility;
Keywords=dictado;voz;whisper;stt;speech;
StartupNotify=false
StartupWMClass=DictaSTT
EOF
chmod 644 "$APPS_DIR/dictado.desktop"
command -v update-desktop-database >/dev/null && update-desktop-database "$APPS_DIR" >/dev/null 2>&1 || true
gtk-update-icon-cache -f -t "$HOME/.local/share/icons/hicolor" >/dev/null 2>&1 || true
echo "    $APPS_DIR/dictado.desktop ($ICON)"

echo "==> Atajos globales en Cinnamon"
if command -v gsettings >/dev/null; then
  # Cinnamon exige IDs con formato custom<N> en custom-list; cualquier otro nombre
  # rompe "Añadir atajo personalizado" en KeybindingTable.py (ValueError en int()).
  python3 - "$DIR" <<'PY'
import ast, re, subprocess, sys

DIR = sys.argv[1]
PARENT = "org.cinnamon.desktop.keybindings"
SCHEMA_BASE = "org.cinnamon.desktop.keybindings.custom-keybinding"
PATH_BASE = "/org/cinnamon/desktop/keybindings/custom-keybindings"

ATAJOS = [
    ("DictaSTT",             ("Dictado",),             f'"{DIR}/dictado-toggle"',                           "<Ctrl><Alt>d"),
    ("DictaSTT: solo texto", (),                       f'"{DIR}/dictado-toggle" --mode transcribe',         "<Ctrl><Alt>s"),
    ("DictaSTT: responder",  (),                       f'"{DIR}/dictado-toggle" --mode answer',             "<Ctrl><Alt>a"),
    ("DictaSTT: deshacer",   ("Dictado: deshacer",),   f'"{DIR}/.venv/bin/python" "{DIR}/dictado.py" --undo',   "<Ctrl><Alt>u"),
    ("DictaSTT: repetir",    ("Dictado: repetir",),    f'"{DIR}/.venv/bin/python" "{DIR}/dictado.py" --repeat', "<Ctrl><Alt>r"),
]

def gs_get(schema, key):
    r = subprocess.run(["gsettings", "get", schema, key], capture_output=True, text=True)
    return r.stdout.strip() if r.returncode == 0 else ""

def gvariant_str(s):
    return "'" + s.replace("\\", "\\\\").replace("'", "\\'") + "'"

def gs_set(schema, key, value):
    if key in ("name", "command"):
        value = gvariant_str(value)
    subprocess.run(["gsettings", "set", schema, key, value], check=True)

cur = gs_get(PARENT, "custom-list")
if cur.startswith("@as "):
    cur = cur[4:].strip()
items = ast.literal_eval(cur) if cur.startswith("[") else []

# Limpiar entradas antiguas con nombre no numérico (dictado, dictado-undo, etc.)
cleaned = []
removed = []
for entry in items:
    if entry.startswith("dictado"):
        removed.append(entry)
    else:
        cleaned.append(entry)
for entry in removed:
    subprocess.run(["gsettings", "reset-recursively", f"{SCHEMA_BASE}:{PATH_BASE}/{entry}/"], check=False)
    print(f"    migrada entrada heredada: {entry}")

items = cleaned

# Mapear nombre actual -> ID custom<N> existente para actualizar sin duplicar
used_nums = set()
existing_by_name = {}
for entry in items:
    m = re.fullmatch(r"custom(\d+)", entry)
    if m:
        used_nums.add(int(m.group(1)))
    raw_name = gs_get(f"{SCHEMA_BASE}:{PATH_BASE}/{entry}/", "name")
    try:
        name = ast.literal_eval(raw_name)
    except Exception:
        name = raw_name.strip("'\"")
    if name:
        existing_by_name[name] = entry

def next_custom_id():
    i = 0
    while i in used_nums:
        i += 1
    used_nums.add(i)
    return f"custom{i}"

for label, aliases, cmd, key in ATAJOS:
    slot = existing_by_name.get(label)
    if slot is None:
        for alias in aliases:
            if alias in existing_by_name:
                slot = existing_by_name[alias]
                break
    if slot is None:
        slot = next_custom_id()
        items.append(slot)
    kb = f"{SCHEMA_BASE}:{PATH_BASE}/{slot}/"
    gs_set(kb, "name", label)
    gs_set(kb, "command", cmd)
    gs_set(kb, "binding", f"['{key}']")
    print(f"    {label} -> {key} ({slot})")

nuevo = "[" + ", ".join(f"'{i}'" for i in items) + "]" if items else "[]"
gs_set(PARENT, "custom-list", nuevo)
PY
else
  echo "    gsettings no disponible; configúralo a mano en Ajustes → Teclado → Atajos"
fi

cat <<EOF

Hecho.
 1) Claves: en la ventana, ⚙ Configuración (se guardan en ~/.config/dictado/keys.env, 600).
 2) Prueba:  $DIR/.venv/bin/python $DIR/dictado.py --selftest
 3) Abre:    desde el menú de aplicaciones, o $DIR/.venv/bin/python $DIR/dictado.py
 4) Atajo:   Ctrl+Alt+D (si no se registró: Ajustes → Teclado → Atajos,
             Nombre: Dictado · Comando: $DIR/dictado-toggle · Tecla: Ctrl+Alt+D)
 5) Opcional: sudo apt install xdotool   → pegar el texto solo en la ventana activa (⚙)
EOF
