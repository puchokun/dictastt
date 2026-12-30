"""Integración con el escritorio Linux/X11: notificaciones, portapapeles, iconos, PTT y socket."""

import fcntl
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

from . import config

# ───────────────────────────── notificaciones ─────────────────────────────

_NOTIFY = {"id": 0}


def notify(title, body="", ms=1200):
    """Aviso de escritorio breve y que se reemplaza a sí mismo (no se apilan).

    ms: cuánto dura. Con --transient no queda en el historial del centro de notificaciones
    y con --replace-id el siguiente aviso sustituye al anterior en vez de sumarse.
    """
    if not shutil.which("notify-send"):
        return False
    args = ["notify-send", "-a", "DictaSTT", "-i", "audio-input-microphone",
            "-t", str(max(300, int(ms))), "-e", "-p"]
    if _NOTIFY["id"]:
        args += ["-r", str(_NOTIFY["id"])]
    args += [title, body]
    try:
        proc = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)

        def _guardar_id():
            try:
                out = proc.communicate(timeout=3)[0].strip()
                if out.isdigit():
                    _NOTIFY["id"] = int(out)
            except Exception:
                pass

        threading.Thread(target=_guardar_id, daemon=True).start()
        return True
    except Exception:
        return False


# ───────────────────────────── pegar y teclear en otra ventana ─────────────────────────────

def active_window_title():
    """Título de la ventana con el foco, o None si no hay xdotool."""
    if not shutil.which("xdotool"):
        return None
    try:
        r = subprocess.run(["xdotool", "getactivewindow", "getwindowname"],
                           capture_output=True, text=True, timeout=2)
        return r.stdout.strip() if r.returncode == 0 else None
    except Exception:
        return None


def active_window_pid():
    """PID de la ventana con el foco, o None si no hay xdotool o falla."""
    if not shutil.which("xdotool"):
        return None
    try:
        r = subprocess.run(["xdotool", "getactivewindow", "getwindowpid"],
                           capture_output=True, text=True, timeout=2)
        if r.returncode == 0 and r.stdout.strip().isdigit():
            return int(r.stdout.strip())
    except Exception:
        pass
    return None


def activate_window_xid(xid):
    """Activa una ventana X11 por XID usando xdotool (evita que Cinnamon solo parpadee)."""
    try:
        win_id = int(xid)
    except (TypeError, ValueError):
        return False
    if win_id <= 0 or not shutil.which("xdotool"):
        return False
    try:
        subprocess.Popen(
            ["xdotool", "windowactivate", str(win_id)],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        return True
    except Exception:
        return False


def _ventana_ajena():
    """False si el foco está en la propia app (para no insertarnos el texto a nosotros)."""
    pid = active_window_pid()
    if pid is not None:
        return pid != os.getpid()
    titulo = (active_window_title() or "").strip().lower()
    return not titulo.startswith(("dictado", "dictastt"))


def paste_clipboard():
    """Ctrl+V en la ventana activa. False si no hay xdotool o el foco está en Dictado."""
    if not shutil.which("xdotool") or not _ventana_ajena():
        return False
    try:
        r = subprocess.run(["xdotool", "key", "--clearmodifiers", "ctrl+v"],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5)
        return r.returncode == 0
    except Exception:
        return False


def type_text(texto):
    """Escribe el texto tecleándolo: funciona donde Ctrl+V no (terminales, apps Electron)."""
    if not texto or not shutil.which("xdotool") or not _ventana_ajena():
        return False
    try:
        r = subprocess.run(["xdotool", "type", "--clearmodifiers", "--delay", "12", "--", texto],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=120)
        return r.returncode == 0
    except Exception:
        return False


def borrar_caracteres(n):
    """Borra n caracteres hacia atrás (para deshacer un dictado pegado)."""
    n = int(n or 0)
    if n <= 0 or not shutil.which("xdotool"):
        return False
    n = min(n, 4000)
    try:
        r = subprocess.run(["xdotool", "key", "--clearmodifiers", "--repeat", str(n),
                            "--delay", "6", "BackSpace"],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=120)
        return r.returncode == 0
    except Exception:
        return False


# ───────────────────────────── portapapeles ─────────────────────────────

def copy_to_clipboard(text):
    """Copia texto al portapapeles. Usa GTK (llamar desde el hilo de la GUI) y si no xclip/wl-copy."""
    try:
        import gi
        gi.require_version("Gtk", "3.0")
        gi.require_version("Gdk", "3.0")   # con typelibs de Gdk 4.0 instalados, si no se fija carga la 4
        from gi.repository import Gdk, Gtk
        cb = Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD)
        cb.set_text(text, -1)
        cb.store()
        return True
    except Exception:
        pass
    for cmd in (["wl-copy"], ["xclip", "-selection", "clipboard"], ["xsel", "--clipboard", "--input"]):
        if shutil.which(cmd[0]):
            try:
                r = subprocess.run(cmd, input=text.encode(), timeout=5,
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                if r.returncode == 0:
                    return True
            except Exception:
                continue
    return False


# ───────────────────────────── icono según el estado ─────────────────────────────

COLORES_ESTADO = {
    "normal": "#7dd3fc",          # azul: en reposo
    "grabando": "#ef4444",        # rojo: grabando
    "transcribiendo": "#f59e0b",  # ámbar: trabajando
    "listo": "#22c55e",           # verde: terminado
}

PLANTILLA_ICONO = """<svg xmlns="http://www.w3.org/2000/svg" width="64" height="64" viewBox="0 0 64 64">
  <rect x="2" y="2" width="60" height="60" rx="14" fill="#1f2937"/>
  <rect x="26" y="12" width="12" height="22" rx="6" fill="__COLOR__"/>
  <path d="M21 30 v3 a11 11 0 0 0 22 0 v-3" fill="none" stroke="__COLOR__" stroke-width="3"
        stroke-linecap="round"/>
  <line x1="32" y1="44" x2="32" y2="50" stroke="__COLOR__" stroke-width="3" stroke-linecap="round"/>
  <line x1="25" y1="51" x2="39" y2="51" stroke="__COLOR__" stroke-width="3" stroke-linecap="round"/>
  <path d="M45 22 a8 8 0 0 1 0 11" fill="none" stroke="__COLOR__" stroke-width="2.5"
        stroke-linecap="round" opacity="0.8"/>
</svg>
"""


def generar_icono(estado):
    """Dibuja el icono del estado en la caché y devuelve su ruta (PNG si se puede)."""
    color = COLORES_ESTADO.get(estado, COLORES_ESTADO["normal"])
    base = config.CACHE_DIR / f"icono-{estado}"
    png, svg = base.with_suffix(".png"), base.with_suffix(".svg")
    try:
        if png.exists() and png.stat().st_size > 200:
            return png
        config.ensure_private_dir(config.CACHE_DIR)
        svg.write_text(PLANTILLA_ICONO.replace("__COLOR__", color), encoding="utf-8")
        if shutil.which("convert"):
            subprocess.run(["convert", "-background", "none", str(svg), "-resize", "64x64", str(png)],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15)
            if png.exists() and png.stat().st_size > 200:
                return png
        return svg
    except Exception:
        return None


# ───────────────────────────── detección de pantalla completa (X11) ─────────────────────────────

def rects_overlap_monitor(win_rect, monitor_rect):
    """True si la ventana cubre al menos el 50 % del monitor indicado."""
    wx, wy, ww, wh = win_rect
    mx, my, mw, mh = monitor_rect
    if ww <= 0 or wh <= 0 or mw <= 0 or mh <= 0:
        return False
    ix = min(wx + ww, mx + mw) - max(wx, mx)
    iy = min(wy + wh, my + mh) - max(wy, my)
    return ix > 0 and iy > 0 and (ix * iy) >= 0.5 * (mw * mh)


class X11FullscreenDetector:
    """Detecta ventanas visibles a pantalla completa por monitor usando python-xlib."""

    def __init__(self):
        self._display = None
        self._root = None
        self._atoms = {}
        self._x_is_viewable = 2

    def _ensure_display(self):
        if self._display is not None:
            return self._display
        try:
            from Xlib import X, display as xdisplay
            dpy = xdisplay.Display()
            root = dpy.screen().root
            self._x_is_viewable = X.IsViewable
            self._atoms = {
                name: dpy.intern_atom(name)
                for name in (
                    "_NET_CLIENT_LIST_STACKING",
                    "_NET_ACTIVE_WINDOW",
                    "_NET_CURRENT_DESKTOP",
                    "_NET_WM_DESKTOP",
                    "_NET_WM_STATE",
                    "_NET_WM_STATE_FULLSCREEN",
                    "_NET_WM_STATE_HIDDEN",
                )
            }
            self._display = dpy
            self._root = root
            return dpy
        except Exception:
            self.close()
            return None

    @staticmethod
    def _get_prop_values(win, atom):
        prop = win.get_full_property(atom, 0)
        if prop is None or prop.value is None:
            return ()
        return tuple(prop.value)

    def has_fullscreen_on_monitor(self, monitor_rect, exclude_xids=()):
        """True si hay una ventana a pantalla completa visible en monitor_rect."""
        if not monitor_rect:
            return False
        dpy = self._ensure_display()
        if dpy is None:
            return False
        root = self._root
        atoms = self._atoms
        excluded = {int(x) for x in exclude_xids if x}
        try:
            desk_vals = self._get_prop_values(root, atoms["_NET_CURRENT_DESKTOP"])
            current_desktop = int(desk_vals[0]) if desk_vals else None

            wids = self._get_prop_values(root, atoms["_NET_CLIENT_LIST_STACKING"])
            if not wids:
                wids = self._get_prop_values(root, atoms["_NET_ACTIVE_WINDOW"])

            fs_atom = atoms["_NET_WM_STATE_FULLSCREEN"]
            hidden_atom = atoms["_NET_WM_STATE_HIDDEN"]
            state_atom = atoms["_NET_WM_STATE"]
            wm_desk_atom = atoms["_NET_WM_DESKTOP"]

            for raw_wid in wids:
                wid = int(raw_wid)
                if wid <= 0 or wid in excluded:
                    continue
                try:
                    win = dpy.create_resource_object("window", wid)
                    if win.get_attributes().map_state != self._x_is_viewable:
                        continue
                    states = self._get_prop_values(win, state_atom)
                    if fs_atom not in states or hidden_atom in states:
                        continue
                    win_desk_vals = self._get_prop_values(win, wm_desk_atom)
                    win_desktop = int(win_desk_vals[0]) if win_desk_vals else None
                    if (current_desktop is not None
                            and win_desktop is not None
                            and win_desktop not in (current_desktop, 0xFFFFFFFF, -1)):
                        continue
                    coords = root.translate_coords(win, 0, 0)
                    if not coords.same_screen:
                        continue
                    geo = win.get_geometry()
                    if rects_overlap_monitor(
                        (coords.x, coords.y, geo.width, geo.height), monitor_rect
                    ):
                        return True
                except Exception:
                    continue
            return False
        except Exception:
            self.close()
            return False

    def close(self):
        dpy = self._display
        self._display = None
        self._root = None
        self._atoms = {}
        if dpy is not None:
            try:
                dpy.close()
            except Exception:
                pass


# ───────────────────────────── manos libres (pulsar y mantener) ─────────────────────────────

PTT_KEYS = {                       # keycodes de X11 comprobados con xmodmap -pk
    "XF86Calculator": 148,         # tecla de calculadora: la más cómoda si no la usas
    "Scroll_Lock": 78,
    "Control_R": 105,
}


def tecla_pulsada(teclado, codigo):
    """True si esa tecla está pulsada. XQueryKeymap devuelve 32 enteros, un bit por tecla."""
    km = teclado.query_keymap()
    byte, bit = divmod(codigo, 8)
    try:
        valor = km[byte]
    except (IndexError, TypeError):
        return False
    if isinstance(valor, (bytes, bytearray)):
        valor = valor[0] if isinstance(valor, bytes) else int.from_bytes(valor, "little")
    return bool(int(valor) & (1 << bit))


def ptt_monitor(codigo, al_pulsar, al_soltar, parar, intervalo=0.06, al_estado=None):
    """Vigila una tecla física mientras se mantiene pulsada.

    Lee el estado del teclado en vez de hacer grabs: no roba la tecla, no interfiere con
    Cinnamon ni con otras aplicaciones, y funciona aunque la ventana esté en la bandeja.
    al_estado recibe "listo" o el motivo del fallo, para que la app no falle en silencio.
    """
    try:
        from Xlib import display as xdisplay
        teclado = xdisplay.Display()
    except Exception as e:
        if al_estado:
            al_estado(f"no puedo conectar con el servidor gráfico ({type(e).__name__}: {e})")
        return

    def avisar(texto):
        if al_estado:
            try:
                al_estado(texto)
            except Exception:
                pass

    pulsada_antes = False
    try:
        avisar("listo")
        while not parar.is_set():
            try:
                ahora = tecla_pulsada(teclado, codigo)
            except Exception as e:
                avisar(f"error leyendo el teclado ({type(e).__name__}: {e})")
                break
            if ahora and not pulsada_antes:
                pulsada_antes = True
                al_pulsar()
            elif not ahora and pulsada_antes:
                pulsada_antes = False
                al_soltar()
            parar.wait(intervalo)
    finally:
        try:
            teclado.close()
        except Exception:
            pass


# ───────────────────────────── socket de instancia única ─────────────────────────────

def _read_socket_command(conn):
    """Lee un comando acotado y cierra siempre; un cliente roto no mata el listener."""
    try:
        conn.settimeout(2)
        return conn.recv(64).decode(errors="ignore").strip()
    except Exception:
        return ""
    finally:
        try:
            conn.close()
        except Exception:
            pass


def _launch_gui():
    """Arranca la ventana en segundo plano, desacoplada del atajo."""
    subprocess.Popen(
        [sys.executable, str(config.ENTRY_SCRIPT), "--gui"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        stdin=subprocess.DEVNULL, start_new_session=True, env=dict(os.environ),
    )


def _alive(timeout=1.5):
    """True si hay alguien escuchando en el socket. Conecta y cierra sin mandar nada."""
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(timeout)
    try:
        s.connect(str(config.SOCK))
        return True
    except OSError:
        return False
    finally:
        s.close()


def _deliver(text=b"toggle\n"):
    """Manda un comando a la app en marcha. True si se ha entregado (una sola vez)."""
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(2)
    try:
        s.connect(str(config.SOCK))
        s.sendall(text)
        return True
    except OSError:
        return False
    finally:
        s.close()


def _wait_ready(seconds):
    deadline = time.time() + seconds
    while time.time() < deadline:
        if config.SOCK.exists() and _alive():
            return True
        time.sleep(0.15)
    return False


_ONE_SHOT_FLAGS = frozenset({
    "--toggle", "--cancel", "--stop-tts", "--undo", "--repeat", "--ptt-test", "--vad-monitor", "--file",
    "--ask", "--ha", "--config", "--selftest", "--version", "-h", "--help",
})


def _is_gui_cmdline(args):
    """Reconoce el script Python de la GUI, no un editor que tenga el archivo abierto."""
    if not args or not re.fullmatch(r"python(?:3(?:\.\d+)*)?", Path(args[0]).name):
        return False
    script_index = None
    for index, arg in enumerate(args[1:], start=1):
        if arg == "dictado.py" or arg.endswith("/dictado.py"):
            script_index = index
            break
        if arg in ("-c", "-m") or not arg.startswith("-"):
            return False
    if script_index is None:
        return False
    flags = {a.split("=", 1)[0] for a in args[script_index + 1:]}
    return not bool(flags & _ONE_SHOT_FLAGS)


def _gui_pids():
    """PIDs de ventanas de Dictado abiertas (escaneo de /proc, sin herramientas externas)."""
    pids = []
    me = os.getpid()
    try:
        entries = list(Path("/proc").iterdir())
    except OSError:
        return pids
    for p in entries:
        if not p.name.isdigit() or int(p.name) == me:
            continue
        try:
            args = [c.decode(errors="ignore") for c in (p / "cmdline").read_bytes().split(b"\0") if c]
        except OSError:
            continue
        if _is_gui_cmdline(args):
            pids.append(int(p.name))
    return pids


def acquire_instance_lock():
    """Adquiere un bloqueo exclusivo no bloqueante (flock) para evitar dos instancias GUI."""
    try:
        config.RUNTIME_DIR.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    try:
        fd = os.open(config.LOCK_FILE, os.O_CREAT | os.O_RDWR, 0o600)
    except OSError:
        return None
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        try:
            os.close(fd)
        except OSError:
            pass
        return None
    try:
        os.ftruncate(fd, 0)
        os.write(fd, f"{os.getpid()}\n".encode())
    except OSError:
        pass
    return fd


def release_instance_lock(fd):
    """Libera y cierra el descriptor del bloqueo de instancia única."""
    if fd is None:
        return
    try:
        fcntl.flock(fd, fcntl.LOCK_UN)
    except OSError:
        pass
    try:
        os.close(fd)
    except OSError:
        pass


def send_toggle(mode=None):
    """Manda 'toggle' (o 'toggle:<modo>') a la app; si no hay nadie escuchando, la arranca.

    Cubre el caso feo: la app murió sin limpiar el socket (kill -9, cierre de sesión),
    el fichero .sock sigue ahí y un connect daría ECONNREFUSED para siempre.
    """
    cmd = f"toggle:{mode}\n".encode() if mode else b"toggle\n"
    if _deliver(cmd):
        return 0

    # alguien con la ventana abierta pero el socket sin escuchar: no abrimos otra ventana
    if _gui_pids():
        if _wait_ready(2.0) and _deliver(cmd):
            return 0
        print("[dictado] La app está abierta pero no responde al atajo; ciérrala y vuelve a probar",
              file=sys.stderr)
        return 1

    # nadie vive: socket huérfano fuera, y arranque limpio
    try:
        config.SOCK.unlink(missing_ok=True)
    except OSError:
        pass
    _launch_gui()
    if not _wait_ready(8.0):
        print("[dictado] La app no ha arrancado a tiempo; ábrela a mano una vez", file=sys.stderr)
        return 1
    if _deliver(cmd):
        return 0
    print("[dictado] La app está arrancando y aún no acepta el atajo; prueba otra vez", file=sys.stderr)
    return 1
