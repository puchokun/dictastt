"""Diccionario de reemplazos e historial local de dictados."""

import json
import os
import re
import time

from . import config


def apply_replacements(texto, cfg):
    """Aplica el diccionario propio: [["garcía", "García"], ...]. Sin tokens y sin red."""
    if not texto:
        return texto
    for par in cfg.get("replacements") or []:
        try:
            origen, destino = str(par[0]).strip(), str(par[1]).strip()
        except (IndexError, TypeError):
            continue
        if not origen:
            continue
        # palabra completa (también con símbolos), sin distinguir mayúsculas
        patron = r"(?<!\w)" + re.escape(origen) + r"(?!\w)"
        texto = re.sub(patron, lambda _m: destino, texto, flags=re.IGNORECASE)
    return texto


def historial_add(cfg, texto, modo, extra=""):
    """Añade un dictado al historial local (permisos 600) y recorta si crece demasiado."""
    if not cfg.get("keep_history", True) or not (texto or "").strip():
        return False
    try:
        config.ensure_private_dir(config.STATE_DIR)
        history_file = config.STATE_DIR / "historial.jsonl"
        entrada = {"ts": time.strftime("%Y-%m-%d %H:%M:%S"), "modo": modo,
                   "texto": texto, "extra": extra}
        fd = os.open(history_file, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        with os.fdopen(fd, "a", encoding="utf-8") as f:
            f.write(json.dumps(entrada, ensure_ascii=False) + "\n")
        limite = max(20, int(cfg.get("history_limit", 500)))
        lineas = history_file.read_text(encoding="utf-8", errors="ignore").splitlines()
        if len(lineas) > limite * 2:      # recorte por lotes, atómico y privado
            tmp = history_file.with_suffix(".tmp")
            tfd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(tfd, "w", encoding="utf-8") as f:
                f.write("\n".join(lineas[-limite:]) + "\n")
            os.chmod(tmp, 0o600)
            tmp.replace(history_file)
        return True
    except OSError:
        return False


def historial_load(limit=200):
    """Últimos dictados, del más nuevo al más viejo."""
    history_file = config.STATE_DIR / "historial.jsonl"
    if not history_file.exists():
        return []
    try:
        lineas = history_file.read_text(encoding="utf-8", errors="ignore").splitlines()[-limit:]
    except OSError:
        return []
    fuera = []
    for linea in lineas:
        try:
            fuera.append(json.loads(linea))
        except json.JSONDecodeError:
            continue
    return list(reversed(fuera))


def historial_clear():
    history_file = config.STATE_DIR / "historial.jsonl"
    try:
        history_file.unlink(missing_ok=True)
        return True
    except OSError:
        return False
