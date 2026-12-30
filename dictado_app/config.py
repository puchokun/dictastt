"""Configuración, rutas privadas, permisos y gestión de claves de Dictado."""

import json
import os
import sys
from pathlib import Path

from . import __version__

APP = "dictado"
UA = f"DictaSTT/{__version__} (Linux Mint)"
ROOT_DIR = Path(__file__).resolve().parent.parent
ENTRY_SCRIPT = ROOT_DIR / "dictado.py"
CONFIG_DIR = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / APP
CONFIG_FILE = CONFIG_DIR / "config.json"
KEYS_FILE = CONFIG_DIR / "keys.env"
STATE_DIR = Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local/share")) / APP
CACHE_DIR = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / APP
OPENROUTER_MODELS_CACHE = CACHE_DIR / "openrouter-models.json"
RUNTIME_DIR = Path(os.environ.get("XDG_RUNTIME_DIR", "/tmp"))
SOCK = RUNTIME_DIR / f"dictado-{getattr(os, 'getuid', lambda: 0)()}.sock"
LOCK_FILE = RUNTIME_DIR / f"dictado-{getattr(os, 'getuid', lambda: 0)()}.lock"
HISTORY_FILE = STATE_DIR / "historial.jsonl"
HUD_MODES = ("always", "active", "never")
TRAY_DOUBLE_CLICK_ACTIONS = ("show", "toggle", "cycle_hud", "none")
CLOSE_ACTIONS = ("tray", "ask", "quit")
WHISPER_DEVICES = ("auto", "cpu", "cuda")

_LEGACY_SYSTEM_PROMPT = (
    "Eres un asistente breve y directo. Respondes en español a lo que el usuario te dicta. "
    "Si es una pregunta, respondes; si es una orden, la cumples o dices claramente que no puedes."
)

DEFAULTS = {
    "ui_language": "auto",               # auto | es | en (idioma de la interfaz)
    "stt_backend": "local",              # local | openrouter
    "whisper_model": "small",            # tiny, base, small, medium, large-v3-turbo
    "whisper_device": "auto",            # auto | cpu | cuda (GPU NVIDIA opcional con cuDNN 9)
    "whisper_cache_mode": "keep",        # keep | idle | unload
    "whisper_idle_minutes": 5,           # minutos antes de liberar en modo idle
    "audio_source": "",                  # vacío = micrófono por defecto del sistema
    "language": "es",
    "openrouter_stt_model": "openai/whisper-large-v3-turbo",
    "openrouter_llm_model": "deepseek/deepseek-v4.1-flash-1214",
    "context_turns": 3,                  # preguntas y respuestas previas enviadas al LLM (0 = sin memoria)
    "web_search": False,                 # botón 🌐 en la cabecera
    "web_search_backend": "openrouter",  # openrouter | searxng
    "searxng_url": "",                   # p. ej. http://searxng.local:8080
    "web_search_results": 5,             # máximo de resultados web enviados al modelo
    "system_prompt": (
        "Eres un asistente breve y directo. Recibes como texto lo que el usuario te escribe o dicta "
        "(el audio ya se ha transcrito antes de llegar a ti). Responde en español de forma clara y "
        "concisa a ese texto: si es una pregunta, respóndela; si es una orden, cúmplela o indica "
        "claramente si no puedes."
    ),
    "tts_backend": "off",                # off | piper | espeak | openrouter
    "speak_replies": False,
    "copy_reply": True,                  # copia la respuesta al portapapeles al terminar
    "copy_transcript": False,            # en modo respuesta, dejar el transcrito en vez de la respuesta
    "piper_model": "",
    "openrouter_tts_model": "google/gemini-2.5-flash-tts",
    "tts_voice_openrouter": "Kore",
    "max_record_seconds": 120,
    "audio_format": "wav",
    "answer_replies": True,              # antiguo; se migra a 'action' al cargar
    "action": "answer",                  # answer | transcribe | homeassistant
    "polish": False,                     # corregir la transcripción con el modelo antes de copiarla
    "ha_enabled": False,                 # muestra/oculta el modo Casa y su pestaña de ajustes
    "ha_url": "",                        # p. ej. http://homeassistant.local:8123
    "ha_language": "es",
    "ha_agent": "",                      # agent_id concreto (vacío = el que tenga HA por defecto)
    "feedback_sound": True,              # pitido al empezar/parar de grabar
    "feedback_notify": True,             # notificación de escritorio con el estado
    "feedback_notify_ms": 1200,          # cuánto duran los avisos (ms)
    "hud_mode": "active",                # always | active | never
    "hud_enabled": True,                 # pastilla flotante discreta con el estado
    "hud_position": "bottom-center",     # bottom-center | top-center | top-right | bottom-right | custom
    "hud_always_visible": False,         # dejar pastilla compacta visible en reposo
    "hud_hide_fullscreen": True,         # ocultar HUD en reposo si hay pantalla completa en ese monitor
    "hud_x": None,                       # coordenada X personalizada al arrastrar el HUD
    "hud_y": None,                       # coordenada Y personalizada al arrastrar el HUD
    "hud_anchor": "left",                # left | right (anclaje horizontal al expandir/contraer)
    "hud_right_x": None,                 # borde derecho guardado cuando hud_anchor == "right"
    "start_minimized": False,            # iniciar oculta en la bandeja sin abrir la ventana principal
    "tray_double_click_action": "show",  # show | toggle | cycle_hud | none
    "close_action": "tray",              # tray | ask | quit (al pulsar X de la ventana)
    "minimize_to_tray": False,           # ocultar a la bandeja al minimizar (_)
    "auto_paste": False,                 # pega el texto en la ventana con el foco (necesita xdotool)
    "insert_method": "clipboard",        # clipboard (Ctrl+V) | type (xdotool type)
    "keep_recording": False,             # guardar el WAV de la última grabación
    "keep_history": True,                # guardar los dictados en local
    "history_limit": 500,                # cuántos se conservan
    "replacements": [],                  # [["como se oye", "como se escribe"], ...]
    "ptt_enabled": False,                # manos libres: grabar mientras se mantiene una tecla
    "ptt_key": "Scroll_Lock",            # Scroll_Lock | Control_R
    "vad_stop": False,                   # cortar sola al dejar de hablar (Silero VAD)
    "vad_threshold": 0.5,                # probabilidad a partir de la cual se considera voz
    "vad_silence_s": 1.0,                # segundos de silencio que cierran la grabación
    "vad_initial_wait_s": 10.0,          # si no hablas en este tiempo, se descarta
}

KEYS_TEMPLATE = """# Claves de DictaSTT · permisos 600 · no compartir este archivo
OPENROUTER_API_KEY=
# HA_TOKEN=             (token de larga duración de Home Assistant)
"""


def ensure_private_dir(path):
    """Crea un directorio de la app y limita su acceso al usuario."""
    path = Path(path)
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        os.chmod(path, 0o700)
    except OSError:
        pass


def secure_file(path):
    """Aplica permisos 600 si el fichero existe; nunca muestra su contenido."""
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def secure_storage():
    """Corrige también los permisos de instalaciones anteriores."""
    for directory in (CONFIG_DIR, STATE_DIR, CACHE_DIR):
        ensure_private_dir(directory)
    for path in (CONFIG_FILE, KEYS_FILE, STATE_DIR / "historial.jsonl",
                 STATE_DIR / "ultima-grabacion.wav"):
        secure_file(path)


def load_config():
    ensure_private_dir(CONFIG_DIR)
    cfg = dict(DEFAULTS)
    if CONFIG_FILE.exists():
        secure_file(CONFIG_FILE)
        try:
            guardado = json.loads(CONFIG_FILE.read_text())
            # configs antiguas: 'answer_replies: false' pasa a ser el modo dictado
            if "action" not in guardado and guardado.get("answer_replies") is False:
                guardado["action"] = "transcribe"
            if guardado.get("system_prompt") == _LEGACY_SYSTEM_PROMPT:
                guardado["system_prompt"] = DEFAULTS["system_prompt"]
            if "ha_enabled" not in guardado:
                guardado["ha_enabled"] = bool(
                    (guardado.get("ha_url") or "").strip()
                    or guardado.get("action") == "homeassistant"
                )
            if guardado.get("hud_mode") in HUD_MODES:
                set_hud_mode(guardado, guardado["hud_mode"])
            else:
                derived = (
                    "never"
                    if not guardado.get("hud_enabled", DEFAULTS["hud_enabled"])
                    else (
                        "always"
                        if guardado.get("hud_always_visible", DEFAULTS["hud_always_visible"])
                        else "active"
                    )
                )
                set_hud_mode(guardado, derived)
            cfg.update(guardado)
        except Exception as e:  # config rota: seguimos con defaults
            print(f"[dictado] config.json ilegible ({e}); uso valores por defecto", file=sys.stderr)
    return cfg


def save_config(cfg):
    ensure_private_dir(CONFIG_DIR)
    tmp = CONFIG_FILE.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(json.dumps(cfg, indent=2, ensure_ascii=False) + "\n")
    os.chmod(tmp, 0o600)
    tmp.replace(CONFIG_FILE)
    secure_file(CONFIG_FILE)


def model_for(cfg):
    """Modelo de respuestas en OpenRouter."""
    return cfg.get("openrouter_llm_model") or DEFAULTS["openrouter_llm_model"]


def mode(cfg):
    """Qué hacer con lo dictado: answer (LLM), transcribe (solo texto) o homeassistant."""
    m = cfg.get("action")
    if m in ("answer", "transcribe", "homeassistant"):
        return m
    return "answer" if cfg.get("answer_replies", True) else "transcribe"


def ha_enabled(cfg):
    """True si la integración con Home Assistant está habilitada en la interfaz."""
    return bool(cfg.get("ha_enabled", False))


def available_modes(cfg):
    """Modos visibles en la ventana principal, bandeja, HUD y ajustes."""
    if ha_enabled(cfg):
        return ("answer", "transcribe", "homeassistant")
    return ("answer", "transcribe")


def hud_mode(cfg):
    """Modo de visibilidad del HUD: 'always', 'active' (solo al dictar/transcribir) o 'never'."""
    m = cfg.get("hud_mode")
    if m in HUD_MODES:
        return m
    if not cfg.get("hud_enabled", True):
        return "never"
    return "always" if cfg.get("hud_always_visible", False) else "active"


def set_hud_mode(cfg, mode_value):
    """Actualiza hud_mode y mantiene sincronizadas hud_enabled y hud_always_visible."""
    m = mode_value if mode_value in HUD_MODES else "active"
    cfg["hud_mode"] = m
    cfg["hud_enabled"] = m != "never"
    cfg["hud_always_visible"] = m == "always"
    return m


def next_hud_mode(current):
    """Cicla el modo del HUD: active -> always -> never -> active."""
    order = ("active", "always", "never")
    try:
        idx = order.index(current)
    except ValueError:
        return "active"
    return order[(idx + 1) % len(order)]


def tray_double_click_action(cfg):
    """Acción configurada al hacer doble clic en el icono de la bandeja."""
    action = cfg.get("tray_double_click_action")
    if action in TRAY_DOUBLE_CLICK_ACTIONS:
        return action
    return DEFAULTS["tray_double_click_action"]


def close_action(cfg):
    """Qué hacer al pulsar la X de la ventana: tray | ask | quit."""
    action = cfg.get("close_action")
    if action in CLOSE_ACTIONS:
        return action
    return DEFAULTS["close_action"]


def minimize_to_tray(cfg):
    """True si minimizar (_) debe ocultar la ventana a la bandeja."""
    return bool(cfg.get("minimize_to_tray", DEFAULTS["minimize_to_tray"]))


def whisper_device(cfg):
    """Dispositivo para faster-whisper local: 'auto', 'cpu' o 'cuda'."""
    val = str(cfg.get("whisper_device", DEFAULTS["whisper_device"]) or "").strip().lower()
    return val if val in WHISPER_DEVICES else DEFAULTS["whisper_device"]


def needs_llm(cfg):
    """True si esta configuración va a llamar a un modelo (responder o pulir)."""
    return mode(cfg) == "answer" or bool(cfg.get("polish", False))


def needed_key(cfg):
    """Clave de LLM que hace falta (None si no se llama a ningún modelo)."""
    if not needs_llm(cfg):
        return None
    return "OPENROUTER_API_KEY"


def needed_keys(cfg):
    """Todas las claves que necesita la configuración, no solo las del LLM."""
    necesarias = []
    clave_llm = needed_key(cfg)
    if clave_llm:
        necesarias.append(clave_llm)
    usa_or_stt = cfg.get("stt_backend") == "openrouter"
    usa_or_tts = (cfg.get("tts_backend") == "openrouter" and
                  cfg.get("speak_replies", False))
    if (usa_or_stt or usa_or_tts) and "OPENROUTER_API_KEY" not in necesarias:
        necesarias.append("OPENROUTER_API_KEY")
    if mode(cfg) == "homeassistant":
        necesarias.append("HA_TOKEN")
    return necesarias


def missing_secrets(cfg, keys):
    """Lista de lo que falta para que la configuración actual funcione."""
    faltan = [clave for clave in needed_keys(cfg) if not keys.get(clave)]
    if mode(cfg) == "homeassistant" and not (cfg.get("ha_url") or "").strip():
        faltan.append("ha_url")
    return faltan


def load_keys():
    keys = {}
    for name in ("OPENROUTER_API_KEY", "HA_TOKEN"):
        if os.environ.get(name):
            keys[name] = os.environ[name].strip()
    candidates = [KEYS_FILE]
    hermes_env = Path.home() / ".hermes" / ".env"  # si convive con Hermes en la misma máquina
    if hermes_env.exists():
        candidates.append(hermes_env)
    for f in candidates:
        if not f.exists():
            continue
        if f == KEYS_FILE:
            try:
                if f.stat().st_mode & 0o077:
                    os.chmod(f, 0o600)
            except OSError:
                pass
        for line in f.read_text(errors="ignore").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            k = k.strip()
            v = v.strip().strip('"').strip("'")
            if k in ("OPENROUTER_API_KEY", "HA_TOKEN") and v and k not in keys:
                keys[k] = v
    return keys


def save_keys(updates):
    """Actualiza claves en keys.env sin tocar el resto; permisos 600. Nunca devuelve ni imprime valores."""
    ensure_private_dir(CONFIG_DIR)
    lines = KEYS_FILE.read_text().splitlines() if KEYS_FILE.exists() else []
    seen = set()
    out = []
    for line in lines:
        s = line.strip()
        if s and not s.startswith("#") and "=" in s:
            k = s.split("=", 1)[0].strip()
            if k in updates:
                out.append(f"{k}={updates[k]}")
                seen.add(k)
                continue
        out.append(line)
    for k, v in updates.items():
        if k not in seen:
            out.append(f"{k}={v}")
    tmp = KEYS_FILE.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write("\n".join(out) + "\n")
    os.chmod(tmp, 0o600)
    tmp.replace(KEYS_FILE)


def answer_clipboard_text(cfg, answer, transcript=""):
    """Define qué debe quedar en el portapapeles al terminar una respuesta."""
    if not cfg.get("copy_reply", True):
        return ""
    if cfg.get("copy_transcript", False):
        return transcript
    return answer


def _a_float(texto, por_defecto):
    """Convierte a float sin romperse: los campos numéricos los escribe una persona."""
    try:
        valor = float(str(texto).replace(",", ".").strip())
        return valor if valor > 0 else por_defecto
    except (TypeError, ValueError):
        return por_defecto
