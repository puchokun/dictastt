# DictaSTT

Aplicación de dictado por voz a texto y asistente de escritorio (actualmente en **Linux Mint**, con
arquitectura modular preparada para futuro soporte multiplataforma).

Hablas por el micro, se transcribe **en local** (faster-whisper) o en la nube (**OpenRouter**), y
opcionalmente responde un LLM en streaming en una ventana GTK con contexto conversacional, fecha y
hora local actual, búsqueda web (**OpenRouter** o **SearXNG** local) y lectura en voz alta (**TTS**).

```
Ctrl+Alt+D → graba (micro) → Ctrl+Alt+D → transcribe → texto o respuesta (y en voz si quieres)
```

<p align="center">
  <img src="docs/screenshot-main.png" alt="Ventana principal de DictaSTT en Linux Mint" width="460">
</p>

> **Nota sobre compatibilidad**: el nombre visible de la app es **DictaSTT**, pero de momento se
> mantienen los nombres de archivo/rutas internos (`dictado.py`, `dictado-toggle`, `~/.config/dictado`)
> para no romper instalaciones ni atajos existentes.

## Arquitectura del proyecto

```
dictado.py                  # Punto de entrada CLI y re-exportación compatible
dictado-toggle              # Script lanzador para el atajo global
dictado_app/
  ├── __init__.py           # Versión de la aplicación (0.3.1)
  ├── config.py             # Rutas, permisos 600/700, config.json y keys.env (multiplataforma)
  ├── i18n.py               # Catálogos de idioma en JSON con fallback a 'es' (multiplataforma)
  ├── history.py            # Diccionario de reemplazos e historial JSONL (multiplataforma)
  ├── backends.py           # STT, LLM (OpenRouter + catálogos/voces), búsqueda web, HA y fecha/hora
  ├── audio.py              # Grabación, selector de micro, Silero VAD, tonos y TTS en streaming
  ├── desktop.py            # X11/xdotool, detección de pantalla completa, bloqueo flock, portapapeles, notificaciones, PTT y socket Unix
  ├── hud.py                # Pastilla flotante GTK3 (estado, nivel de voz, 3 modos y menú)
  ├── chat_view.py          # Tarjetas de conversación modernas con streaming y botón Copiar
  ├── settings_dialog.py    # Diálogo de Configuración con barra lateral en 6 secciones (Gtk.StackSidebar)
  └── gui.py                # Ventana principal GTK3 y bandeja (XApp.StatusIcon / AppIndicator3 / StatusIcon)
locales/
  ├── es.json               # Interfaz en español
  └── en.json               # Interfaz en inglés
tests/
  └── test_dictado.py       # Tests unitarios sin micro, red ni claves (72 tests)
```

Para añadir un nuevo idioma a la interfaz, basta con copiar [locales/en.json](locales/en.json) como
`locales/<code>.json`, traducir los valores manteniendo las mismas claves y aparecerá
automáticamente en el selector **Idioma de la interfaz** (no requiere compilación).

## Instalación (en Linux Mint)

### Requisitos y compatibilidad

- **Distribuciones**: Linux Mint, Ubuntu, Debian y derivadas (Python 3.10+, GTK3, PulseAudio o PipeWire). En Fedora o Arch funciona instalando los paquetes equivalentes con `dnf` / `pacman`.
- **Hardware**: cualquier CPU (no requiere GPU). La primera transcripción local descarga el modelo Whisper (~140 MB el `base`, ~460 MB el `small`). Si tienes una GPU NVIDIA, puedes activar CUDA de forma opcional (ver más abajo).
- **X11 vs Wayland**: en **X11** funciona al 100 %. En **Wayland**, grabación, Whisper, LLM, TTS, búsqueda web y portapapeles (`wl-copy`) funcionan bien, pero el auto-pegado (`xdotool`) y Manos libres (`python-xlib`) requieren X11.
- **Otros escritorios**: `instalar-dictado.sh` registra automáticamente los atajos en **Cinnamon**; en GNOME, KDE o XFCE añade manualmente el comando `dictado-toggle` en los ajustes de teclado.

### Pasos

1. Copia esta carpeta a `~/proyectos/dictado-mint` (o donde quieras).
2. Dependencias del sistema (una vez):

```bash
sudo apt install python3-gi python3-gi-cairo gir1.2-gtk-3.0 gir1.2-ayatanaappindicator3-0.1 \
    ffmpeg pulseaudio-utils espeak-ng python3-venv python3-xlib libnotify-bin xdotool
```

3. Instalador. Deja hecho todo: venv con faster-whisper, autoarranque, icono, entrada en el menú de
   aplicaciones y los atajos globales en Cinnamon (con IDs `custom<N>` compatibles):

```bash
cd ~/proyectos/dictado-mint
bash instalar-dictado.sh
```

| Atajo | Acción |
| --- | --- |
| `Ctrl+Alt+D` | Grabar / parar en el modo actual |
| `Ctrl+Alt+S` | Grabar / parar en modo **Solo texto** (`transcribe`) |
| `Ctrl+Alt+A` | Grabar / parar en modo **Responder** (`answer`) |
| `Ctrl+Alt+U` | Deshacer el último texto insertado |
| `Ctrl+Alt+R` | Repetir el último dictado |

4. Pon tus claves: abre DictaSTT y pulsa **⚙ Configuración**, o edítalas a mano en
   `~/.config/dictado/keys.env` (permisos 600; el instalador lo crea):

```
OPENROUTER_API_KEY=...
# HA_TOKEN=...   solo si usas el modo Home Assistant
```

5. Comprueba y abre:

```bash
~/proyectos/dictado-mint/.venv/bin/python ~/proyectos/dictado-mint/dictado.py --selftest
~/proyectos/dictado-mint/.venv/bin/python ~/proyectos/dictado-mint/dictado.py
```

Si Cinnamon no recarga los atajos en caliente: `Alt+F2` → `r` (o cierra y vuelve a abrir Ajustes →
Teclado → Atajos).

### Aceleración por GPU NVIDIA (opcional)

No es necesaria y `requirements.txt` no descarga nada de NVIDIA para quien solo usa CPU. Si tienes
una gráfica NVIDIA y quieres acelerar modelos grandes como `large-v3-turbo`, instala `cuDNN 9`
(y `cuBLAS 12` si no tienes CUDA 12 en el sistema) de forma opcional dentro del entorno virtual:

```bash
# Si tu sistema ya tiene libcublas.so.12 (CUDA 12):
.venv/bin/pip install nvidia-cudnn-cu12

# Si tu sistema no tiene CUDA 12 instalado:
.venv/bin/pip install nvidia-cudnn-cu12 nvidia-cublas-cu12
```

DictaSTT detecta las librerías automáticamente en modo **Automático** (sin configurar
`LD_LIBRARY_PATH`). Desde **⚙ Configuración → Transcripción y voz → Dispositivo Whisper** puedes
forzar **CPU** cuando quieras reservar la VRAM para un LLM local o un juego.

## Uso

- **Ventana principal rediseñada**: cabecera limpia con 4 botones simbólicos agrupados (`Nuevo`, `Copiar`, `Historial`, `Configuración`), subtítulo con el motor STT activo en todo momento (`💻 STT local · small` o `☁️ STT OpenRouter · …`), **tarjetas de conversación modernas** diferenciadas por rol con hora, metadatos y streaming en vivo, selector segmentado de modo, chips rápidos etiquetados (`🔊 Voz`, botón contextual rojo `🔇` solo mientras habla, `🌐 Web`, `📋 Auto-copiar`), botón principal de grabación y barra inferior con indicador de estado y atajo.
- **HUD flotante discreto** (`hud.py`):
  - Pastilla redondeada siempre encima y sin robar foco (`NOTIFICATION`), con tamaño constante en estados activos (`360 × 42 px`) y medidor de nivel de voz en vivo de 5 barras en modo VAD.
  - **3 modos de visibilidad** (`hud_mode`): *Solo al dictar y transcribir* (`active`, por defecto), *Siempre visible* (`always`, pastilla compacta en reposo para dictar con un clic) o *Nunca* (`never`).
  - Ocultación automática en reposo si hay una app o vídeo a pantalla completa en ese monitor (`hud_hide_fullscreen`).
  - Arrastrable con el ratón: guarda su posición y se ancla automáticamente al borde derecho cuando la sueltas en la mitad derecha del monitor para no desplazarse al encoger.
  - Menú contextual con clic derecho (cambio de modo de dictado, abrir ventana principal y modo del HUD) y submenú **HUD flotante** en la bandeja del sistema.
- **Copiar texto desde la pantalla**:
  - Botón **Copiar** con icono en cada tarjeta de transcripción, texto pulido, respuesta de Home Assistant y respuesta del LLM, con confirmación visual (`Copiado`).
  - Botón **`📄 Copiar`** en la cabecera para copiar la selección actual o toda la conversación.
- **Cancelar grabación**: pulsa `Esc` con la ventana enfocada, usa **Cancelar grabación** en el menú
  de la bandeja o ejecuta `dictado.py --cancel`.
- **Lectura en voz alta (TTS) y parada manual**:
  - Botón **`🔊`** activa/desactiva la voz (la primera vez elige `espeak-ng` local o `openrouter`).
  - Con OpenRouter TTS, reproduce **MP3 en streaming** vía `ffplay` o `ffmpeg | paplay` (con
    fallback automático a `wav` si el modelo no soporta `mp3` y selector automático de voces).
  - Para cortar la voz en cualquier momento: botón **`🔇`** en cabecera, `Esc` (sin grabación activa),
    desactivar **`🔊`**, menú de bandeja → **Parar voz**, o `dictado.py --stop-tts`.
- **Búsqueda web (botón `🌐`)**:
  - En modo **Responder**, el botón `🌐` de la cabecera añade resultados web actualizados (junto con
    la fecha, día y hora local actual inyectados automáticamente en cada pregunta de conversación).
  - Dos motores configurables en **⚙ → Modelos y claves → Búsqueda web**:
    - **OpenRouter**: usa el plugin nativo `"plugins": [{"id": "web"}]` sin infraestructura extra.
    - **SearXNG**: consulta tu instancia local con `format=json` (coste 0 €) e incluye botón
      **Probar SearXNG**.
- **Modos de uso** con botones segmentados en la ventana principal (💬 Responder · ✍️ Solo texto · y 🏠 Casa si Home Assistant está habilitado), en el menú de la bandeja/HUD o mediante atajo directo (`Ctrl+Alt+S` / `Ctrl+Alt+A`):
  - `answer` — responde el LLM (OpenRouter) enviando hasta `context_turns` turnos previos (por
    defecto 3; `0` sin memoria; un número alto envía toda la sesión actual).
  - `transcribe` — solo transcribe y copia el texto (no gasta tokens ni necesita clave con STT local).
  - `homeassistant` — manda la frase a **Home Assistant (Assist)** y te enseña su respuesta (opcional;
    desactivado por defecto en instalaciones nuevas y migrado automáticamente si ya tenías `ha_url`).
- **Botón ⚙ Configuración** con **barra lateral en 6 secciones** (`Gtk.StackSidebar` + `Gtk.Stack`, no modal y protegido contra cambios accidentales con la rueda del ratón):
  - **General**: acción al dictar, interruptor para habilitar u ocultar **Home Assistant**, **idioma de la interfaz** (`auto`, `es`, `en`, con cambio en vivo), idioma del dictado (independiente de la UI), pulido de texto, historial local y guardar último audio.
  - **Audio y grabación**: selector de **micrófono** (`pactl`), **duración máxima** (`max_record_seconds`), **Silero VAD** y **Manos libres (PTT)**.
  - **Transcripción y voz**: backend STT, modelo local Whisper, **Dispositivo Whisper** (`Automático` / `CPU` / `GPU CUDA`, con detección de librerías y tooltip informativo), **gestión de RAM/VRAM de Whisper local** (`keep` / `idle` / `unload` y minutos de espera), modelo STT OpenRouter (editable), TTS, modelo TTS OpenRouter (editable) y desplegable dinámico **Voz TTS (OpenRouter)**.
  - **IA y búsqueda**: selector editable del modelo LLM de OpenRouter con botón **Actualizar modelos** (descarga y cachea los catálogos LLM, STT y TTS + voces durante 24 h), **prompt del sistema**, **contexto (turnos anteriores)**, clave de OpenRouter (con botón mostrar/ocultar), prueba de clave y sección **Búsqueda web**.
  - **Escritorio y HUD**: organizado en tres tarjetas — **Indicador flotante (HUD)** (modo de visibilidad en 3 opciones, ocultar en pantalla completa, posición), **Ventana y bandeja** (iniciar minimizada, doble clic en bandeja, acción al cerrar `✕`, minimizar a la bandeja `_`) y **Avisos** (pitidos, notificaciones). Auto-pegado, método de inserción (`clipboard`/`type`) y acceso al **Diccionario…** están en *General*.
  - **Home Assistant** *(solo visible si está habilitado en General)*: URL, token de larga duración, selector de agente, **Buscar agentes** y **Probar frase en HA** (con salida visible en la misma sección).
- **Modo diccionario** (`transcribe`): al parar, el texto queda en el portapapeles. Si tienes
  `xdotool` y activas «Pegar el texto en la ventana activa», además hace `Ctrl+V` (o teclea) donde
  tengas el foco.
- **Diccionario propio** (⚙ → Escritorio → «Diccionario…»): reglas `como se oye = como se escribe`,
  aplicadas sin gastar tokens. Soporta símbolos (`c++`, `.net`) y reemplazos con barras invertidas.
- **Historial** (botón 🕘): últimos dictados con fecha y modo; recorte atómico con permisos 600.
- **Corte automático (Silero VAD)** y **Manos libres (PTT)**: en **⚙ → Voz y micro**.
- **Avisos e icono de bandeja**: pitido breve, notificaciones `--transient` e icono por estado
  (azul reposo · rojo grabando · ámbar transcribiendo · verde listo).
- **Comportamiento de ventana y bandeja**: por defecto, **`✕` oculta la ventana en la bandeja**, **`_` minimiza normal** a la barra de tareas y **`Bandeja → Salir` / `Ctrl+Q`** cierran la app (pidiendo confirmación solo si hay una grabación en curso). El **doble clic izquierdo** (o clic central) en el icono de la bandeja (`XApp.StatusIcon` nativo en Linux Mint) es configurable para restaurar la ventana, empezar/parar grabación, cambiar el modo del HUD o abrir el menú. Instancia única.

## Configuración (`~/.config/dictado/config.json`)

| Clave | Por defecto | Para qué |
| --- | --- | --- |
| `ui_language` | `auto` | Idioma de la interfaz: `auto` (sistema), `es`, `en` (o cualquier JSON en `locales/`) |
| `stt_backend` | `local` | `local` (faster-whisper) o `openrouter` (`/api/v1/audio/transcriptions`) |
| `audio_source` | `""` | Micrófono de `pactl` (vacío = por defecto del sistema) |
| `whisper_model` | `small` | `tiny`/`base`/`small`/`medium`/`large-v3-turbo` (caché en `~/.cache/dictado/models`) |
| `whisper_device` | `auto` | Dispositivo para Whisper local: `auto` (GPU CUDA si está lista), `cpu` (int8, sin VRAM) o `cuda` |
| `whisper_cache_mode` | `keep` | RAM de Whisper local: `keep` (mantener), `idle` (liberar tras espera) o `unload` (liberar tras cada uso) |
| `whisper_idle_minutes` | `5` | Minutos de inactividad antes de liberar Whisper cuando `whisper_cache_mode=idle` |
| `language` | `es` | Idioma del dictado (independiente de `ui_language`) |
| `openrouter_llm_model` | `deepseek/deepseek-v4.1-flash-1214` | Modelo de respuestas y pulido en OpenRouter |
| `context_turns` | `3` | Pares Q&A anteriores enviados al LLM (`0` = sin memoria; número alto = toda la sesión) |
| `openrouter_stt_model` | `openai/whisper-large-v3-turbo` | Modelo STT si `stt_backend=openrouter` |
| `system_prompt` | *(texto ya transcrito)* | Prompt del sistema enviado al modelo en modo respuesta |
| `web_search` | `false` | Estado del botón `🌐` de búsqueda web |
| `web_search_backend` | `openrouter` | `openrouter` (plugin web) o `searxng` (instancia local JSON) |
| `searxng_url` | `""` | URL de SearXNG, p. ej. `http://searxng.local:8080` |
| `web_search_results` | `5` | Máximo de resultados web enviados al modelo |
| `tts_backend` | `off` | `off`/`piper`/`espeak`/`openrouter` |
| `openrouter_tts_model` | `google/gemini-2.5-flash-tts` | Modelo TTS si `tts_backend=openrouter` |
| `tts_voice_openrouter` | `Kore` | Voz TTS de OpenRouter (actualizable desde desplegable según el modelo) |
| `copy_reply` | `true` | Interruptor general de copia automática (botón 📋) |
| `copy_transcript` | `false` | Con `copy_reply: true`, deja el transcrito en el portapapeles en vez de la respuesta |
| `max_record_seconds` | `120` | Corte automático de grabación (mínimo 5 s) |
| `action` | `answer` | Qué hacer al dictar: `answer` · `transcribe` · `homeassistant` |
| `ha_enabled` | `false` | Habilita u oculta el modo `🏠 Casa` y la sección Home Assistant (se migra a `true` si ya tenías `ha_url`) |
| `ha_url` | `""` | Base de tu Home Assistant, p. ej. `http://homeassistant.local:8123` |
| `ha_language` | `es` | Idioma que se le pasa a Assist |
| `ha_agent` | `""` | `agent_id` concreto (vacío = el agente por defecto de HA) |
| `feedback_sound` | `true` | Pitido al empezar y al parar |
| `feedback_notify` | `true` | Notificación de escritorio con el estado y el texto transcrito |
| `feedback_notify_ms` | `1200` | Cuánto dura cada aviso |
| `hud_mode` | `active` | Visibilidad del HUD: `active` (solo al dictar/transcribir), `always` (siempre) o `never` (nunca) |
| `hud_enabled` | `true` | Compatibilidad: sincronizado automáticamente con `hud_mode != "never"` |
| `hud_position` | `bottom-center` | `bottom-center`, `top-center`, `top-right`, `bottom-right` o `custom` (al arrastrar) |
| `hud_always_visible` | `false` | Compatibilidad: sincronizado automáticamente con `hud_mode == "always"` |
| `hud_hide_fullscreen` | `true` | Oculta el HUD en reposo si hay una app o vídeo a pantalla completa en ese monitor |
| `hud_x` / `hud_y` | `null` | Coordenadas personalizadas del HUD tras arrastrarlo |
| `hud_anchor` / `hud_right_x` | `left` / `null` | Anclaje horizontal al borde derecho cuando se suelta el HUD en la mitad derecha |
| `start_minimized` | `false` | Inicia la app oculta en la bandeja del sistema |
| `tray_double_click_action` | `show` | Doble clic en la bandeja: `show`, `toggle`, `cycle_hud` o `none` |
| `close_action` | `tray` | Al pulsar `✕`: `tray` (ocultar en bandeja), `ask` (preguntar) o `quit` (cerrar app) |
| `minimize_to_tray` | `false` | Si es `true`, minimizar (`_`) también oculta la ventana en la bandeja |
| `auto_paste` | `false` | En modo dictado, inserta el texto en la ventana activa (`xdotool`) |
| `insert_method` | `clipboard` | `clipboard` (`Ctrl+V`) o `type` (tecleado) |
| `keep_history` | `true` | Guarda los dictados en `~/.local/share/dictado/historial.jsonl` (600) |
| `history_limit` | `500` | Cuántos dictados se conservan |
| `replacements` | `[]` | Diccionario propio: `[["como se oye", "como se escribe"], …]` |
| `ptt_enabled` | `false` | Manos libres: graba mientras mantienes una tecla |
| `ptt_key` | `Scroll_Lock` | `XF86Calculator`, `Scroll_Lock` o `Control_R` |
| `vad_stop` | `false` | Cortar sola al dejar de hablar (Silero VAD) |
| `vad_threshold` | `0.5` | Probabilidad de voz a partir de la cual se considera que hablas |
| `vad_silence_s` | `1.0` | Segundos de silencio que cierran la grabación |
| `vad_initial_wait_s` | `10.0` | Si no hablas en ese tiempo, se descarta la grabación |
| `polish` | `false` | Pasa la transcripción por el modelo para corregir puntuación, acentos y erratas |
| `keep_recording` | `false` | Guardar el WAV de la última captura válida |

## Notas verificadas

- **Atajos de Cinnamon (`KeybindingTable.py`)**: Cinnamon exige que las entradas en
  `org.cinnamon.desktop.keybindings custom-list` tengan formato `custom<N>` (no nombres arbitrarios
  como `dictado`). `instalar-dictado.sh` migra cualquier entrada antigua `dictado*` y escribe
  comandos escapados como GVariant para no romper el diálogo de configuración de teclado.
- `av>=17` rompe faster-whisper 1.2.1 (`metadata_errors`): están fijados `faster-whisper==1.2.1` y
  `av<17` en `requirements.txt`. `python-xlib` se declara para el modo pulsar-y-mantener.
- `--selftest` comprueba por separado las claves de respuestas, STT, TTS y Home Assistant.
- El STT local es privado (el audio no sale de la máquina). Con `stt_backend: openrouter`, **también
  se envía el audio a OpenRouter**.
- Los directorios de config, estado y caché se fuerzan a `700`, y config, claves, historial, caché de
  modelos, WAV de captura y WAV temporales de TTS a `600`.
- Para evitar pegarse texto a sí misma, la app comprueba el PID de la ventana activa (con fallback al
  título solo si `xdotool` no devuelve PID).
- Si existe `~/.hermes/.env`, se usan como respaldo las claves `OPENROUTER_API_KEY` y `HA_TOKEN` que
  contiene; la app no lee otras variables de ese fichero.
- No abre ningún puerto de red: el atajo usa un socket Unix en `$XDG_RUNTIME_DIR` (permisos 600) con
  recuperación automática si queda huérfano, y la instancia única se garantiza mediante bloqueo de
  archivo a nivel de kernel (`fcntl.flock`).

## Modos de prueba

```bash
PY=~/proyectos/dictado-mint/.venv/bin/python
APP=~/proyectos/dictado-mint/dictado.py
$PY $APP --version                         # muestra la versión (DictaSTT 0.3.1)
$PY $APP --minimized                       # inicia oculta en la bandeja del sistema
$PY $APP --toggle --mode transcribe        # graba/para forzando modo solo texto
$PY $APP --toggle --mode answer            # graba/para forzando modo responder
$PY $APP --cancel                          # cancela una grabación en curso
$PY $APP --stop-tts                        # detiene la lectura en voz alta en curso
$PY $APP --file audio.wav                  # solo transcribir (local)
$PY $APP --file audio.wav --stt openrouter # transcribir con OpenRouter (muestra el coste)
$PY $APP --file audio.wav --respond        # transcribir + pedir respuesta
$PY $APP --file audio.wav --polish         # transcribir + corregir con el modelo
$PY $APP --file audio.wav --mem            # transcribir desde memoria (sin WAV temporal)
$PY $APP --ha "enciende la luz del salon"  # mandar la frase a Home Assistant
$PY $APP --undo                            # deshacer el último texto insertado
$PY $APP --repeat                          # repetir el último dictado
$PY $APP --ask "hola"                      # pregunta de texto
$PY $APP --ptt-test 15                     # probar la tecla de manos libres
$PY $APP --vad-monitor 10                  # calibrar el umbral de Silero VAD con el micro
$PY $APP --selftest
```

## Tests de regresión

No usan micrófono, claves ni red:

```bash
.venv/bin/python -m unittest discover -s tests -v
```

## Licencia

Distribuido bajo licencia **MIT**. Consulta [LICENSE](LICENSE) para más detalles.
