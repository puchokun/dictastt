# Changelog

Todos los cambios notables de **DictaSTT** se documentan en este archivo.
Este proyecto sigue [Semantic Versioning](https://semver.org/).

## [0.3.1] - 2026-12-30

### Añadido
- **Selector opcional de dispositivo Whisper (`whisper_device`: `auto` / `cpu` / `cuda`)** en *Configuración → Transcripción y voz*:
  - Detección automática de GPU NVIDIA + CUDA 12 + cuDNN 9 (`probe_whisper_cuda()`) con precarga transparente de librerías opcionales en `.venv` (sin añadir dependencias GPU a `requirements.txt` ni a `instalar-dictado.sh`).
  - Subtítulo dinámico con el hardware detectado, tooltip explicativo con los requisitos opcionales y liberación inmediata de RAM/VRAM al cambiar de dispositivo.
  - Fallback automático a CPU (`int8`) en modo `auto` si CUDA falla en tiempo de ejecución (por ejemplo, sin VRAM al tener un LLM local cargado).
  - Reporte `Whisper dispositivo` en `--selftest` y guía opcional *Aceleración por GPU NVIDIA (opcional)* en `README.md`.

### Corregido
- **Icono duplicado en el panel de Cinnamon al iniciar sesión**: `should_use_xapp_tray()` mantiene `XApp.StatusIcon` nativo en escritorios XApp (`X-Cinnamon`/`MATE`/`XFCE`) aunque el applet `xapp-status` aún no se haya registrado en D-Bus al arrancar, evitando caer a `AyatanaAppIndicator3` (doble icono en `systray` + `xapp-status`). Añadido `X-GNOME-Autostart-Delay=5` en `instalar-dictado.sh`.
- **Última sílaba/palabra cortada al soltar el botón o PTT**: captura de baja latencia en `parecord` (`--latency-msec=40`) y cola de gracia no bloqueante de `300 ms` (`STOP_TAIL_MS`) antes de detener el grabador y emitir el pitido de parada.
- **«Guardar último audio» en modo Silero VAD**: `preserve_recording()` ahora guarda también el audio en memoria (`numpy`) en `ultima-grabacion.wav` (escritura atómica con permisos `600`) al finalizar una grabación con `RecorderVAD`.

### Tests
- Suite ampliada a **72 tests unitarios** (dispositivo Whisper, fallback CUDA → CPU, detección XApp en arranque, baja latencia `parecord` y guardado de audio VAD).

## [0.3.0] - 2026-12-30

Tercera versión con conversación moderna en tarjetas, HUD de 3 modos con ocultación en pantalla completa, doble clic configurable en la bandeja, comportamiento de cierre/minimizado de app en segundo plano y corrección del bloqueo al restaurar.

### Añadido
- **Vista de conversación moderna con tarjetas** (`dictado_app/chat_view.py`): burbujas diferenciadas por rol (`Tú`, `DictaSTT`, `Pulido`, `Home Assistant`), hora por mensaje, metadatos de respuesta, streaming en vivo, banners discretos (bienvenida, avisos y errores), auto-scroll inteligente y botón **Copiar** con icono y feedback visual (`Copiado`).
- **Visibilidad del HUD en 3 modos (`hud_mode`)**: `active` (*Solo al dictar y transcribir*, por defecto), `always` (*Siempre visible*) o `never` (*Nunca*), con migración automática desde `hud_enabled`/`hud_always_visible`, selector único en Configuración y submenú/menú contextual en bandeja y HUD.
- **Ocultación automática del HUD en pantalla completa**: opción `hud_hide_fullscreen` (activa por defecto en modo `always`) y detector `X11FullscreenDetector` por monitor y escritorio en `dictado_app/desktop.py`.
- **Doble clic configurable en el icono de la bandeja (`tray_double_click_action`)**: soporta `show` (*Mostrar / restaurar ventana*, por defecto), `toggle` (*Escuchar / parar grabación*), `cycle_hud` (*Cambiar modo del HUD*) o `none` (*Abrir menú*). Usa `XApp.StatusIcon` nativo en Cinnamon/MATE/Xfce (`DoubleClickTracker`) con respaldo a `AyatanaAppIndicator3` (clic central) y `Gtk.StatusIcon`.
- **Comportamiento configurable al cerrar y minimizar**: `close_action` (`tray` por defecto, `ask`, `quit`), `minimize_to_tray` (`false` por defecto) y atajo `Ctrl+Q` para salir.

### Cambiado
- **Pestaña *Escritorio y HUD* reorganizada** en tres tarjetas: *Indicador flotante (HUD)*, *Ventana y bandeja* y *Avisos*.
- **Cierre más limpio**: *Bandeja → Salir* y `Ctrl+Q` cierran la app directamente y solo piden confirmación si hay una grabación en curso.
- Traducciones ampliadas con paridad completa en `locales/es.json` y `locales/en.json`, y suite ampliada a 67 tests unitarios.

### Corregido
- **Bloqueo intermitente al minimizar/restaurar la ventana en GTK3/X11/Cinnamon**: filtro estricto por `changed_mask & ICONIFIED` y `WITHDRAWN`, ventana de gracia al restaurar, retorno `False` en `on_window_state`, limpieza de `iconify_initially` al ocultar (`deiconify()` tras `hide()`) y desiconificación/activación fiable en `show()` y `_ensure_foreground()`.

## [0.2.0] - 2026-12-29

Segunda versión con HUD flotante, rediseño de la ventana principal y Configuración, Home Assistant opcional y gestión de RAM de Whisper local.

### Añadido
- **HUD flotante discreto** (`dictado_app/hud.py`): pastilla redondeada siempre visible sin robar foco (`NOTIFICATION`), tamaño constante en estados activos (`360 × 42 px`), medidor de nivel de voz en vivo de 5 barras (VAD), modo compacto en reposo opcional (`hud_always_visible`), arrastre con ratón con persistencia de posición y anclaje automático al borde derecho (`hud_anchor="right"`), menú contextual con botón derecho (cambio de modo, abrir ventana, ocultar HUD) e interruptor en la bandeja del sistema.
- **Inicio minimizado en la bandeja**: opción `start_minimized` en Configuración (*Escritorio y HUD*) y flag CLI `--minimized` (compatible con detección de instancia GUI).
- **Integración opcional de Home Assistant (`ha_enabled`)**: desactivada por defecto para instalaciones limpias, con migración automática a `true` si ya había `ha_url` o `action == "homeassistant"` configurados; oculta dinámicamente la pestaña *Home Assistant*, el botón `🏠 Casa`, el menú de bandeja, el menú del HUD y el selector de acción por defecto.
- **Gestión de RAM del modelo Whisper local**: modos configurables `whisper_cache_mode` (`keep`, `idle`, `unload`) y `whisper_idle_minutes` (por defecto `5`), descarga automática del modelo anterior al cambiar de tamaño o salir de STT local y liberación al cerrar la app.
- **Bloqueo de instancia única a nivel de kernel** (`fcntl.flock` en `LOCK_FILE`, `acquire_instance_lock` / `release_instance_lock` en `desktop.py`) para evitar procesos duplicados y doble icono en la bandeja.

### Cambiado
- **Configuración rediseñada** (`dictado_app/settings_dialog.py`): barra lateral `Gtk.StackSidebar` + `Gtk.Stack` en 6 secciones lógicas (*General*, *Audio y grabación*, *Transcripción y voz*, *IA y búsqueda*, *Escritorio y HUD*, *Home Assistant*), tarjetas adaptativas al tema GTK, `Gtk.Switch` con subtítulos, `Gtk.SpinButton` numéricos, divulgación progresiva y manejo no modal por eventos (sin `dialog.run()`).
- **Ventana principal rediseñada** (`dictado_app/gui.py`): cabecera simplificada con 4 botones simbólicos agrupados (`Nuevo`, `Copiar`, `Historial`, `Configuración`), tarjeta de conversación redondeada, selector segmentado de modo, chips etiquetados (`🔊 Voz`, botón contextual rojo `🔇` solo mientras habla, `🌐 Web`, `📋 Auto-copiar`), botón de grabación con estilos nativos y barra inferior con indicador de estado y atajo.
- Traducciones actualizadas con paridad completa en `locales/es.json` y `locales/en.json`, y suite ampliada a 56 tests unitarios.

### Corregido
- **Restauración al frente desde la bandeja en Cinnamon/X11**: uso de marca temporal real del servidor X11 (`GdkX11.x11_get_server_time`) y fallback `activate_window_xid()` (`xdotool windowactivate`) para evitar que la ventana quede parpadeando en segundo plano (`DEMANDS_ATTENTION`).
- **Identidad de la aplicación en la barra de tareas**: `GLib.set_prgname("DictaSTT")`, `Gdk.set_program_class("DictaSTT")`, icono de ventana desde `dictado.svg` y `StartupWMClass=DictaSTT` en `instalar-dictado.sh` (ya no aparece como `dictado.py`).
- **Protección contra cambios accidentales con la rueda del ratón** en Configuración (`ComboBoxText` y `SpinButton` dejan pasar el desplazamiento al contenedor).
- **Cierre limpio con Configuración abierta y desmontaje seguro de la bandeja**: `quit()` cierra diálogos abiertos, pasa `AppIndicator3` a estado `PASSIVE` antes de salir (y en fallback a `Gtk.StatusIcon`), destruye HUD/ventana y descarga Whisper.
- Botón **Probar clave** en OpenRouter corregido (se elimina rama obsoleta de HA) y etiquetas de estado vacías ocultas hasta mostrar resultado.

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
