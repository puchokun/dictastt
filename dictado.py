#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""DictaSTT — hablas, transcribe en local (o OpenRouter) y responde con OpenRouter.

Uso:
  dictado                  abre la ventana
  dictado --toggle         atajo global: empezar/parar de grabar (arranca la app si no está)
  dictado --file a.wav [--respond]   prueba sin micro
  dictado --ask "texto"    pregunta suelta sin voz
  dictado --selftest       comprueba claves, herramientas y configuración
  dictado --config         crea config.json y keys.env de ejemplo
"""
import argparse
import os
import shutil
import signal
import subprocess
import sys
import threading
import time
import uuid

from dictado_app import __version__, i18n
from dictado_app.audio import (  # noqa: F401
    Recorder,
    RecorderVAD,
    SOUNDS,
    TONOS,
    _generar_tono,
    _play_file,
    audio_a_wav,
    cargar_silero,
    cleanup_audio,
    list_audio_sources,
    play_alert,
    preserve_recording,
    speak,
    vad_prob,
    vad_segmentar,
    wav_a_array,
)
from dictado_app.backends import (  # noqa: F401
    POLISH_PROMPT,
    RECOMMENDED_LLM_MODELS,
    RECOMMENDED_STT_MODELS,
    RECOMMENDED_TTS_MODELS,
    _es_correccion,
    _ha_base,
    _ha_call,
    _http_json,
    _palabras,
    _stream_chat,
    ask_llm,
    ask_openrouter,
    classify_openrouter_models,
    fetch_openrouter_models,
    ha_discover_agents,
    ha_ping,
    ha_say,
    load_cached_openrouter_models,
    polish_text,
    probe_openrouter,
    probe_whisper_cuda,
    resolve_whisper_device,
    transcribe,
    transcribe_local,
    transcribe_openrouter,
)
from dictado_app.config import (  # noqa: F401
    APP,
    CACHE_DIR,
    CLOSE_ACTIONS,
    CONFIG_DIR,
    CONFIG_FILE,
    DEFAULTS,
    ENTRY_SCRIPT,
    HISTORY_FILE,
    HUD_MODES,
    KEYS_FILE,
    KEYS_TEMPLATE,
    OPENROUTER_MODELS_CACHE,
    ROOT_DIR,
    RUNTIME_DIR,
    SOCK,
    STATE_DIR,
    TRAY_DOUBLE_CLICK_ACTIONS,
    UA,
    WHISPER_DEVICES,
    _a_float,
    answer_clipboard_text,
    close_action,
    ensure_private_dir,
    hud_mode,
    load_config,
    load_keys,
    minimize_to_tray,
    missing_secrets,
    mode,
    model_for,
    needed_key,
    needed_keys,
    needs_llm,
    next_hud_mode,
    save_config,
    save_keys,
    secure_file,
    secure_storage,
    set_hud_mode,
    tray_double_click_action,
    whisper_device,
)
from dictado_app.desktop import (  # noqa: F401
    COLORES_ESTADO,
    PLANTILLA_ICONO,
    PTT_KEYS,
    _NOTIFY,
    _ONE_SHOT_FLAGS,
    _alive,
    _deliver,
    _gui_pids,
    _is_gui_cmdline,
    _launch_gui,
    _read_socket_command,
    _ventana_ajena,
    _wait_ready,
    acquire_instance_lock,
    active_window_title,
    borrar_caracteres,
    copy_to_clipboard,
    generar_icono,
    notify,
    paste_clipboard,
    ptt_monitor,
    release_instance_lock,
    send_toggle,
    tecla_pulsada,
    type_text,
)
from dictado_app.gui import run_gui  # noqa: F401
from dictado_app.history import (  # noqa: F401
    apply_replacements,
    historial_add,
    historial_clear,
    historial_load,
)


def cmd_config():
    ensure_private_dir(CONFIG_DIR)
    if not CONFIG_FILE.exists():
        save_config(DEFAULTS)
    if not KEYS_FILE.exists():
        fd = os.open(KEYS_FILE, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(KEYS_TEMPLATE)
    secure_file(CONFIG_FILE)
    secure_file(KEYS_FILE)
    print(f"Config: {CONFIG_FILE}")
    print(f"Claves: {KEYS_FILE}")
    return 0


def cmd_selftest(cfg, keys):
    ok = True

    def check(name, cond, detail=""):
        nonlocal ok
        print(f"{'OK  ' if cond else 'FALTA'} {name}{(' — ' + detail) if detail else ''}")
        ok = ok and cond

    clave_llm = needed_key(cfg)
    m = mode(cfg)
    stt = cfg.get("stt_backend", "local")
    tts = cfg.get("tts_backend", "off")

    # Las claves de STT/TTS son independientes de que el modo use o no un LLM.
    for clave in needed_keys(cfg):
        if clave == "OPENROUTER_API_KEY":
            usos = []
            if clave_llm == clave:
                usos.append("respuestas")
            if stt == "openrouter":
                usos.append("STT")
            if tts == "openrouter" and cfg.get("speak_replies", False):
                usos.append("TTS")
            detalle = "necesaria para " + ", ".join(usos)
        elif clave == "HA_TOKEN":
            detalle = "token de larga duración de Home Assistant"
        else:
            detalle = model_for(cfg)
        check(clave, bool(keys.get(clave)), detalle)
    if m == "transcribe" and not clave_llm:
        check("modo dictado", True, "solo transcribe: no necesita clave de LLM")
    if m == "homeassistant":
        check("ha_url", bool((cfg.get("ha_url") or "").strip()), cfg.get("ha_url") or "sin URL")
        if (cfg.get("ha_url") or "").strip() and keys.get("HA_TOKEN"):
            try:
                check("Home Assistant", True, ha_ping(cfg, keys))
            except Exception as e:
                check("Home Assistant", False, str(e))

    if "OPENROUTER_API_KEY" in needed_keys(cfg) and keys.get("OPENROUTER_API_KEY"):
        try:
            check("OpenRouter (clave)", True, probe_openrouter(keys["OPENROUTER_API_KEY"]))
        except Exception as e:
            check("OpenRouter (clave)", False, str(e))
    if cfg.get("feedback_sound", True) or cfg.get("feedback_notify", True):
        check("avisos (paplay/canberra/notify-send)",
              bool(shutil.which("paplay") or shutil.which("canberra-gtk-play") or shutil.which("notify-send")),
              "pitido y notificaciones de estado")
    if stt == "local":
        try:
            import faster_whisper  # noqa
            check("faster-whisper", True)
            cuda_info = probe_whisper_cuda()
            dev, ctype, cuda_err = resolve_whisper_device(cfg, probe=cuda_info)
            requested = whisper_device(cfg)
            if requested == "cuda" and cuda_err:
                check("Whisper dispositivo", False, cuda_err)
            elif requested == "auto" and not cuda_info["available"] and cuda_info["gpu_count"] > 0:
                missing = ", ".join(cuda_info["missing"])
                check(
                    "Whisper dispositivo",
                    True,
                    f"{dev} ({ctype}) · GPU NVIDIA detectada; falta opcional {missing}",
                )
            else:
                check("Whisper dispositivo", True, f"{dev} ({ctype}) [config: {requested}]")
        except ImportError:
            check("faster-whisper", False, "instálalo en el venv")
    if cfg.get("vad_stop"):
        check("Silero VAD", cargar_silero() is not None,
              "si falla, la app avisará y usará parada manual")
    if cfg.get("ptt_enabled"):
        try:
            from Xlib import display  # noqa
            check("python-xlib", True)
        except ImportError:
            check("python-xlib", False, "instala python-xlib en el venv o python3-xlib")
    check("parecord o ffmpeg", bool(shutil.which("parecord") or shutil.which("ffmpeg") or shutil.which("arecord")))
    if not cfg.get("speak_replies", False):
        check("TTS", True, "desactivada; no necesita clave")
    elif tts == "openrouter":
        check("TTS OpenRouter", bool(keys.get("OPENROUTER_API_KEY")))
    elif tts == "piper":
        check("TTS Piper", bool(cfg.get("piper_model") and shutil.which("piper")))
    elif tts in ("off", "", None):
        check("TTS", False, "la voz está activada pero no hay backend elegido")
    else:
        check("TTS local", bool(shutil.which("espeak-ng") or shutil.which("espeak") or shutil.which("spd-say")))
    try:
        import gi  # noqa
        gi.require_version("Gtk", "3.0")
        gi.require_version("Gdk", "3.0")
        from gi.repository import Gdk, Gtk  # noqa
        check("GTK3 (gi)", True)
    except Exception as e:
        check("GTK3 (gi)", False, str(e))
    if clave_llm and keys.get(clave_llm):
        try:
            text, _ = ask_llm([{"role": "user", "content": "Responde solo: ok"}], cfg, keys)
            check(f"respuestas por OpenRouter ({model_for(cfg)})", bool(text), repr(text[:40]))
        except Exception as e:
            check(f"respuestas por OpenRouter ({model_for(cfg)})", False, str(e))
    return 0 if ok else 1


def main():
    parser = argparse.ArgumentParser(description="DictaSTT: voz → texto → respuesta (Linux Mint)")
    parser.add_argument("--version", action="version", version=f"DictaSTT {__version__}")
    parser.add_argument("--gui", action="store_true", help="(interno) abre la ventana")
    parser.add_argument("--minimized", action="store_true", help="inicia oculta en la bandeja del sistema")
    parser.add_argument("--toggle", action="store_true", help="atajo global: empezar/parar de grabar")
    parser.add_argument("--mode", choices=["answer", "transcribe", "homeassistant"],
                        help="con --toggle: cambia al modo indicado antes de grabar")
    parser.add_argument("--cancel", action="store_true", help="cancela y descarta la grabación en curso")
    parser.add_argument("--stop-tts", action="store_true", help="detiene la lectura en voz alta en curso")
    parser.add_argument("--undo", action="store_true", help="borra lo último insertado en la ventana activa")
    parser.add_argument("--repeat", action="store_true", help="vuelve a insertar el último dictado")
    parser.add_argument("--ptt-test", metavar="SEGUNDOS", type=int, nargs="?", const=15, default=None,
                        help="prueba la tecla de manos libres durante N segundos (por defecto 15) y sale")
    parser.add_argument("--ptt-key", metavar="TECLA", help="con --ptt-test: XF86Calculator, Scroll_Lock o Control_R")
    parser.add_argument("--vad-monitor", metavar="SEGUNDOS", type=int, nargs="?", const=10, default=None,
                        help="muestra la probabilidad de voz del micrófono durante N segundos y sale")
    parser.add_argument("--file", help="transcribe un WAV sin usar el micro")
    parser.add_argument("--respond", action="store_true", help="con --file: pide respuesta al LLM")
    parser.add_argument("--mem", action="store_true", help="con --file: transcribe desde memoria, sin fichero temporal")
    parser.add_argument("--polish", action="store_true", help="con --file: corrige la transcripción con el LLM")
    parser.add_argument("--ask", help="pregunta de texto directa al LLM")
    parser.add_argument("--ha", metavar="TEXTO", help="manda una frase a Home Assistant (Assist) y muestra la respuesta")
    parser.add_argument("--agent", metavar="AGENT_ID", help="con --ha: agente de conversación de HA (p. ej. conversation.google_ai_conversation)")
    parser.add_argument("--stt", choices=["local", "openrouter"], help="forzar backend STT en --file")
    parser.add_argument("--config", action="store_true", help="crea config.json y keys.env")
    parser.add_argument("--selftest", action="store_true", help="comprueba todo")
    args = parser.parse_args()

    # Todo lo creado por la app (WAV, config, caché y temporales) nace privado.
    os.umask(0o077)
    secure_storage()
    cfg = load_config()
    if args.minimized:
        cfg["start_minimized"] = True
    i18n.set_language(cfg.get("ui_language", "auto"))
    if args.config:
        return cmd_config()
    keys = load_keys()
    if args.selftest:
        return cmd_selftest(cfg, keys)
    if args.file:
        if args.stt:
            cfg["stt_backend"] = args.stt
        fuente = args.file
        if args.mem:
            try:
                fuente = wav_a_array(args.file)
                print(f"[memoria] {len(fuente)/16000:.2f} s a 16 kHz, sin fichero temporal",
                      file=sys.stderr)
            except Exception as e:
                print(f"[error] no puedo cargar el WAV en memoria: {e}", file=sys.stderr)
                return 1
        try:
            text, cost = transcribe(fuente, cfg, keys)
        except Exception as e:
            print(f"[error] {e}", file=sys.stderr)
            return 1
        print(f"TRANSCRIPCIÓN: {text}")
        if cost is not None:
            print(f"coste STT: ${cost:.5f}", file=sys.stderr)
        if args.polish:
            pulido = polish_text(text, cfg, keys, str(uuid.uuid4()))
            print(f"PULIDO:        {pulido}")
            if pulido.strip() == text.strip():
                print("[el modelo no cambió nada]", file=sys.stderr)
        if args.respond:
            piece = lambda p: (sys.stdout.write(p), sys.stdout.flush())
            try:
                answer, usage = ask_llm([{"role": "user", "content": text}], cfg, keys, str(uuid.uuid4()),
                                        on_delta=piece)
            except Exception as e:
                print(f"\n[error] {e}", file=sys.stderr)
                return 1
            print()
            if usage:
                print(f"[usage] {usage}", file=sys.stderr)
        return 0
    if args.ptt_test is not None:
        clave = args.ptt_key or cfg.get("ptt_key", "Scroll_Lock")
        codigo = PTT_KEYS.get(clave, 78)
        print(f"Vigilando {clave} (keycode {codigo}) durante {args.ptt_test} s · pulsa la tecla ahora")
        parar = threading.Event()
        hilo = threading.Thread(
            target=ptt_monitor,
            args=(codigo, lambda: print("  PULSADA"), lambda: print("  SOLTADA"), parar),
            kwargs={"al_estado": lambda t: print("estado:", t)},
        )
        hilo.start()
        try:
            time.sleep(args.ptt_test)
        except KeyboardInterrupt:
            pass
        parar.set()
        hilo.join(timeout=3)
        print("fin de la prueba")
        return 0
    if args.vad_monitor is not None:
        modelo = cargar_silero()
        if modelo is None:
            print("[error] no puedo cargar el modelo Silero VAD", file=sys.stderr)
            return 1
        import numpy as np
        if shutil.which("parecord"):
            cmd = ["parecord", "--device=@DEFAULT_SOURCE@", "--raw", "--format=s16le",
                   "--rate=16000", "--channels=1"]
        elif shutil.which("ffmpeg"):
            cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-f", "pulse", "-i", "default",
                   "-f", "s16le", "-acodec", "pcm_s16le", "-ar", "16000", "-ac", "1", "-"]
        elif shutil.which("arecord"):
            cmd = ["arecord", "-f", "S16_LE", "-r", "16000", "-c", "1", "-t", "raw", "-q"]
        else:
            print("[error] No hay grabador de audio: instala pulseaudio-utils (parecord) o ffmpeg",
                  file=sys.stderr)
            return 1
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        umbral = float(cfg.get("vad_threshold", 0.5))
        print(f"Escuchando {args.vad_monitor} s (umbral {umbral}) · habla y luego cállate para comparar")
        h = np.zeros((1, 1, 128), dtype=np.float32)
        c = np.zeros((1, 1, 128), dtype=np.float32)
        ctx = np.zeros(64, dtype=np.float32)
        inicio, ventana = time.time(), []
        try:
            while time.time() - inicio < args.vad_monitor:
                trozos = b""
                while len(trozos) < 1024:
                    if proc.poll() is not None:
                        trozos = b""
                        break
                    chunk = proc.stdout.read(1024 - len(trozos))
                    if not chunk:
                        trozos = b""
                        break
                    trozos += chunk
                if not trozos:
                    print("[error] el micrófono no entrega datos", file=sys.stderr)
                    break
                bloque = np.frombuffer(trozos, dtype="<i2").astype(np.float32) / 32768.0
                prob, h, c, ctx = vad_prob(modelo, bloque, h, c, ctx)
                ventana.append(prob)
                if len(ventana) >= 16:                 # medio segundo
                    media = sum(ventana) / len(ventana)
                    barra = "█" * int(round(media * 24))
                    marca = "VOZ " if media >= umbral else "    "
                    print(f"  {time.time()-inicio:5.1f}s {marca}{media:4.2f} {barra}")
                    ventana = []
        except KeyboardInterrupt:
            pass
        finally:
            try:
                proc.send_signal(signal.SIGINT)
                proc.wait(timeout=2)
            except Exception:
                pass
        print("fin · si el silencio no baja de", umbral, "sube el umbral en ⚙ (vad_threshold)")
        return 0
    if args.ha:
        if args.agent:
            cfg["ha_agent"] = args.agent
        try:
            dicho, tipo = ha_say(args.ha, cfg, keys)
        except Exception as e:
            print(f"[error] {e}", file=sys.stderr)
            return 1
        print(f"HOME ASSISTANT [{tipo or 'sin tipo'}]: {dicho}")
        return 0
    if args.ask:
        piece = lambda p: (sys.stdout.write(p), sys.stdout.flush())
        try:
            answer, usage = ask_llm([{"role": "user", "content": args.ask}], cfg, keys, str(uuid.uuid4()),
                                    on_delta=piece)
        except Exception as e:
            print(f"\n[error] {e}", file=sys.stderr)
            return 1
        print()
        return 0
    if args.toggle:
        return send_toggle(mode=args.mode)
    if args.cancel:
        return 0 if _deliver(b"cancel\n") else 1
    if args.stop_tts:
        return 0 if _deliver(b"stop-tts\n") else 1
    if args.undo:
        return 0 if _deliver(b"undo\n") else 1
    if args.repeat:
        return 0 if _deliver(b"repeat\n") else 1
    if _deliver(b"show\n"):
        return 0            # instancia única: ya había una ventana, la hemos enfocado
    lock_fd = acquire_instance_lock()
    if lock_fd is None:
        if _wait_ready(2.0) and _deliver(b"show\n"):
            return 0
        print("[dictado] DictaSTT ya está abierto o arrancando; no se abre otra instancia.",
              file=sys.stderr)
        return 1
    try:
        return run_gui(cfg, keys)
    finally:
        release_instance_lock(lock_fd)


if __name__ == "__main__":
    sys.exit(main())
