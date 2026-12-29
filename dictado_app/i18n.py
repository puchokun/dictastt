"""Internacionalización ligera basada en catálogos JSON (multiplataforma)."""

import json
import locale
import os

from . import config

LOCALES_DIR = config.ROOT_DIR / "locales"
DEFAULT_LANGUAGE = "es"

_active_language = DEFAULT_LANGUAGE
_catalog = {}
_fallback_catalog = {}


def _load_catalog(lang):
    path = LOCALES_DIR / f"{lang}.json"
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def available_languages():
    """Lista ordenada de códigos de idioma disponibles en locales/."""
    if not LOCALES_DIR.exists():
        return []
    return sorted(p.stem for p in LOCALES_DIR.glob("*.json") if p.is_file())


def detect_system_language():
    """Detecta el código de 2 letras del idioma del sistema, o 'es' si no es posible."""
    candidates = [os.environ.get("LC_ALL"), os.environ.get("LANG")]
    try:
        loc = locale.getlocale()[0]
        if loc:
            candidates.append(loc)
    except (ValueError, TypeError):
        pass
    for raw in candidates:
        if not raw:
            continue
        code = raw.split(".", 1)[0].split("_", 1)[0].split("-", 1)[0].strip().lower()
        if len(code) == 2 and code.isalpha():
            return code
    return DEFAULT_LANGUAGE


def set_language(lang="auto"):
    """Activa un idioma ('auto' detecta el del sistema; fallback a 'es')."""
    global _active_language, _catalog, _fallback_catalog
    _fallback_catalog = _load_catalog(DEFAULT_LANGUAGE)
    if not lang or lang == "auto":
        resolved = detect_system_language()
    else:
        resolved = str(lang).strip().lower()
    if resolved in available_languages():
        _active_language = resolved
    else:
        _active_language = DEFAULT_LANGUAGE
    _catalog = _fallback_catalog if _active_language == DEFAULT_LANGUAGE else _load_catalog(_active_language)
    return _active_language


def get_language():
    """Devuelve el código de idioma activo."""
    return _active_language


def t(key, default=None, **kwargs):
    """Traduce una clave al idioma activo con fallback a 'es', default o la propia clave."""
    if not _fallback_catalog and LOCALES_DIR.exists():
        set_language(_active_language)
    text = _catalog.get(key)
    if text is None:
        text = _fallback_catalog.get(key)
    if text is None:
        text = default if default is not None else key
    if kwargs:
        try:
            return str(text).format(**kwargs)
        except (KeyError, ValueError):
            return str(text)
    return str(text)


set_language("auto")
