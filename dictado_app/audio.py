"""Grabación de audio, Silero VAD, conversión WAV, alertas sonoras y TTS."""

import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

from . import config

# ───────────────────────────── avisos: sonido ─────────────────────────────

SOUNDS = {
    "start": "message-new-instant",   # empieza a grabar
    "stop": "complete",               # deja de grabar
    "done": "dialog-information",     # resultado listo
}

# tonos suaves generados por nosotros: cortos y a bajo volumen, para no dar sustos
TONOS = {
    "start": (920.0, 38, 0.09),       # (Hz, milisegundos, amplitud) · suave pero audible
    "stop": (760.0, 55, 0.10),        # dejar de grabar: un pelín más largo y notorio
    "done": (1180.0, 45, 0.08),       # resultado listo: distinto, para no confundirlos
}


def _generar_tono(kind):
    """Crea (una vez) un WAV diminuto y suave para el aviso. Devuelve la ruta o None."""
    datos = TONOS.get(kind)
    if not datos:
        return None
    freq, ms, vol = datos
    destino = config.CACHE_DIR / f"tono-{kind}.wav"
    try:
        if destino.exists() and destino.stat().st_size > 44:
            return destino
        import numpy as np
        import wave as _wave
        rate = 16000
        n = max(64, int(rate * ms / 1000))
        t = np.arange(n) / rate
        fundido = 8                                     # ms de subida y bajada
        env = np.ones(n)
        k = max(1, int(rate * fundido / 1000))
        env[:k] = np.linspace(0, 1, k)
        env[-k:] = np.linspace(1, 0, k)
        muestra = (vol * env * np.sin(2 * np.pi * freq * t) * 32767).astype("<i2")
        config.ensure_private_dir(config.CACHE_DIR)
        with _wave.open(str(destino), "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(rate)
            w.writeframes(muestra.tobytes())
        return destino
    except Exception:
        return None


def play_alert(kind):
    """Pitido corto y discreto. Usa el tono generado y, si falla, el tema del escritorio."""
    propio = _generar_tono(kind)
    if propio and shutil.which("paplay"):
        try:
            subprocess.Popen(["paplay", str(propio)], stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL)
            return True
        except Exception:
            pass
    name = SOUNDS.get(kind)
    if not name:
        return False
    file = Path(f"/usr/share/sounds/freedesktop/stereo/{name}.oga")
    if shutil.which("paplay") and file.exists():
        try:
            subprocess.Popen(["paplay", str(file)], stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL)
            return True
        except Exception:
            pass
    if shutil.which("canberra-gtk-play"):
        try:
            subprocess.Popen(["canberra-gtk-play", "-i", name], stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL)
            return True
        except Exception:
            pass
    return False


# ───────────────────────────── conversión y limpieza WAV ─────────────────────────────

def wav_a_array(ruta, rate=16000):
    """Lee un WAV y lo devuelve como array float32 mono a la tasa pedida (para probar sin micrófono)."""
    import wave as _wave
    import numpy as np
    with _wave.open(str(ruta)) as w:
        canales, ancho, sr = w.getnchannels(), w.getsampwidth(), w.getframerate()
        crudo = w.readframes(w.getnframes())
    if ancho != 2:
        raise RuntimeError("solo WAV de 16 bits")
    datos = np.frombuffer(crudo, dtype="<i2").astype(np.float32) / 32768.0
    if canales > 1:
        datos = datos.reshape(-1, canales).mean(axis=1)
    if sr != rate:
        destino = np.arange(int(len(datos) * rate / sr))
        datos = np.interp(destino * sr / rate, np.arange(len(datos)), datos).astype(np.float32)
    return datos


def audio_a_wav(audio, rate=16000):
    import io as _io
    import wave as _wave
    import numpy as np
    muestras = np.clip(np.asarray(audio, dtype=np.float32), -1.0, 1.0)
    pcm = (muestras * 32767).astype("<i2").tobytes()
    buf = _io.BytesIO()
    with _wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm)
    return buf.getvalue()


def cleanup_audio(path, cfg):
    """Borra el WAV temporal incluso si el STT falla; respeta keep_recording."""
    if hasattr(path, "shape") or cfg.get("keep_recording", False):
        return False
    try:
        Path(path).unlink(missing_ok=True)
        return True
    except (OSError, TypeError):
        return False


def preserve_recording(path, cfg):
    """Promueve una captura válida a ultima-grabacion.wav sin perder la anterior antes de tiempo."""
    if not cfg.get("keep_recording", False):
        return path
    if hasattr(path, "shape"):
        if len(path) == 0:
            return path
        tmp = None
        try:
            config.ensure_private_dir(config.STATE_DIR)
            destino = config.STATE_DIR / "ultima-grabacion.wav"
            tmp = config.STATE_DIR / f".ultima-grabacion-{uuid.uuid4().hex}.tmp"
            data = audio_a_wav(path)
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "wb") as f:
                f.write(data)
            tmp.replace(destino)
            config.secure_file(destino)
        except (OSError, TypeError, ValueError):
            if tmp is not None:
                try:
                    tmp.unlink(missing_ok=True)
                except OSError:
                    pass
        return path
    try:
        origen = Path(path)
        destino = config.STATE_DIR / "ultima-grabacion.wav"
        config.ensure_private_dir(config.STATE_DIR)
        if origen != destino:
            origen.replace(destino)
        config.secure_file(destino)
        return destino
    except (OSError, TypeError):
        return path


# ───────────────────────────── Silero VAD: cortar al dejar de hablar ─────────────────────────────

_vad_modelo = None
_vad_lock = threading.Lock()


def cargar_silero():
    """Carga Silero una vez; si falla, devuelve None y permite reintentar después."""
    global _vad_modelo
    with _vad_lock:
        if _vad_modelo is not None:
            return _vad_modelo
        try:
            import onnxruntime
            import faster_whisper
            ruta = Path(faster_whisper.__file__).parent / "assets" / "silero_vad_v6.onnx"
            opciones = onnxruntime.SessionOptions()
            opciones.inter_op_num_threads = 1
            opciones.intra_op_num_threads = 1
            opciones.enable_cpu_mem_arena = False
            opciones.log_severity_level = 4
            _vad_modelo = onnxruntime.InferenceSession(
                str(ruta), providers=["CPUExecutionProvider"], sess_options=opciones)
        except Exception:
            # No cachear el fallo: instalar/reparar onnxruntime no exigirá reiniciar.
            return None
        return _vad_modelo


def vad_prob(modelo, bloque, h, c, contexto):
    """Probabilidad de voz en un bloque de 512 muestras. Mantiene el estado (h, c)."""
    import numpy as np
    entrada = np.concatenate([contexto, bloque]).reshape(1, -1).astype(np.float32)
    probs, h, c = modelo.run(["speech_probs", "hn", "cn"],
                             {"input": entrada, "h": h, "c": c})
    nuevo_contexto = bloque[-64:].copy()
    return float(np.ravel(probs)[-1]), h, c, nuevo_contexto


def vad_segmentar(bloques, cfg, modelo=None, al_hablar=None):
    """Máquina de estados del dictado con VAD. Función pura: recibe bloques de 512 muestras.

    Devuelve (audio_float32, motivo). Motivos: silencio, no se detectó voz, duración máxima,
    cancelado o fin de los bloques.
    """
    import numpy as np
    from collections import deque

    rate, tam = 16000, 512
    umbral = float(cfg.get("vad_threshold", 0.5))
    silencio_limite = float(cfg.get("vad_silence_s", config.DEFAULTS["vad_silence_s"]))
    espera_max = float(cfg.get("vad_initial_wait_s", config.DEFAULTS["vad_initial_wait_s"]))
    maximo = float(cfg.get("max_record_seconds", 120))
    prebuffer = deque(maxlen=max(1, int(rate * 0.5 / tam)))    # 0,5 s antes de la voz
    h = np.zeros((1, 1, 128), dtype=np.float32)
    c = np.zeros((1, 1, 128), dtype=np.float32)
    contexto = np.zeros(64, dtype=np.float32)
    acumulado = []
    hablando, silencio, motivo = False, 0.0, ""
    tiempo_audio = 0.0            # segundos de audio procesado, no de reloj: determinista

    for bloque in bloques:
        bloque = np.asarray(bloque, dtype=np.float32)
        if len(bloque) != tam:
            break
        if modelo is not None:
            prob, h, c, contexto = vad_prob(modelo, bloque, h, c, contexto)
        else:
            prob, contexto = 1.0, bloque[-64:].copy()          # sin Silero: graba y ya
        tiempo_audio += tam / rate
        if not hablando:
            prebuffer.append(bloque)
            if prob >= umbral:
                hablando = True
                acumulado.extend(prebuffer)                    # recupera la primera sílaba
                prebuffer.clear()
                silencio = 0.0
                if al_hablar:
                    al_hablar()
            elif tiempo_audio >= espera_max:
                motivo = "no se detectó voz"
                break
        else:
            acumulado.append(bloque)
            if prob < umbral:
                silencio += tam / rate
                if silencio >= silencio_limite:
                    motivo = "silencio"
                    break
            else:
                silencio = 0.0
        if tiempo_audio >= maximo:
            motivo = "duración máxima"
            break
    else:
        motivo = motivo or "fin de los bloques"
    return (np.concatenate(acumulado) if acumulado else None), motivo


# ───────────────────────────── fuentes de audio ─────────────────────────────

def list_audio_sources():
    """Lista los micrófonos disponibles vía pactl (excluye monitores de salida)."""
    if not shutil.which("pactl"):
        return []
    try:
        r = subprocess.run(["pactl", "list", "short", "sources"],
                           capture_output=True, text=True, timeout=3)
        if r.returncode != 0:
            return []
        sources = []
        for line in r.stdout.splitlines():
            parts = line.split("\t")
            if len(parts) < 2:
                continue
            name = parts[1].strip()
            if not name or name.endswith(".monitor"):
                continue
            sources.append((name, name))
        return sorted(sources, key=lambda pair: pair[0].lower())
    except Exception:
        return []


# ───────────────────────────── grabadores ─────────────────────────────

PARECORD_LATENCY_MS = 40


class RecorderVAD:
    """Graba en crudo y corta sola cuando dejas de hablar.

    - parecord --raw (sin escribir WAV: el audio vive en memoria)
    - bloques exactos de 512 muestras (32 ms) a 16 kHz mono
    - pre_buffer de 0,5 s para no comerse la primera sílaba
    - corte tras N segundos de silencio, tope de espera inicial y tope de duración
    """

    def __init__(self, cfg, al_terminar=None, al_hablar=None, modelo=None, on_level=None):
        self.cfg = cfg
        self.al_terminar = al_terminar or (lambda motivo: None)
        self.al_hablar = al_hablar or (lambda: None)
        self.modelo = modelo
        self.on_level = on_level
        self._last_level_ts = 0.0
        self.proc = None
        self.audio = None
        self.motivo = ""
        self.parar = threading.Event()
        self.cancelar = threading.Event()
        self.hablando_ya = False
        self.rate = 16000
        self.bloque = 512

    def _abrir_mic(self):
        source = (self.cfg.get("audio_source") or "").strip()
        if shutil.which("parecord"):
            cmd = ["parecord", f"--device={source or '@DEFAULT_SOURCE@'}",
                   f"--latency-msec={PARECORD_LATENCY_MS}",
                   "--raw", "--format=s16le", "--rate=16000", "--channels=1"]
        elif shutil.which("ffmpeg"):
            cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-f", "pulse",
                   "-i", source or "default",
                   "-f", "s16le", "-acodec", "pcm_s16le", "-ar", "16000", "-ac", "1", "-"]
        elif shutil.which("arecord"):
            cmd = ["arecord", "-f", "S16_LE", "-r", "16000", "-c", "1", "-t", "raw", "-q"]
        else:
            raise RuntimeError("No hay grabador de audio: instala pulseaudio-utils (parecord) o ffmpeg")
        # stderr a /dev/null: si nadie lo lee, un pipe lleno bloquearía parecord y el audio
        return subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)

    def start(self):
        self.proc = self._abrir_mic()
        self.hilo = threading.Thread(target=self._bucle, daemon=True)
        self.hilo.start()

    def _leer_bloque(self):
        """Lee exactamente 1024 bytes (512 muestras s16le). None si se corta."""
        trozos = b""
        while len(trozos) < self.bloque * 2:
            if self.proc.poll() is not None:
                return None
            datos = self.proc.stdout.read(self.bloque * 2 - len(trozos))
            if not datos:
                return None
            trozos += datos
        return trozos

    def _bloques_del_mic(self):
        """Generador: convierte la entrada cruda del micrófono en bloques float32."""
        import numpy as np
        while not self.parar.is_set():
            crudo = self._leer_bloque()
            if crudo is None:
                return
            bloque = np.frombuffer(crudo, dtype="<i2").astype(np.float32) / 32768.0
            if self.on_level is not None:
                now = time.monotonic()
                if now - self._last_level_ts >= 0.07:
                    self._last_level_ts = now
                    try:
                        rms = float(np.sqrt(np.mean(bloque * bloque)))
                        self.on_level(rms)
                    except Exception:
                        pass
            yield bloque
            if self.cancelar.is_set():
                return

    def _bucle(self):
        """Escucha en un hilo aparte y delega la decisión en vad_segmentar."""
        try:
            modelo = self.modelo if self.modelo is not None else cargar_silero()
            if modelo is None:
                raise RuntimeError("Silero VAD no está disponible; usa la parada manual")
            self.audio, motivo = vad_segmentar(
                self._bloques_del_mic(), self.cfg, modelo, al_hablar=self.al_hablar)
            self.motivo = "cancelado" if self.cancelar.is_set() else motivo
            if self.motivo == "cancelado":
                self.audio = None
        except Exception as e:
            self.motivo = f"error de audio: {e}"
            self.audio = None
        finally:
            self._cerrar()
            self.al_terminar(self.motivo or "parada manual")

    def _cerrar(self):
        if not self.proc:
            return
        try:
            self.proc.send_signal(signal.SIGINT)   # parecord cierra limpio
            self.proc.wait(timeout=2)
        except Exception:
            try:
                self.proc.kill()
            except Exception:
                pass
        finally:
            self.proc = None

    def stop(self):
        """Parada manual: corta, espera a que el hilo cierre y devuelve el audio."""
        self.parar.set()
        if self.proc is not None:
            try:
                self.proc.send_signal(signal.SIGINT)   # desbloquea la lectura
            except Exception:
                pass
        hilo = getattr(self, "hilo", None)
        if hilo is not None and hilo.is_alive():
            hilo.join(timeout=3)
        return self.audio

    def cancel(self):
        self.cancelar.set()
        self.parar.set()
        self.audio = None
        if self.proc is not None:
            try:
                self.proc.send_signal(signal.SIGINT)  # desbloquea la lectura sin esperar en GTK
            except Exception:
                pass


class Recorder:
    def __init__(self, out_path, source=""):
        self.out = Path(out_path)
        self.source = (source or "").strip()
        self.proc = None

    def start(self):
        if shutil.which("parecord"):
            cmd = ["parecord", f"--device={self.source or '@DEFAULT_SOURCE@'}",
                   f"--latency-msec={PARECORD_LATENCY_MS}",
                   "--format=s16le", "--rate=16000", "--channels=1", "--file-format=wav", str(self.out)]
        elif shutil.which("ffmpeg"):
            cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "pulse",
                   "-i", self.source or "default", "-ar", "16000", "-ac", "1", str(self.out)]
        elif shutil.which("arecord"):
            cmd = ["arecord", "-f", "S16_LE", "-r", "16000", "-c", "1", "-t", "wav", str(self.out)]
        else:
            raise RuntimeError("No hay grabador de audio: instala pulseaudio-utils (parecord) o ffmpeg")
        # Crear el WAV con 600 antes de arrancar el grabador; no depende del umask del usuario.
        config.ensure_private_dir(self.out.parent)
        fd = os.open(self.out, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        os.close(fd)
        config.secure_file(self.out)
        # No dejar stderr en una tubería sin lector: podría bloquear al grabador.
        self.proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def stop(self):
        if not self.proc:
            return self.out
        try:
            self.proc.send_signal(signal.SIGINT)          # parecord cierra el WAV limpiamente
            self.proc.wait(timeout=2)
        except Exception:
            try:
                self.proc.terminate()
                self.proc.wait(timeout=2)
            except Exception:
                self.proc.kill()
        self.proc = None
        if not self.out.exists() or self.out.stat().st_size < 100:
            raise RuntimeError("No se ha grabado audio (¿micro desconectado o en silencio?)")
        config.secure_file(self.out)
        return self.out


# ───────────────────────────── TTS ─────────────────────────────

_tts_lock = threading.Lock()
_tts_stop_event = threading.Event()
_tts_procs = set()
_tts_active = False
_tts_gen = 0


def _register_tts_proc(proc):
    if proc is None:
        return
    with _tts_lock:
        _tts_procs.add(proc)
        should_kill = _tts_stop_event.is_set()
    if should_kill:
        try:
            proc.terminate()
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass


def _unregister_tts_proc(proc):
    if proc is None:
        return
    with _tts_lock:
        _tts_procs.discard(proc)


def is_speaking():
    """True si hay una reproducción TTS en curso."""
    with _tts_lock:
        return _tts_active or bool(_tts_procs)


def stop_speaking():
    """Detiene inmediatamente cualquier reproducción TTS en curso."""
    global _tts_active
    with _tts_lock:
        was_active = _tts_active or bool(_tts_procs)
        _tts_stop_event.set()
        procs = list(_tts_procs)
        _tts_procs.clear()
        _tts_active = False
    for proc in procs:
        try:
            proc.terminate()
        except Exception:
            pass
    for proc in procs:
        try:
            proc.kill()
        except Exception:
            pass
    return was_active


def _play_file(path, track_tts=False):
    for player in (["paplay"], ["aplay", "-q"], ["ffplay", "-nodisp", "-autoexit", "-loglevel", "quiet"]):
        if shutil.which(player[0]):
            if not track_tts:
                return subprocess.run(player + [str(path)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0
            proc = None
            try:
                proc = subprocess.Popen(player + [str(path)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                _register_tts_proc(proc)
                return proc.wait() == 0
            finally:
                _unregister_tts_proc(proc)
    return False


def _stream_audio_stream(http_response, fmt):
    """Reproduce audio en streaming vía ffplay o ffmpeg|paplay. Devuelve True si sonó bien."""
    if _tts_stop_event.is_set():
        return True
    ffplay = shutil.which("ffplay")
    if ffplay:
        proc = None
        try:
            proc = subprocess.Popen(
                [ffplay, "-nodisp", "-autoexit", "-loglevel", "quiet", "-i", "pipe:0"],
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            _register_tts_proc(proc)
            while not _tts_stop_event.is_set():
                chunk = http_response.read(4096)
                if not chunk:
                    break
                proc.stdin.write(chunk)
            try:
                proc.stdin.close()
            except Exception:
                pass
            if _tts_stop_event.is_set():
                return True
            return proc.wait(timeout=120) == 0
        except Exception:
            if _tts_stop_event.is_set():
                return True
            if proc is not None:
                try:
                    proc.kill()
                except Exception:
                    pass
            return False
        finally:
            _unregister_tts_proc(proc)

    ffmpeg = shutil.which("ffmpeg")
    paplay = shutil.which("paplay")
    if ffmpeg and paplay:
        dec = None
        ply = None
        try:
            dec = subprocess.Popen(
                [ffmpeg, "-hide_banner", "-loglevel", "error",
                 "-f", fmt, "-i", "pipe:0", "-f", "wav", "pipe:1"],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
            )
            _register_tts_proc(dec)
            ply = subprocess.Popen(
                [paplay],
                stdin=dec.stdout,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            _register_tts_proc(ply)
            if dec.stdout is not None:
                dec.stdout.close()
            while not _tts_stop_event.is_set():
                chunk = http_response.read(4096)
                if not chunk:
                    break
                dec.stdin.write(chunk)
            try:
                dec.stdin.close()
            except Exception:
                pass
            if _tts_stop_event.is_set():
                return True
            dec_rc = dec.wait(timeout=120)
            ply_rc = ply.wait(timeout=120)
            return dec_rc == 0 and ply_rc == 0
        except Exception:
            if _tts_stop_event.is_set():
                return True
            for p in (dec, ply):
                if p is not None:
                    try:
                        p.kill()
                    except Exception:
                        pass
            return False
        finally:
            _unregister_tts_proc(dec)
            _unregister_tts_proc(ply)

    return False


def speak(text, cfg, keys, on_error=None, on_state=None, _nested=False):
    """Lee la respuesta. Devuelve True si ha podido hablar."""
    global _tts_active, _tts_gen

    def _report_error(msg):
        if _tts_stop_event.is_set():
            return
        print(f"[dictado] TTS error: {msg}", file=sys.stderr)
        if on_error is not None:
            try:
                on_error(msg)
            except Exception:
                pass

    if not text.strip():
        return False
    backend = cfg.get("tts_backend", "off")
    if backend == "off":
        return False

    my_gen = _tts_gen
    if not _nested:
        stop_speaking()
        with _tts_lock:
            _tts_stop_event.clear()
            _tts_gen += 1
            my_gen = _tts_gen
            _tts_active = True
        if on_state is not None:
            try:
                on_state(True)
            except Exception:
                pass

    try:
        tmpdir = Path(tempfile.gettempdir())
        if backend == "piper" and cfg.get("piper_model") and shutil.which("piper"):
            out = tmpdir / f"dictado-tts-{os.getpid()}-{uuid.uuid4().hex}.wav"
            proc = None
            try:
                fd = os.open(out, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
                os.close(fd)
                config.secure_file(out)
                proc = subprocess.Popen(
                    ["piper", "--model", cfg["piper_model"], "--output_file", str(out)],
                    stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                )
                _register_tts_proc(proc)
                proc.communicate(input=text.encode())
                if _tts_stop_event.is_set():
                    return False
                if proc.returncode == 0 and out.exists():
                    return _play_file(out, track_tts=True)
            finally:
                _unregister_tts_proc(proc)
                out.unlink(missing_ok=True)
            if _tts_stop_event.is_set():
                return False
            cfg = dict(cfg, tts_backend="espeak")
            return speak(text, cfg, keys, on_error=on_error, on_state=on_state, _nested=True)
        if backend == "espeak":
            for exe in ("espeak-ng", "espeak", "spd-say"):
                if shutil.which(exe):
                    args = [exe, "-v", "es", text] if exe != "spd-say" else [exe, "-l", "es", text]
                    proc = None
                    try:
                        proc = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                        _register_tts_proc(proc)
                        return proc.wait() == 0
                    finally:
                        _unregister_tts_proc(proc)
            _report_error("sin espeak-ng/espeak/spd-say instalado")
            return False
        if backend == "openrouter":
            key = keys.get("OPENROUTER_API_KEY")
            if not key:
                _report_error("falta OPENROUTER_API_KEY")
                return False
            can_stream = bool(shutil.which("ffplay") or (shutil.which("ffmpeg") and shutil.which("paplay")))
            formats = ["mp3", "wav"] if can_stream else ["wav"]
            last_error = ""

            def _make_req(fmt, include_voice=True):
                payload = {
                    "model": cfg["openrouter_tts_model"],
                    "input": text,
                    "response_format": fmt,
                }
                voice = (cfg.get("tts_voice_openrouter") or "").strip()
                if include_voice and voice:
                    payload["voice"] = voice
                return urllib.request.Request(
                    "https://openrouter.ai/api/v1/audio/speech",
                    data=json.dumps(payload).encode(),
                    headers={
                        "Content-Type": "application/json",
                        "Authorization": f"Bearer {key}",
                        "User-Agent": config.UA,
                    },
                )

            def _play_req_via_tempfile(req):
                nonlocal last_error
                out = tmpdir / f"dictado-tts-{os.getpid()}-{uuid.uuid4().hex}.wav"
                try:
                    with urllib.request.urlopen(req, timeout=90) as r:
                        data = r.read()
                    if _tts_stop_event.is_set():
                        return False
                    fd = os.open(out, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
                    with os.fdopen(fd, "wb") as f:
                        f.write(data)
                    config.secure_file(out)
                    if _play_file(out, track_tts=True):
                        return True
                    last_error = "no se pudo reproducir el WAV"
                except urllib.error.HTTPError as e:
                    body = e.read().decode(errors="ignore")[:200]
                    last_error = f"HTTP {e.code}: {body}" if body else f"HTTP {e.code}"
                except Exception as e:
                    last_error = str(e)
                finally:
                    out.unlink(missing_ok=True)
                return False

            for idx, fmt in enumerate(formats):
                if _tts_stop_event.is_set():
                    return False
                voice_attempts = [True, False] if (cfg.get("tts_voice_openrouter") or "").strip() else [False]
                format_unsupported = False
                for v_idx, include_voice in enumerate(voice_attempts):
                    if _tts_stop_event.is_set():
                        return False
                    req = _make_req(fmt, include_voice=include_voice)
                    if can_stream:
                        try:
                            with urllib.request.urlopen(req, timeout=90) as r:
                                if _tts_stop_event.is_set():
                                    return False
                                if _stream_audio_stream(r, fmt):
                                    return not _tts_stop_event.is_set()
                                last_error = f"fallo al reproducir stream ({fmt})"
                        except urllib.error.HTTPError as e:
                            body = e.read().decode(errors="ignore")[:200]
                            last_error = f"HTTP {e.code}: {body}" if body else f"HTTP {e.code}"
                            if e.code in (400, 422):
                                low_body = body.lower()
                                if "voice" in low_body and v_idx + 1 < len(voice_attempts):
                                    continue
                                if (("format" in low_body or fmt in low_body)
                                        and idx + 1 < len(formats)):
                                    format_unsupported = True
                                    break
                            _report_error(last_error)
                            return False
                        except Exception as e:
                            last_error = str(e)
                    if fmt == "wav":
                        if _play_req_via_tempfile(req):
                            return not _tts_stop_event.is_set()
                        if ("voice" in last_error.lower() and v_idx + 1 < len(voice_attempts)
                                and ("400" in last_error or "422" in last_error)):
                            continue
                    break
                if format_unsupported:
                    continue
            if last_error:
                _report_error(last_error)
            return False
        return False
    finally:
        if not _nested:
            notify_off = False
            with _tts_lock:
                if _tts_gen == my_gen:
                    _tts_active = False
                    notify_off = True
            if notify_off and on_state is not None:
                try:
                    on_state(False)
                except Exception:
                    pass
