# Changelog

Todos los cambios notables de **DictaSTT** se documentan en este archivo.
Este proyecto sigue [Semantic Versioning](https://semver.org/).

## [0.1.0] - 2026-12-29

Primera versión de prueba publicable.

### Añadido
- Arquitectura modular en `dictado_app/` (`config`, `i18n`, `history`, `backends`, `audio`, `desktop`, `settings_dialog`, `gui`), separando módulos multiplataforma de la integración Linux/X11.
- Internacionalización ligera basada en JSON (`locales/es.json`, `locales/en.json`) con selector `ui_language` (`auto`, `es`, `en`) y cambio en vivo en toda la ventana principal, menú de bandeja, Configuración, Historial, Diccionario y confirmación de cierre.
- Ventana de **Configuración** reorganizada en 5 pestañas (`Gtk.Notebook`): *General*, *Voz y micro*, *Modelos y claves*, *Home Assistant* y *Escritorio*.
- Selector dinámico de modelos de **OpenRouter** con caché local de 24 h (`~/.cache/dictado/openrouter-models.json`), botón **Actualizar modelos** y desplegables editables para LLM (`/api/v1/models`), STT (`/api/v1/audio/transcriptions/models`) y TTS (`/api/v1/audio/speech/models`).
- Desplegable dinámico **Voz TTS (OpenRouter)** que extrae las voces válidas desde el catálogo de `/api/v1/audio/speech/models` (con respaldo por proveedor) y se actualiza al cambiar de modelo TTS.
- Streaming de audio **MP3** en OpenRouter TTS vía `ffplay` o tubería `ffmpeg | paplay`, con fallback automático `mp3 → wav` y reporte real de errores en la barra de estado y `stderr`.
- Parada manual de TTS (`🔇` en cabecera, `Esc`, desactivar `🔊`, menú de bandeja, inicio de grabación, cierre de app y flag CLI `--stop-tts`).
- Indicador visible en todo momento del motor STT activo (`💻 STT local` / `☁️ STT OpenRouter`) en el subtítulo de la cabecera y tooltip de bandeja.
- Botón inline `📋` junto a cada transcripción, texto pulido y respuesta (`Gtk.TextChildAnchor`), además de botón **`📄 Copiar`** en cabecera (copia selección o conversación completa).
- Contexto conversacional configurable (`context_turns`, por defecto `3`; `0` sin memoria) e inyección automática de fecha y hora local actual en modo conversación.
- Búsqueda web dual activable con el botón **`🌐`** en cabecera: plugin nativo de **OpenRouter** (`plugins: [web]`) y **SearXNG** local (`format=json`), con botón **Probar SearXNG**.
- Atajos globales independientes por modo (`--toggle --mode transcribe|answer|homeassistant`), registrados como `Ctrl+Alt+S` (solo texto) y `Ctrl+Alt+A` (responder) en `instalar-dictado.sh`.
- Selector de micrófono (`audio_source`) vía `pactl`, con opción por defecto del sistema.
- Campos `system_prompt` y `max_record_seconds` editables desde Configuración.
- Opción **Cancelar grabación** en el menú de bandeja y flag CLI `--cancel`, además de `--version` (`DictaSTT 0.1.0`).
- Licencia MIT (`LICENSE`).

### Cambiado
- Marca visible renombrada a **DictaSTT** (manteniendo temporalmente rutas internas `~/.config/dictado`, `dictado.py` y `dictado-toggle` por compatibilidad).
- OpenRouter pasa a ser el único backend cloud de LLM (se retira la integración con Command Code para simplificar configuración y claves).

### Corregido
- `system_prompt` por defecto aclarando que el modelo recibe texto ya transcrito (no audio), con migración automática desde el prompt anterior sin pisar prompts personalizados.
- Aislamiento de `self.history` para que solo guarde turnos del modo `answer` y retire el turno si la llamada al LLM falla.
- Registro de atajos en `instalar-dictado.sh` usando IDs `custom<N>` y escape GVariant (evita que `KeybindingTable.py` de Cinnamon se trabe al añadir atajos personalizados) y migración de entradas antiguas `dictado*`.
- Sincronización en vivo de modo, indicador STT, idioma de interfaz y Manos libres (PTT) al guardar en Configuración.
- Protección frente a callbacks de `GLib.idle_add` y temporizadores sobre widgets destruidos al cerrar Configuración.
- `_descartar_grabacion()` usa `rec.cancel()` con `RecorderVAD` para no bloquear GTK.
- `_icono_listo_un_momento()` no pisa el icono si empieza una nueva grabación.
- `apply_replacements()` soporta símbolos (`c++`, `.net`) y barras invertidas sin errores de regex.
- Recorte atómico (`0o600`) del historial local.
- Detección de ventana propia por PID (`xdotool getwindowpid`) antes de recurrir al título.
- Limpieza de WAV temporales únicos (`0o600`) generados por TTS (`piper` y `openrouter`).
- Snapshots de `cfg`/`keys` y liberación de `busy` en el hilo GTK en `_process()`.
- Margen de `180 ms` antes de pegar en `repeat_last()`.
- Lectura completa de bloques de 1024 bytes y fallback a `arecord` en `--vad-monitor`.
- Entrecomillado de rutas con espacios y lista completa de dependencias en `instalar-dictado.sh`.
