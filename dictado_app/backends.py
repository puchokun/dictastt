"""Backends de STT, LLM, pulido de texto y Home Assistant (Python puro)."""

import base64
import ctypes
from datetime import datetime
import gc
import json
import os
import re
import sys
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from . import config
from .audio import audio_a_wav


def _http_json(url, payload, headers, timeout=60):
    data = json.dumps(payload).encode()
    req = urllib.request.Request(
        url, data=data,
        headers={"Content-Type": "application/json", "User-Agent": config.UA, **headers},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        body = e.read().decode(errors="ignore")[:400]
        raise RuntimeError(f"HTTP {e.code}: {body}") from None
    except urllib.error.URLError as e:
        raise RuntimeError(f"Sin conexión: {e.reason}") from None


# ───────────────────────────── transcripción ─────────────────────────────

_whisper_models = {}
_whisper_model_meta = {}
_whisper_lock = threading.Lock()
_whisper_idle_timer = None
_whisper_in_use = 0
_whisper_gen = 0
_cuda_libs_preloaded = False
_CUDA_COMPUTE_PREFERENCE = ("float16", "int8_float16", "int8", "float32")
_VENV_CUDA_LIB_ORDER = (
    ("cublas", "libcublasLt.so.12"),
    ("cublas", "libcublas.so.12"),
    ("cudnn", "libcudnn.so.9"),
    ("cudnn", "libcudnn_ops.so.9"),
    ("cudnn", "libcudnn_cnn.so.9"),
)


def _venv_nvidia_lib_dirs():
    """Localiza directorios nvidia/<pkg>/lib en site-packages activos (si existen)."""
    candidates = []
    seen = set()
    roots = [Path(p) for p in sys.path if p]
    prefix_lib = Path(sys.prefix) / "lib"
    if prefix_lib.is_dir():
        for sp in sorted(prefix_lib.glob("python*/site-packages")):
            roots.append(sp)
    for root in roots:
        nvidia_dir = root / "nvidia"
        if not nvidia_dir.is_dir():
            continue
        for pkg in ("cublas", "cudnn"):
            lib_dir = nvidia_dir / pkg / "lib"
            if lib_dir.is_dir():
                resolved = str(lib_dir.resolve())
                if resolved not in seen:
                    seen.add(resolved)
                    candidates.append((pkg, lib_dir))
    return candidates


def _preload_venv_cuda_libs():
    """Precarga libcublas/libcudnn instalados opcionalmente en el venv sin LD_LIBRARY_PATH."""
    global _cuda_libs_preloaded
    if _cuda_libs_preloaded:
        return
    _cuda_libs_preloaded = True
    dirs_by_pkg = {}
    for pkg, lib_dir in _venv_nvidia_lib_dirs():
        dirs_by_pkg.setdefault(pkg, []).append(lib_dir)
    for pkg, soname in _VENV_CUDA_LIB_ORDER:
        for lib_dir in dirs_by_pkg.get(pkg, ()):
            lib_path = lib_dir / soname
            if lib_path.exists():
                try:
                    ctypes.CDLL(str(lib_path), mode=ctypes.RTLD_GLOBAL)
                    break
                except OSError:
                    continue


def _can_load_shared_lib(soname):
    """True si la librería compartida está disponible para el enlazador dinámico."""
    try:
        ctypes.CDLL(soname, mode=ctypes.RTLD_GLOBAL)
        return True
    except OSError:
        return False


def probe_whisper_cuda():
    """Detecta soporte real de CUDA 12 + cuDNN 9 para faster-whisper (sin dependencias obligatorias)."""
    _preload_venv_cuda_libs()
    gpu_count = 0
    ct2 = None
    try:
        import ctranslate2 as ct2
        gpu_count = int(ct2.get_cuda_device_count() or 0)
    except Exception:
        gpu_count = 0

    cublas_ok = False
    cudnn_ok = False
    compute_type = "float16"
    missing = []

    if gpu_count > 0:
        cublas_ok = _can_load_shared_lib("libcublas.so.12")
        cudnn_ok = (
            _can_load_shared_lib("libcudnn_ops.so.9")
            and _can_load_shared_lib("libcudnn_cnn.so.9")
        )
        if not cublas_ok:
            missing.append("cuBLAS 12")
        if not cudnn_ok:
            missing.append("cuDNN 9")
        try:
            supported = set(ct2.get_supported_compute_types("cuda"))
            for candidate in _CUDA_COMPUTE_PREFERENCE:
                if candidate in supported:
                    compute_type = candidate
                    break
        except Exception:
            compute_type = "float16"

    return {
        "gpu_count": gpu_count,
        "cublas_ok": cublas_ok,
        "cudnn_ok": cudnn_ok,
        "compute_type": compute_type,
        "available": bool(gpu_count > 0 and cublas_ok and cudnn_ok),
        "missing": missing,
    }


def resolve_whisper_device(cfg, probe=None):
    """Resuelve (device, compute_type, error_msg) según whisper_device y hardware disponible."""
    requested = config.whisper_device(cfg)
    if requested == "cpu":
        return "cpu", "int8", None

    info = probe if probe is not None else probe_whisper_cuda()
    if info.get("available"):
        return "cuda", info.get("compute_type") or "float16", None

    if requested == "auto":
        return "cpu", "int8", None

    if int(info.get("gpu_count") or 0) <= 0:
        err = (
            "No se detectó una GPU NVIDIA compatible con CUDA. "
            "Cambia 'Dispositivo Whisper' a Automático o CPU."
        )
    else:
        missing = ", ".join(info.get("missing") or ("cuDNN 9",))
        err = (
            f"GPU NVIDIA detectada pero falta {missing} para ejecutar faster-whisper en CUDA. "
            "Instálalo opcionalmente (.venv/bin/pip install nvidia-cudnn-cu12 nvidia-cublas-cu12) "
            "o cambia 'Dispositivo Whisper' a Automático o CPU."
        )
    return "cuda", info.get("compute_type") or "float16", err


def _cancel_whisper_timer_locked():
    global _whisper_idle_timer
    timer = _whisper_idle_timer
    _whisper_idle_timer = None
    if timer is not None:
        try:
            timer.cancel()
        except Exception:
            pass


def unload_whisper_models(force=False):
    """Libera los modelos Whisper en RAM y cancela el temporizador de inactividad."""
    global _whisper_gen
    with _whisper_lock:
        if not force and _whisper_in_use > 0:
            return False
        _cancel_whisper_timer_locked()
        if not _whisper_models:
            return False
        _whisper_models.clear()
        _whisper_model_meta.clear()
        _whisper_gen += 1
    gc.collect()
    return True


def _schedule_whisper_idle_locked(minutes):
    global _whisper_idle_timer
    _cancel_whisper_timer_locked()
    if minutes is None or not _whisper_models or _whisper_in_use > 0:
        return
    try:
        delay_s = max(1.0, float(minutes) * 60.0)
    except (TypeError, ValueError):
        delay_s = 300.0
    gen = _whisper_gen

    def _expire():
        global _whisper_idle_timer, _whisper_gen
        cleared = False
        with _whisper_lock:
            _whisper_idle_timer = None
            if _whisper_gen == gen and _whisper_in_use == 0 and _whisper_models:
                _whisper_models.clear()
                _whisper_model_meta.clear()
                _whisper_gen += 1
                cleared = True
        if cleared:
            gc.collect()

    timer = threading.Timer(delay_s, _expire)
    timer.daemon = True
    _whisper_idle_timer = timer
    timer.start()


def configure_whisper_idle_unload(minutes):
    """Programa o cancela (minutes=None) la descarga automática por inactividad."""
    with _whisper_lock:
        _schedule_whisper_idle_locked(minutes)


def _run_whisper_once(WhisperModel, name, path, lang, cache_mode, idle_mins, device, compute_type):
    """Carga (o reutiliza) WhisperModel para (name, device, compute_type) y transcribe."""
    global _whisper_in_use, _whisper_gen
    meta = (device, compute_type)
    evicted = False
    model = None
    with _whisper_lock:
        _cancel_whisper_timer_locked()
        _whisper_in_use += 1
        try:
            if (cache_mode != "unload"
                    and name in _whisper_models
                    and _whisper_model_meta.get(name) == meta):
                model = _whisper_models[name]
            else:
                if _whisper_models:
                    _whisper_models.clear()
                    _whisper_model_meta.clear()
                    _whisper_gen += 1
                    evicted = True
                model = WhisperModel(
                    name,
                    device=device,
                    compute_type=compute_type,
                    download_root=str(config.CACHE_DIR / "models"),
                )
                if cache_mode != "unload":
                    _whisper_models[name] = model
                    _whisper_model_meta[name] = meta
                    _whisper_gen += 1
        except Exception:
            _whisper_in_use -= 1
            if cache_mode == "idle" and _whisper_in_use == 0 and _whisper_models:
                _schedule_whisper_idle_locked(idle_mins)
            raise

    if evicted:
        gc.collect()

    should_gc = False
    try:
        fuente = path if hasattr(path, "shape") else str(path)   # acepta numpy o ruta
        segments, _info = model.transcribe(
            fuente,
            language=lang,
            vad_filter=True,
            beam_size=1,
            condition_on_previous_text=False,
        )
        return " ".join(s.text.strip() for s in segments).strip()
    finally:
        model = None
        with _whisper_lock:
            _whisper_in_use = max(0, _whisper_in_use - 1)
            if cache_mode == "unload":
                if _whisper_in_use == 0:
                    _whisper_models.clear()
                    _whisper_model_meta.clear()
                    _whisper_gen += 1
                should_gc = True
            elif cache_mode == "idle" and _whisper_in_use == 0 and _whisper_models:
                _schedule_whisper_idle_locked(idle_mins)
        if should_gc:
            gc.collect()


def transcribe_local(path, cfg):
    """faster-whisper local (CPU int8 o GPU CUDA opcional). Descarga de Hugging Face la primera vez."""
    global _whisper_gen
    try:
        from faster_whisper import WhisperModel
    except ImportError:
        raise RuntimeError("Falta faster-whisper: instálalo en el venv (.venv/bin/pip install faster-whisper)")
    name = cfg["whisper_model"]
    cache_mode = cfg.get("whisper_cache_mode", "keep")
    if cache_mode not in ("keep", "idle", "unload"):
        cache_mode = "keep"
    idle_mins = cfg.get("whisper_idle_minutes", 5)
    lang = cfg.get("language") or None

    requested = config.whisper_device(cfg)
    device, compute_type, cuda_err = resolve_whisper_device(cfg)
    if requested == "cuda" and cuda_err:
        raise RuntimeError(cuda_err)

    try:
        return _run_whisper_once(
            WhisperModel, name, path, lang, cache_mode, idle_mins, device, compute_type
        )
    except Exception as exc:
        if requested == "auto" and device == "cuda":
            print(
                f"[dictado] CUDA falló en Whisper ({exc}); usando CPU (int8) como respaldo",
                file=sys.stderr,
            )
            with _whisper_lock:
                if _whisper_model_meta.get(name, (None, None))[0] == "cuda":
                    _whisper_models.pop(name, None)
                    _whisper_model_meta.pop(name, None)
                    _whisper_gen += 1
            gc.collect()
            return _run_whisper_once(
                WhisperModel, name, path, lang, cache_mode, idle_mins, "cpu", "int8"
            )
        raise


def transcribe_openrouter(path, cfg, keys):
    key = keys.get("OPENROUTER_API_KEY")
    if not key:
        raise RuntimeError("Falta OPENROUTER_API_KEY en ~/.config/dictado/keys.env")
    if hasattr(path, "shape"):                 # audio en memoria (modo VAD)
        datos, fmt = audio_a_wav(path), "wav"
    else:
        p = Path(path)
        datos, fmt = p.read_bytes(), (p.suffix.lstrip(".").lower() or "wav")
    audio_b64 = base64.b64encode(datos).decode()
    payload = {
        "model": cfg["openrouter_stt_model"],
        "input_audio": {"data": audio_b64, "format": fmt},
    }
    if cfg.get("language"):
        payload["language"] = cfg["language"]
    out = _http_json(
        "https://openrouter.ai/api/v1/audio/transcriptions",
        payload,
        {"Authorization": f"Bearer {key}"},
        timeout=90,
    )
    cost = (out.get("usage") or {}).get("cost")
    return (out.get("text") or "").strip(), cost


def transcribe(path, cfg, keys):
    """Devuelve (texto, coste_o_None)."""
    backend = cfg.get("stt_backend", "local")
    if backend == "openrouter":
        return transcribe_openrouter(path, cfg, keys)
    text = transcribe_local(path, cfg)
    return text, None


# ───────────────────────────── LLM ─────────────────────────────

def _stream_chat(url, payload, headers, label, on_delta=None):
    """POST a un endpoint OpenAI-compatible y devuelve (texto, usage) leyendo el SSE."""
    req = urllib.request.Request(url, data=json.dumps(payload).encode(), headers=headers)
    chunks = []
    usage = {}
    try:
        with urllib.request.urlopen(req, timeout=180) as r:
            for raw in r:
                line = raw.decode("utf-8", errors="ignore").strip()
                if not line or not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if data == "[DONE]":
                    break
                try:
                    obj = json.loads(data)
                except json.JSONDecodeError:
                    continue
                if obj.get("usage"):
                    usage = obj["usage"]
                if obj.get("error"):
                    err = obj["error"]
                    raise RuntimeError(str(err.get("message", err) if isinstance(err, dict) else err))
                for choice in obj.get("choices") or []:
                    delta = choice.get("delta") or {}
                    piece = delta.get("content")
                    if piece:
                        chunks.append(piece)
                        if on_delta:
                            on_delta(piece)
    except urllib.error.HTTPError as e:
        body = e.read().decode(errors="ignore")[:400]
        raise RuntimeError(f"{label} HTTP {e.code}: {body}") from None
    except urllib.error.URLError as e:
        raise RuntimeError(f"Sin conexión con {label}: {e.reason}") from None
    text = "".join(chunks).strip()
    if not text:
        raise RuntimeError("La respuesta llegó vacía")
    return text, usage


def trim_history(history, max_turns=3):
    """Devuelve la pregunta actual más hasta max_turns pares Q&A anteriores, empezando por 'user'."""
    msgs = list(history or [])
    if not msgs:
        return []
    try:
        turns = max(0, int(max_turns))
    except (TypeError, ValueError):
        turns = 3
    if turns == 0:
        return [msgs[-1]]
    trimmed = msgs[-(turns * 2 + 1):]
    while trimmed and trimmed[0].get("role") == "assistant":
        trimmed = trimmed[1:]
    return trimmed


# ───────────────────────────── búsqueda web (SearXNG) ─────────────────────────────

def _searxng_base(cfg):
    url = (cfg.get("searxng_url") or "").strip().rstrip("/")
    if not url:
        raise RuntimeError("Falta la URL de SearXNG en ⚙ Configuración")
    if not url.startswith(("http://", "https://")):
        url = "http://" + url
    return url


def searxng_search(query, cfg, max_results=None):
    """Consulta una instancia SearXNG con format=json y devuelve hasta N resultados."""
    query = (query or "").strip()
    if not query:
        return []
    limit = max_results if max_results is not None else cfg.get("web_search_results", 5)
    try:
        limit = max(1, int(limit))
    except (TypeError, ValueError):
        limit = 5
    params = {"q": query, "format": "json"}
    lang = (cfg.get("language") or "").strip()
    if lang:
        params["language"] = lang
    url = f"{_searxng_base(cfg)}/search?{urllib.parse.urlencode(params)}"
    req = urllib.request.Request(
        url,
        headers={"User-Agent": config.UA, "Accept": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=12) as r:
            payload = json.loads(r.read().decode("utf-8", errors="ignore") or "{}")
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"SearXNG HTTP {e.code}") from None
    except urllib.error.URLError as e:
        raise RuntimeError(f"No puedo llegar a SearXNG: {e.reason}") from None
    except json.JSONDecodeError:
        raise RuntimeError("SearXNG no devolvió JSON válido (¿format=json activado?)") from None
    results = []
    for item in (payload.get("results") or [])[:limit]:
        if not isinstance(item, dict):
            continue
        results.append({
            "title": str(item.get("title") or "").strip(),
            "url": str(item.get("url") or "").strip(),
            "content": str(item.get("content") or "").strip(),
        })
    return results


def searxng_ping(cfg):
    """Comprueba conexión y salida JSON de SearXNG."""
    results = searxng_search("test", cfg, max_results=1)
    return f"OK ({len(results)} resultado(s))"


def format_web_context(query, results):
    """Formatea resultados web para inyectarlos en el prompt del sistema."""
    if not results:
        return ""
    lines = [
        f"Resultados de búsqueda web para: {query}",
        "Usa esta información actualizada cuando sea relevante y cita las fuentes brevemente.",
    ]
    for i, item in enumerate(results, start=1):
        title = item.get("title") or "(sin título)"
        url = item.get("url") or ""
        content = item.get("content") or ""
        header = f"[{i}] {title}" + (f" ({url})" if url else "")
        lines.append(header)
        if content:
            lines.append(content)
    return "\n".join(lines)


_WEEKDAYS_ES = ("lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo")
_WEEKDAYS_EN = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")


def current_datetime_context(now=None, lang="es"):
    """Devuelve la fecha, día de la semana y hora local actual para el prompt del sistema."""
    dt = now if now is not None else datetime.now().astimezone()
    if dt.tzinfo is None:
        dt = dt.astimezone()
    offset = dt.strftime("%z")
    tz_offset = f"UTC{offset[:3]}:{offset[3:]}" if len(offset) == 5 else "UTC"
    tz_name = dt.tzname() or tz_offset
    tz_label = f"{tz_name}, {tz_offset}" if tz_name != tz_offset else tz_offset
    lang_code = (lang or "es").strip().lower()
    if lang_code.startswith("en"):
        weekday = _WEEKDAYS_EN[dt.weekday()]
        return f"Current local date and time: {weekday} {dt.strftime('%Y-%m-%d %H:%M')} ({tz_label})"
    weekday = _WEEKDAYS_ES[dt.weekday()]
    return f"Fecha y hora local actual: {weekday} {dt.strftime('%Y-%m-%d %H:%M')} ({tz_label})"


def ask_openrouter(history, cfg, keys, session_id=None, on_delta=None, system=None, use_web=False):
    """Chat de OpenRouter: sin plan que respetar y coste por token mínimo."""
    key = keys.get("OPENROUTER_API_KEY")
    if not key:
        raise RuntimeError("Falta OPENROUTER_API_KEY en ~/.config/dictado/keys.env")
    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {key}",
        "User-Agent": config.UA,
        "X-Title": "DictaSTT",
    }
    ctx = trim_history(history, cfg.get("context_turns", config.DEFAULTS["context_turns"]))
    sys_prompt = system if system is not None else cfg["system_prompt"]
    if system is None:
        sys_prompt = f"{sys_prompt}\n\n{current_datetime_context(lang=cfg.get('language') or 'es')}"
    payload = {
        "model": config.model_for(cfg),
        "stream": True,
        "stream_options": {"include_usage": True},
    }
    if use_web:
        web_backend = cfg.get("web_search_backend", "openrouter")
        try:
            max_results = max(1, int(cfg.get("web_search_results", 5)))
        except (TypeError, ValueError):
            max_results = 5
        if web_backend == "searxng":
            query = ""
            for msg in reversed(ctx):
                if msg.get("role") == "user":
                    query = str(msg.get("content") or "").strip()
                    break
            if query:
                results = searxng_search(query, cfg, max_results=max_results)
                web_ctx = format_web_context(query, results)
                if web_ctx:
                    sys_prompt = f"{sys_prompt}\n\n{web_ctx}"
        else:
            payload["plugins"] = [{"id": "web", "max_results": max_results}]
    payload["messages"] = [{"role": "system", "content": sys_prompt}] + ctx
    return _stream_chat("https://openrouter.ai/api/v1/chat/completions",
                        payload, headers, "OpenRouter", on_delta)


def ask_llm(history, cfg, keys, session_id=None, on_delta=None, system=None, use_web=False):
    """Pide al LLM y streamea por OpenRouter. Devuelve (texto, usage)."""
    return ask_openrouter(history, cfg, keys, session_id, on_delta, system, use_web=use_web)


# ───────────────────────────── catálogo de modelos OpenRouter ─────────────────────────────

RECOMMENDED_LLM_MODELS = [
    "deepseek/deepseek-v4.1-flash-1214",
    "google/gemini-2.5-flash",
    "openai/gpt-4o-mini",
    "anthropic/claude-3.5-haiku",
]
RECOMMENDED_STT_MODELS = [
    "openai/whisper-large-v3-turbo",
    "openai/whisper-large-v3",
]
RECOMMENDED_TTS_MODELS = [
    "google/gemini-2.5-flash-tts",
    "openai/gpt-audio-mini",
]
DEFAULT_TTS_VOICES_BY_PREFIX = {
    "google/": ["Kore", "Puck", "Aoede", "Charon", "Fenrir"],
    "openai/": ["alloy", "coral", "echo", "fable", "nova", "onyx", "shimmer"],
    "elevenlabs/": ["george", "sarah", "rachel", "charlie", "liam", "aria"],
    "mistralai/": ["en_paul_neutral"],
}


def extract_tts_voices(tts_models):
    """Extrae las voces anunciadas por cada modelo desde /api/v1/audio/speech/models."""
    voices_map = {}

    def _collect_from_modalities(modalities, bucket):
        for mod in modalities or []:
            if not isinstance(mod, dict):
                continue
            params = mod.get("supported_parameters") or {}
            voice_spec = params.get("voice") or {}
            values = voice_spec.get("values") if isinstance(voice_spec, dict) else None
            if isinstance(values, list):
                for val in values:
                    if isinstance(val, str) and val.strip():
                        bucket.append(val.strip())

    for entry in tts_models or []:
        if not isinstance(entry, dict):
            continue
        mid = (entry.get("id") or "").strip()
        if not mid:
            continue
        found = []
        _collect_from_modalities(entry.get("output_modalities"), found)
        for ep in entry.get("endpoints") or []:
            if isinstance(ep, dict):
                _collect_from_modalities(ep.get("output_modalities"), found)
        if found:
            voices_map[mid] = _unique_preserve(found)
    return voices_map


def voices_for_tts_model(model_id, tts_voices_map=None):
    """Devuelve las voces válidas para un modelo TTS (catálogo real o respaldo por proveedor)."""
    mid = (model_id or "").strip()
    if not mid:
        return []
    if tts_voices_map and tts_voices_map.get(mid):
        return list(tts_voices_map[mid])
    low = mid.lower()
    for prefix, voices in DEFAULT_TTS_VOICES_BY_PREFIX.items():
        if low.startswith(prefix):
            return list(voices)
    return []


def _unique_preserve(items):
    seen = set()
    out = []
    for item in items:
        if item and item not in seen:
            seen.add(item)
            out.append(item)
    return out


def _extract_model_ids(models):
    ids = set()
    for entry in models or []:
        if isinstance(entry, dict):
            mid = (entry.get("id") or "").strip()
        elif isinstance(entry, str):
            mid = entry.strip()
        else:
            mid = ""
        if mid:
            ids.add(mid)
    return ids


def classify_openrouter_models(models, stt_models=None, tts_models=None):
    """Clasifica el catálogo de OpenRouter (LLM y endpoints dedicados STT/TTS)."""
    llm_extra = set()
    stt_extra = _extract_model_ids(stt_models)
    tts_extra = _extract_model_ids(tts_models)
    for entry in models or []:
        if not isinstance(entry, dict):
            continue
        mid = (entry.get("id") or "").strip()
        if not mid:
            continue
        arch = entry.get("architecture") or {}
        in_mods = {str(m).lower() for m in (arch.get("input_modalities") or entry.get("input_modalities") or [])}
        out_mods = {str(m).lower() for m in (arch.get("output_modalities") or entry.get("output_modalities") or [])}
        if not in_mods and not out_mods:
            llm_extra.add(mid)
            continue
        if "text" in in_mods and "text" in out_mods:
            llm_extra.add(mid)
        if not stt_models and "audio" in in_mods:
            stt_extra.add(mid)
        if not tts_models and "audio" in out_mods:
            tts_extra.add(mid)
    return {
        "llm": _unique_preserve(list(RECOMMENDED_LLM_MODELS) + sorted(llm_extra)),
        "stt": _unique_preserve(list(RECOMMENDED_STT_MODELS) + sorted(stt_extra)),
        "tts": _unique_preserve(list(RECOMMENDED_TTS_MODELS) + sorted(tts_extra)),
        "tts_voices": extract_tts_voices(tts_models),
    }


def _fetch_openrouter_model_list(url, headers):
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            payload = json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"HTTP {e.code}") from None
    except urllib.error.URLError as e:
        raise RuntimeError(f"Sin conexión: {e.reason}") from None
    if isinstance(payload, dict) and isinstance(payload.get("data"), list):
        return payload["data"]
    if isinstance(payload, list):
        return payload
    raise RuntimeError("Respuesta inesperada del catálogo de OpenRouter")


def _load_cache_payload(cache_path):
    raw = json.loads(cache_path.read_text(encoding="utf-8"))
    if isinstance(raw, dict):
        data = raw.get("data") if isinstance(raw.get("data"), list) else []
        stt_data = raw.get("stt_data") if isinstance(raw.get("stt_data"), list) else []
        tts_data = raw.get("tts_data") if isinstance(raw.get("tts_data"), list) else []
        return data, stt_data, tts_data
    if isinstance(raw, list):
        return raw, [], []
    return [], [], []


def load_cached_openrouter_models():
    """Lee el catálogo en caché local sin red; si no existe, devuelve los recomendados."""
    cache_path = config.CACHE_DIR / "openrouter-models.json"
    if cache_path.exists():
        try:
            data, stt_data, tts_data = _load_cache_payload(cache_path)
            if data or stt_data or tts_data:
                return classify_openrouter_models(data, stt_models=stt_data, tts_models=tts_data)
        except (OSError, json.JSONDecodeError):
            pass
    return classify_openrouter_models([])


def fetch_openrouter_models(keys=None, force=False, ttl_seconds=86400):
    """Obtiene los catálogos LLM, STT y TTS de OpenRouter con caché local de 24 h."""
    cache_path = config.CACHE_DIR / "openrouter-models.json"
    if not force and cache_path.exists():
        try:
            age = time.time() - cache_path.stat().st_mtime
            if age < ttl_seconds:
                data, stt_data, tts_data = _load_cache_payload(cache_path)
                if data or stt_data or tts_data:
                    return classify_openrouter_models(data, stt_models=stt_data, tts_models=tts_data)
        except (OSError, json.JSONDecodeError):
            pass
    headers = {"User-Agent": config.UA}
    api_key = (keys or {}).get("OPENROUTER_API_KEY")
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    data = _fetch_openrouter_model_list("https://openrouter.ai/api/v1/models", headers)
    try:
        stt_data = _fetch_openrouter_model_list(
            "https://openrouter.ai/api/v1/audio/transcriptions/models", headers
        )
    except Exception:
        stt_data = []
    try:
        tts_data = _fetch_openrouter_model_list(
            "https://openrouter.ai/api/v1/audio/speech/models", headers
        )
    except Exception:
        tts_data = []
    try:
        config.ensure_private_dir(config.CACHE_DIR)
        tmp = cache_path.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump({"data": data, "stt_data": stt_data, "tts_data": tts_data}, f)
        os.chmod(tmp, 0o600)
        tmp.replace(cache_path)
    except OSError:
        pass
    return classify_openrouter_models(data, stt_models=stt_data, tts_models=tts_data)


# ───────────────────────────── pulido de texto ─────────────────────────────

POLISH_PROMPT = (
    "Corriges transcripciones de voz en español. Devuelves SOLO el texto corregido, sin comentarios, "
    "sin comillas y sin explicaciones. Reglas: corrige ortografía, acentos y puntuación; separa en "
    "frases legibles; elimina muletillas (eh, em, o sea, pues) y repeticiones involuntarias; arregla "
    "palabras mal reconocidas cuando el contexto lo deje claro. NO respondas a lo que dice el texto, "
    "NO añadas información, NO resumas, NO cambies el significado ni el registro del hablante. "
    "Si no hay nada que corregir, devuelve el texto tal cual."
)


def _palabras(texto):
    """Palabras significativas, sin acentos ni signos: para comparar original y corregido."""
    t = unicodedata.normalize("NFKD", (texto or "").lower())
    t = "".join(c for c in t if not unicodedata.combining(c))
    return [w for w in re.findall(r"[a-z0-9ñ]+", t) if len(w) >= 3]


def _es_correccion(original, corregido):
    """True si el corregido parece el mismo texto arreglado (y no una respuesta o un resumen)."""
    a, b = set(_palabras(original)), set(_palabras(corregido))
    if not a:
        return True
    conservadas = len(a & b) / len(a)          # cuánto del original sigue ahí
    nuevas = len(b - a) / max(1, len(b))       # cuánto material ajeno se ha colado
    return conservadas >= 0.55 and nuevas <= 0.5


def polish_text(text, cfg, keys, session_id):
    """Pasa la transcripción por el modelo para corregirla. Ante cualquier duda, el original."""
    original = (text or "").strip()
    if not original:
        return text
    cfg_llm = dict(cfg, action="answer")      # el pulido siempre necesita el LLM
    falta = config.needed_key(cfg_llm)
    if falta and not keys.get(falta):
        return text                              # sin clave: se queda el texto tal cual
    try:
        out, _ = ask_llm([{"role": "user", "content": original}], cfg_llm, keys, session_id,
                         system=POLISH_PROMPT)
    except Exception:
        return text
    out = (out or "").strip().strip('"').strip()
    # salvaguardas: vacío, desproporcionado o que ya no sea el mismo texto -> el original
    if not out:
        return text
    if len(out) > max(200, len(original) * 3) or len(out) < len(original) * 0.3:
        return text
    if not _es_correccion(original, out):
        return text
    return out


# ───────────────────────────── Home Assistant (Assist) ─────────────────────────────

def _ha_base(cfg):
    url = (cfg.get("ha_url") or "").strip().rstrip("/")
    if not url:
        raise RuntimeError("Falta la URL de Home Assistant en ⚙ Configuración")
    if not url.startswith(("http://", "https://")):
        url = "http://" + url
    return url


def _ha_call(cfg, keys, path, payload=None, timeout=20):
    token = keys.get("HA_TOKEN")
    if not token:
        raise RuntimeError("Falta HA_TOKEN en ~/.config/dictado/keys.env")
    url = _ha_base(cfg) + path
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(url, data=data, headers={
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
        "User-Agent": config.UA,
    })
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode() or "{}")
    except urllib.error.HTTPError as e:
        if e.code == 401:
            raise RuntimeError("token de Home Assistant rechazado (401): genera otro de larga duración") from None
        if e.code == 404:
            raise RuntimeError(f"Home Assistant no conoce {path} (¿es la URL correcta?)") from None
        body = e.read().decode(errors="ignore")[:200]
        raise RuntimeError(f"Home Assistant HTTP {e.code}: {body}") from None
    except urllib.error.URLError as e:
        raise RuntimeError(f"No puedo llegar a Home Assistant en {url}: {e.reason}") from None


def ha_ping(cfg, keys):
    """Comprueba URL y token. Devuelve el mensaje de HA (normalmente 'API running.')."""
    out = _ha_call(cfg, keys, "/api/", timeout=10)
    return out.get("message") or "OK"


def ha_discover_agents(cfg, keys):
    """Agentes de conversación de HA: lista de (entity_id, nombre)."""
    estados = _ha_call(cfg, keys, "/api/states", timeout=15)
    out = []
    for e in estados:
        eid = e.get("entity_id") or ""
        if eid.startswith("conversation."):
            nombre = (e.get("attributes") or {}).get("friendly_name") or eid
            out.append((eid, nombre))
    return sorted(out, key=lambda p: (p[0] != "conversation.home_assistant", p[1].lower()))


def ha_say(text, cfg, keys):
    """Manda el texto a Assist y devuelve (respuesta_hablada, response_type)."""
    payload = {"text": text}
    if cfg.get("ha_language"):
        payload["language"] = cfg["ha_language"]
    if (cfg.get("ha_agent") or "").strip():
        payload["agent_id"] = cfg["ha_agent"].strip()
    out = _ha_call(cfg, keys, "/api/conversation/process", payload)
    resp = out.get("response") or {}
    tipo = resp.get("response_type") or ""
    hablado = (((resp.get("speech") or {}).get("plain") or {}).get("speech")) or ""
    if not hablado:
        # cuando responde sin voz, HA deja el mensaje en data
        hablado = ((resp.get("data") or {}).get("message")) or ""
    if not hablado:
        hablado = {"action_done": "Hecho.", "error": "Home Assistant no ha podido hacerlo."}.get(tipo, "Sin respuesta de Home Assistant.")
    return hablado, tipo


# ───────────────────────────── probar claves ─────────────────────────────

def probe_openrouter(key):
    """Valida la clave de OpenRouter sin gastar crédito (GET /api/v1/key)."""
    req = urllib.request.Request(
        "https://openrouter.ai/api/v1/key",
        headers={"Authorization": f"Bearer {key}", "User-Agent": config.UA},
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            data = json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"clave rechazada (HTTP {e.code})") from None
    except urllib.error.URLError as e:
        raise RuntimeError(f"sin conexión: {e.reason}") from None
    d = data.get("data") or {}
    if d.get("limit") is None:
        return "OK (sin límite de gasto)"
    left = float(d.get("limit") or 0) - float(d.get("usage") or 0)
    return f"OK (quedan ${left:.2f})"
