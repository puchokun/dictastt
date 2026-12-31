"""Interfaz gráfica GTK3 de Dictado."""

import os
import shutil
import socket
import sys
import threading
import time
import uuid
from pathlib import Path

from . import __version__, config, i18n
from .audio import (
    Recorder,
    RecorderVAD,
    cargar_silero,
    cleanup_audio,
    is_speaking,
    play_alert,
    preserve_recording,
    speak,
    stop_speaking,
)
from .backends import ask_llm, ha_say, polish_text, transcribe, unload_whisper_models
from .chat_view import ChatFeed
from .desktop import (
    PTT_KEYS,
    _read_socket_command,
    activate_window_xid,
    borrar_caracteres,
    copy_to_clipboard,
    generar_icono,
    notify,
    paste_clipboard,
    ptt_monitor,
    type_text,
)
from .history import apply_replacements, historial_add, historial_clear, historial_load
from .hud import DictationHUD
from .settings_dialog import open_settings_dialog


_MAIN_CSS = b"""
.dictastt-chat-card {
    background-color: @theme_base_color;
    border: 1px solid alpha(@theme_fg_color, 0.14);
    border-radius: 12px;
}
.dictastt-chip {
    border-radius: 999px;
    padding: 4px 11px;
    font-size: 12px;
}
.dictastt-mic-btn {
    border-radius: 10px;
    font-weight: bold;
}
.dictastt-status-bar {
    padding-top: 6px;
    border-top: 1px solid alpha(@theme_fg_color, 0.10);
}
.dictastt-status-dot {
    font-size: 11px;
    color: #7dd3fc;
}
.dictastt-status-dot-normal { color: #7dd3fc; }
.dictastt-status-dot-grabando { color: #ef4444; }
.dictastt-status-dot-transcribiendo { color: #f59e0b; }
.dictastt-status-dot-listo { color: #22c55e; }
.dictastt-shortcut-pill {
    font-size: 11px;
    color: alpha(@theme_fg_color, 0.60);
    padding: 2px 8px;
    border-radius: 6px;
    background-color: alpha(@theme_fg_color, 0.07);
}
"""

_main_css_screens = set()
STOP_TAIL_MS = 300


def _ensure_main_css(Gtk, widget):
    screen = widget.get_screen()
    if screen is None:
        return
    key = id(screen)
    if key in _main_css_screens:
        return
    try:
        provider = Gtk.CssProvider()
        provider.load_from_data(_MAIN_CSS)
        Gtk.StyleContext.add_provider_for_screen(
            screen, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
        )
        _main_css_screens.add(key)
    except Exception:
        pass


class DoubleClickTracker:
    """Distingue clic simple y doble clic mediante una ventana temporal (segundos)."""

    def __init__(self, threshold_s=0.38):
        self.threshold_s = max(0.15, float(threshold_s))
        self._last_click = None

    def register_click(self, now):
        if self._last_click is not None and (now - self._last_click) <= self.threshold_s:
            self._last_click = None
            return True
        self._last_click = now
        return False

    def clear(self):
        self._last_click = None


def resolve_close_behavior(action, *, has_indicator, is_recording):
    """Resuelve qué hacer al pulsar X: 'hide', 'ask' o 'quit'."""
    if action == "tray" and has_indicator:
        return "hide"
    if action == "quit" and not is_recording:
        return "quit"
    return "ask"


def should_hide_on_window_state(
    changed_mask,
    new_state,
    iconified_flag,
    withdrawn_flag,
    *,
    has_indicator,
    visible,
    quitting,
    now,
    ignore_until,
):
    """True solo al pasar activamente a ICONIFIED (evita re-ocultar al restaurar)."""
    if quitting or not has_indicator or not visible:
        return False
    if now < ignore_until:
        return False
    if new_state & withdrawn_flag:
        return False
    return bool((changed_mask & iconified_flag) and (new_state & iconified_flag))


def should_use_xapp_tray(any_monitors, desktop_env=None):
    """True si conviene usar XApp.StatusIcon (monitor activo o escritorio XApp nativo).

    Al iniciar sesión en Cinnamon/MATE/XFCE, el autostart puede ejecutarse antes
    de que el applet xapp-status registre org.x.StatusIconMonitor en D-Bus.
    Si en ese instante caemos a AyatanaAppIndicator3, este compite con
    xapp-sn-watcher y deja dos iconos (systray + xapp-status). XApp.StatusIcon
    gestiona la transición de arranque limpiamente por sí solo.
    """
    if any_monitors:
        return True
    if desktop_env is None:
        desktop_env = ":".join(
            v for v in (
                os.environ.get("XDG_CURRENT_DESKTOP", ""),
                os.environ.get("DESKTOP_SESSION", ""),
            )
            if v
        )
    tokens = {part.strip().lower() for part in str(desktop_env).split(":") if part.strip()}
    return bool(tokens & {"x-cinnamon", "cinnamon", "cinnamon2d", "mate", "xfce"})


def should_use_vad_for_recording(cfg, *, from_ptt=False):
    """En manos libres (PTT) la parada la manda soltar la tecla, no el silencio de VAD."""
    return bool(cfg.get("vad_stop")) and not from_ptt


def format_stt_indicator(cfg):
    """Texto breve indicando qué motor y modelo se encargan del STT."""
    if cfg.get("stt_backend", "local") == "openrouter":
        model = cfg.get("openrouter_stt_model") or config.DEFAULTS["openrouter_stt_model"]
        return i18n.t("stt.badge.openrouter", model=model)
    model = cfg.get("whisper_model") or config.DEFAULTS["whisper_model"]
    return i18n.t("stt.badge.local", model=model)


def run_gui(cfg, keys):
    try:
        import gi
        gi.require_version("Gtk", "3.0")
        gi.require_version("Gdk", "3.0")
        from gi.repository import Gdk, GLib, Gtk, Pango
    except Exception as e:
        print(f"[dictado] No puedo abrir la interfaz GTK3 ({e}).\n"
              "Instala: sudo apt install python3-gi python3-gi-cairo gir1.2-gtk-3.0", file=sys.stderr)
        return 1

    try:
        GLib.set_prgname("DictaSTT")
        GLib.set_application_name("DictaSTT")
        Gdk.set_program_class("DictaSTT")
    except Exception:
        pass

    class App:
        def __init__(self, cfg, keys):
            self.cfg = cfg
            self.keys = keys
            self.history = []
            self.session_id = str(uuid.uuid4())
            self.rec = None
            self.rec_started = 0.0
            self.rec_timer = 0
            self._stop_tail_timer = 0
            self.busy = False
            self.last_path = None
            self._tray_hint_shown = False
            self._icon_timer = 0
            self._icon_state = "normal"
            self._ptt_stop = None
            self._open_dialogs = []
            self._settings_dialog = None
            self._quitting = False
            self._ignore_iconify_until = 0.0
            self._hide_tray_idle_id = 0
            self._foreground_timer_id = 0
            self._stream_entries = {}
            self._tray_backend = None
            self._tray_menu = None
            self._tray_click_tracker = DoubleClickTracker(0.38)
            self._tray_click_timer = 0
            self._tray_pending_popup = None
            self._last = {"texto": "", "chars": 0}   # último texto insertado, para deshacer/repetir

            self.win = Gtk.Window(title=i18n.t("app.title"))
            self.win.set_default_size(540, 620)
            self.win.set_position(Gtk.WindowPosition.CENTER)
            _ensure_main_css(Gtk, self.win)
            icon_path = config.ROOT_DIR / "dictado.svg"
            try:
                if icon_path.exists():
                    self.win.set_icon_from_file(str(icon_path))
                else:
                    self.win.set_icon_name("audio-input-microphone")
            except Exception:
                pass
            self.win.connect("delete-event", self.on_delete)

            self.header = Gtk.HeaderBar()
            self.header.set_show_close_button(True)
            self.header.set_title(i18n.t("app.title"))
            self.win.set_titlebar(self.header)

            left_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=0)
            left_box.get_style_context().add_class("linked")
            self.btn_new = Gtk.Button.new_from_icon_name("list-add-symbolic", Gtk.IconSize.BUTTON)
            self.btn_new.set_tooltip_text(i18n.t("btn.new_conversation"))
            self.btn_new.connect("clicked", self.on_new)
            left_box.pack_start(self.btn_new, False, False, 0)

            self.btn_copy_all = Gtk.Button.new_from_icon_name("edit-copy-symbolic", Gtk.IconSize.BUTTON)
            self.btn_copy_all.set_tooltip_text(i18n.t("tooltip.copy_conversation"))
            self.btn_copy_all.connect("clicked", self.on_copy_conversation)
            left_box.pack_start(self.btn_copy_all, False, False, 0)
            self.header.pack_start(left_box)

            right_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=0)
            right_box.get_style_context().add_class("linked")
            self.btn_hist = Gtk.Button.new_from_icon_name(
                "document-open-recent-symbolic", Gtk.IconSize.BUTTON
            )
            self.btn_hist.set_tooltip_text(i18n.t("tooltip.history"))
            self.btn_hist.connect("clicked", self.on_history)
            right_box.pack_start(self.btn_hist, False, False, 0)

            self.btn_cfg = Gtk.Button.new_from_icon_name("emblem-system-symbolic", Gtk.IconSize.BUTTON)
            self.btn_cfg.set_tooltip_text(i18n.t("tooltip.settings"))
            self.btn_cfg.connect("clicked", self.on_settings)
            right_box.pack_start(self.btn_cfg, False, False, 0)
            self.header.pack_end(right_box)

            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
            box.set_margin_top(12)
            box.set_margin_bottom(10)
            box.set_margin_start(14)
            box.set_margin_end(14)
            self.win.add(box)

            # ---- tarjeta de conversación
            chat_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
            chat_card.get_style_context().add_class("dictastt-chat-card")
            chat_card.set_vexpand(True)

            self.chat = ChatFeed(Gtk, GLib, Pango, on_copy=self._copy_entry)
            chat_card.pack_start(self.chat.widget, True, True, 0)
            box.pack_start(chat_card, True, True, 0)

            # ---- selector segmentado de modo
            modo_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=0)
            modo_box.set_homogeneous(True)
            modo_box.get_style_context().add_class("linked")
            self.modo_btns = {}
            for clave in ("answer", "transcribe", "homeassistant"):
                b = Gtk.ToggleButton(label=i18n.t(f"mode.{clave}"))
                b.set_tooltip_text(i18n.t(f"mode.{clave}.tip"))
                b.connect("toggled", self.on_modo, clave)
                modo_box.pack_start(b, True, True, 0)
                self.modo_btns[clave] = b
            self.modo_btns["homeassistant"].set_no_show_all(True)
            if not config.ha_enabled(self.cfg) and config.mode(self.cfg) == "homeassistant":
                self.cfg["action"] = "answer"
                self.cfg["answer_replies"] = True
            box.pack_start(modo_box, False, False, 0)
            self._sync_modo()

            # ---- chips rápidos de opciones
            chips_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
            self.btn_tts = Gtk.ToggleButton(label=i18n.t("chip.tts"))
            self.btn_tts.get_style_context().add_class("dictastt-chip")
            self.btn_tts.set_tooltip_text(i18n.t("tooltip.tts"))
            self.btn_tts.set_active(bool(cfg.get("speak_replies")))
            self.btn_tts.connect("toggled", self.on_tts_toggled)
            chips_box.pack_start(self.btn_tts, False, False, 0)

            self.btn_stop_tts = Gtk.Button(label="🔇")
            self.btn_stop_tts.get_style_context().add_class("dictastt-chip")
            self.btn_stop_tts.get_style_context().add_class("destructive-action")
            self.btn_stop_tts.set_tooltip_text(i18n.t("tooltip.stop_tts"))
            self.btn_stop_tts.set_sensitive(False)
            self.btn_stop_tts.set_no_show_all(True)
            self.btn_stop_tts.hide()
            self.btn_stop_tts.connect("clicked", self.stop_tts)
            chips_box.pack_start(self.btn_stop_tts, False, False, 0)

            self.btn_web = Gtk.ToggleButton(label=i18n.t("chip.web"))
            self.btn_web.get_style_context().add_class("dictastt-chip")
            self.btn_web.set_active(bool(cfg.get("web_search", False)))
            self.btn_web.connect("toggled", self.on_web_toggled)
            chips_box.pack_start(self.btn_web, False, False, 0)

            self.btn_copy = Gtk.ToggleButton(label=i18n.t("chip.copy"))
            self.btn_copy.get_style_context().add_class("dictastt-chip")
            self.btn_copy.set_tooltip_text(i18n.t("tooltip.copy"))
            self.btn_copy.set_active(bool(cfg.get("copy_reply", True)))
            self.btn_copy.connect("toggled", self.on_copy_toggled)
            chips_box.pack_start(self.btn_copy, False, False, 0)
            box.pack_start(chips_box, False, False, 0)

            # ---- botón principal de grabación
            self.btn_mic = Gtk.Button(label=i18n.t("btn.speak"))
            self.btn_mic.get_style_context().add_class("dictastt-mic-btn")
            self.btn_mic.set_size_request(-1, 50)
            self._set_mic_button(False)
            self.btn_mic.connect("clicked", lambda *_: self.toggle())
            box.pack_start(self.btn_mic, False, False, 0)

            # ---- barra de estado inferior
            status_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            status_bar.get_style_context().add_class("dictastt-status-bar")
            self.status_dot = Gtk.Label(label="●")
            self.status_dot.get_style_context().add_class("dictastt-status-dot")
            self.status_dot.get_style_context().add_class("dictastt-status-dot-normal")
            status_bar.pack_start(self.status_dot, False, False, 0)

            self.status = Gtk.Label(label=i18n.t("status.ready"), xalign=0)
            self.status.set_ellipsize(Pango.EllipsizeMode.END)
            self.status.set_hexpand(True)
            status_bar.pack_start(self.status, True, True, 0)

            self.hint = Gtk.Label(label=i18n.t("hint.shortcut_short"))
            self.hint.set_tooltip_text(i18n.t("hint.shortcut"))
            self.hint.get_style_context().add_class("dictastt-shortcut-pill")
            status_bar.pack_end(self.hint, False, False, 0)
            box.pack_start(status_bar, False, False, 0)

            self.hud = DictationHUD(
                Gtk, Gdk, GLib, Pango, self.cfg,
                on_start=self.toggle,
                on_stop=self._stop_recording,
                on_cancel=self._cancelar_grabacion,
                on_stop_tts=self.stop_tts,
                on_position_changed=lambda: config.save_config(self.cfg),
                on_context_menu=self._show_hud_menu,
            )

            self._apply_i18n()
            self._setup_tray()
            box.show_all()
            self.header.show_all()
            if self.cfg.get("start_minimized", False):
                if self.indicator is not None:
                    self.status.set_text(i18n.t("status.in_tray"))
                else:
                    self.win.show_all()
                    self.win.iconify()
            else:
                self.win.show_all()
                self.btn_mic.grab_focus()
            self.hud.apply_config(preview=False)
            self.win.connect("window-state-event", self.on_window_state)
            self.win.connect("key-press-event", self.on_key)
            self._start_socket()
            self._start_ptt()
            self._append_welcome()
            if config.missing_secrets(cfg, self.keys):
                self._warn_missing_key()
                GLib.timeout_add(500, self._first_run_prompt)

        def _append_welcome(self):
            modos = {
                "answer": f"responde (OpenRouter · {config.model_for(self.cfg)})",
                "transcribe": "solo transcribe (copia el texto)",
                "homeassistant": f"manda a Home Assistant ({self.cfg.get('ha_url') or 'sin URL'})",
            }
            stt_model = (
                self.cfg["whisper_model"]
                if self.cfg["stt_backend"] == "local"
                else self.cfg["openrouter_stt_model"]
            )
            summary = (
                f"DictaSTT v{__version__} · Modo: {modos.get(config.mode(self.cfg), config.mode(self.cfg))} · "
                f"STT: {self.cfg['stt_backend']} ({stt_model})"
                + (" · pulido activado" if self.cfg.get("polish") else "")
            )
            self.chat.add_welcome(summary, i18n.t("chat.welcome_hint"))

        # ---- primer arranque sin claves
        def _warn_missing_key(self):
            faltan = ", ".join(config.missing_secrets(self.cfg, self.keys))
            self.status.set_text("Falta configuración — ábrela en ⚙ Configuración")
            if self.cfg.get("stt_backend") == "openrouter":
                detalle = "la transcripción configurada usa OpenRouter"
            elif config.mode(self.cfg) == "homeassistant":
                detalle = "el modo Casa necesita la URL y el token de Home Assistant"
            else:
                detalle = "la transcripción local no necesita clave"
            self._append_notice(
                f"⚠ Falta: {faltan}. El modo actual no funcionará completamente hasta "
                f"configurarlo en ⚙ (arriba a la derecha); {detalle}.",
                level="warn",
            )

        def _first_run_prompt(self):
            if config.missing_secrets(self.cfg, self.keys) and self.win.get_visible():
                self.on_settings()
            return False

        # ---- mensajes en pantalla
        def _append_notice(self, text, level="sys"):
            self.chat.add_notice(text, level=level)
            return False

        def _append_notice_idle(self, text, level="sys"):
            GLib.idle_add(self._append_notice, text, level)

        def _append_user_message(self, text):
            self.chat.add_message("user", i18n.t("chat.role.user"), text, copy_text=text)
            return False

        def _append_polished_message(self, text, original=None):
            meta = i18n.t("chat.original_meta", text=original) if original else ""
            self.chat.add_message(
                "polish", i18n.t("chat.role.polish"), text, copy_text=text, meta=meta
            )
            return False

        def _begin_assistant_stream(self, stream_id):
            entry = self.chat.begin_stream(i18n.t("chat.role.assistant"))
            self._stream_entries[stream_id] = entry
            return False

        def _append_assistant_delta(self, stream_id, piece):
            entry = self._stream_entries.get(stream_id)
            if entry is not None:
                self.chat.append_stream_delta(entry, piece)
            return False

        def _finish_assistant_stream(self, stream_id, answer, meta=""):
            entry = self._stream_entries.pop(stream_id, None)
            if entry is not None:
                self.chat.finish_stream(entry, answer, meta=meta)
            else:
                self.chat.add_message(
                    "assistant", i18n.t("chat.role.assistant"), answer,
                    copy_text=answer, meta=meta,
                )
            return False

        def _fail_assistant_stream(self, stream_id):
            entry = self._stream_entries.pop(stream_id, None)
            if entry is not None and not (entry.get("text") or "").strip():
                self.chat.remove_entry(entry)
            return False

        def _copy_entry(self, texto):
            if copy_to_clipboard(texto):
                self.status.set_text(i18n.t("status.entry_copied"))
                return True
            self.status.set_text(i18n.t("status.copy_failed"))
            return False

        def _set_status(self, text):
            GLib.idle_add(self.status.set_text, text)

        # ---- modo de dictado (botones de la ventana y menú de la bandeja)
        def _set_mic_button(self, recording):
            txt = i18n.t("btn.stop" if recording else "btn.speak")
            self.btn_mic.set_label(txt)
            self.btn_mic.get_child().set_markup(f'<span size="large">{GLib.markup_escape_text(txt)}</span>')
            ctx = self.btn_mic.get_style_context()
            if recording:
                ctx.remove_class("suggested-action")
                ctx.add_class("destructive-action")
            else:
                ctx.remove_class("destructive-action")
                ctx.add_class("suggested-action")

        def _update_stt_indicator(self):
            """Actualiza el subtítulo de la cabecera y el tooltip de la bandeja con el STT activo."""
            badge = format_stt_indicator(self.cfg)
            self.header.set_subtitle(badge)
            indicator = getattr(self, "indicator", None)
            if indicator is not None:
                try:
                    estado = getattr(self, "_icon_state", "normal")
                    indicator.set_tooltip_text(f"{i18n.t('app.title')} · {estado} · {badge}")
                except Exception:
                    pass
            return False

        def _mode_badge(self, cfg=None):
            return i18n.t(f"mode.{config.mode(cfg or self.cfg)}")

        def _apply_i18n(self):
            """Aplica el idioma activo a los controles principales de la ventana y la bandeja."""
            self.MODOS = {
                "answer": i18n.t("mode.answer.label"),
                "transcribe": i18n.t("mode.transcribe.label"),
                "homeassistant": i18n.t("mode.homeassistant.label"),
            }
            title = i18n.t("app.title")
            self.win.set_title(title)
            self.header.set_title(title)
            self._update_stt_indicator()
            self.btn_new.set_tooltip_text(i18n.t("btn.new_conversation"))
            self.btn_copy_all.set_tooltip_text(i18n.t("tooltip.copy_conversation"))
            self.btn_tts.set_label(i18n.t("chip.tts"))
            self.btn_tts.set_tooltip_text(i18n.t("tooltip.tts"))
            self.btn_stop_tts.set_tooltip_text(i18n.t("tooltip.stop_tts"))
            web_name = "SearXNG" if self.cfg.get("web_search_backend") == "searxng" else "OpenRouter"
            self.btn_web.set_label(i18n.t("chip.web"))
            self.btn_web.set_tooltip_text(i18n.t("tooltip.web", backend=web_name))
            self.btn_copy.set_label(i18n.t("chip.copy"))
            self.btn_copy.set_tooltip_text(i18n.t("tooltip.copy"))
            self.btn_cfg.set_tooltip_text(i18n.t("tooltip.settings"))
            self.btn_hist.set_tooltip_text(i18n.t("tooltip.history"))
            self.hint.set_text(i18n.t("hint.shortcut_short"))
            self.hint.set_tooltip_text(i18n.t("hint.shortcut"))
            for clave, boton in self.modo_btns.items():
                boton.set_label(i18n.t(f"mode.{clave}"))
                boton.set_tooltip_text(i18n.t(f"mode.{clave}.tip"))
            for clave, item in getattr(self, "_tray_modo_items", {}).items():
                item.set_label(self.MODOS[clave])
            for key, item in getattr(self, "_tray_items", {}).items():
                item.set_label(i18n.t(key))
            for hud_key, item in getattr(self, "_tray_hud_items", {}).items():
                item.set_label(i18n.t(f"hud.mode.{hud_key}"))
            self._set_mic_button(self.rec is not None)
            self.chat.apply_i18n()
            self.hud.apply_i18n()
            return False

        MODOS = {"answer": "Responder (LLM)", "transcribe": "Solo texto",
                 "homeassistant": "Casa (Home Assistant)"}

        def _set_modo(self, clave, avisar=True):
            """Cambia y guarda el modo. No hace nada si ya estaba puesto."""
            if clave not in config.available_modes(self.cfg) or config.mode(self.cfg) == clave:
                return False
            self.cfg["action"] = clave
            self.cfg["answer_replies"] = clave == "answer"   # compatibilidad
            config.save_config(self.cfg)
            self._sync_modo()
            if avisar:
                self.status.set_text(f"Al dictar: {self.MODOS[clave]}")
                if clave == "homeassistant" and config.missing_secrets(self.cfg, self.keys):
                    self._append_notice("⚠ Para el modo Casa falta configurar Home Assistant en ⚙.", level="warn")
            return False

        def _sync_modo(self):
            """Pone los botones y el menú de la bandeja de acuerdo con la config."""
            self._updating_modo = True
            ha_on = config.ha_enabled(self.cfg)
            if not ha_on and config.mode(self.cfg) == "homeassistant":
                self.cfg["action"] = "answer"
                self.cfg["answer_replies"] = True
            actual = config.mode(self.cfg)
            for clave, boton in getattr(self, "modo_btns", {}).items():
                if clave == "homeassistant":
                    boton.set_visible(ha_on)
                boton.set_active(clave == actual)
            for clave, item in getattr(self, "_tray_modo_items", {}).items():
                if clave == "homeassistant":
                    item.set_visible(ha_on)
                item.set_active(clave == actual)
            self._updating_modo = False
            return False

        def on_modo(self, boton, clave):
            if getattr(self, "_updating_modo", False):
                return
            if not boton.get_active():
                boton.set_active(True)      # no dejar el grupo sin ninguna opción
                return
            self._set_modo(clave)

        def _build_modo_menu(self):
            """Submenú de la bandeja con los modos disponibles, en radio."""
            menu = Gtk.Menu()
            self._tray_modo_items = {}
            ha_on = config.ha_enabled(self.cfg)
            grupo = None
            for clave, texto in self.MODOS.items():
                item = Gtk.RadioMenuItem(label=texto)
                if grupo is None:
                    grupo = item
                else:
                    item.join_group(grupo)
                item.set_active(config.mode(self.cfg) == clave)
                item.connect("activate", lambda _i, c=clave: self._set_modo(c))
                if clave == "homeassistant":
                    item.set_no_show_all(True)
                    item.set_visible(ha_on)
                menu.append(item)
                self._tray_modo_items[clave] = item
            menu.show_all()
            return menu

        # ---- seguimiento de diálogos abiertos para cerrar limpio
        def _register_dialog(self, dlg):
            if dlg not in self._open_dialogs:
                self._open_dialogs.append(dlg)

        def _unregister_dialog(self, dlg):
            try:
                self._open_dialogs.remove(dlg)
            except ValueError:
                pass

        def _finish_quit(self):
            if Gtk.main_level() > 0:
                Gtk.main_quit()
            return Gtk.main_level() > 1

        # ---- diccionario propio e historial
        def _edit_replacements(self, etiqueta=None):
            """Editor del diccionario: una regla por línea, «como se oye = como se escribe»."""
            parent = self._settings_dialog or self.win
            dlg = Gtk.Dialog(title=i18n.t("dict.title"), transient_for=parent, modal=True)
            dlg.add_button(i18n.t("settings.cancel"), Gtk.ResponseType.CANCEL)
            dlg.add_button(i18n.t("settings.save"), Gtk.ResponseType.OK)
            dlg.set_default_response(Gtk.ResponseType.OK)
            dlg.set_default_size(480, 400)
            area = dlg.get_content_area()
            for side in ("top", "bottom", "start", "end"):
                getattr(area, f"set_margin_{side}")(12)
            cab = Gtk.Label(label=i18n.t("dict.help"), xalign=0)
            cab.set_line_wrap(True)
            cab.set_opacity(0.75)
            area.pack_start(cab, False, False, 8)
            sw = Gtk.ScrolledWindow()
            sw.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
            sw.set_vexpand(True)
            tv = Gtk.TextView()
            tv.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
            buf = tv.get_buffer()
            buf.set_text("\n".join(f"{a} = {b}" for a, b in (self.cfg.get("replacements") or [])))
            sw.add(tv)
            area.pack_start(sw, True, True, 0)
            dlg.show_all()
            self._register_dialog(dlg)
            try:
                resp = dlg.run()
                texto = buf.get_text(buf.get_start_iter(), buf.get_end_iter(), False)
            finally:
                self._unregister_dialog(dlg)
                dlg.destroy()
            if resp != Gtk.ResponseType.OK or self._quitting:
                return False
            pares = []
            for linea in texto.splitlines():
                linea = linea.strip()
                if not linea or linea.startswith("#"):
                    continue
                for sep in ("→", "->", "="):
                    if sep in linea:
                        oye, escribe = linea.split(sep, 1)
                        if oye.strip():
                            pares.append([oye.strip(), escribe.strip()])
                        break
            self.cfg["replacements"] = pares
            config.save_config(self.cfg)
            if etiqueta is not None:
                etiqueta.set_text(i18n.t("settings.dictionary.count", count=len(pares)))
            self.status.set_text(i18n.t("dict.saved", count=len(pares)))
            return False

        def on_history(self, *_):
            """Ventana con los últimos dictados: buscar, leer y volver a copiar."""
            dlg = Gtk.Dialog(title=i18n.t("history.title"), transient_for=self.win, modal=True)
            dlg.set_default_size(640, 480)
            dlg.add_button(i18n.t("history.close"), Gtk.ResponseType.CLOSE)
            dlg.add_button(i18n.t("history.clear"), Gtk.ResponseType.REJECT)
            dlg.add_button(i18n.t("history.copy"), Gtk.ResponseType.OK)
            area = dlg.get_content_area()
            for side in ("top", "bottom", "start", "end"):
                getattr(area, f"set_margin_{side}")(10)
            store = Gtk.ListStore(str, str, str)
            for e in historial_load(300):
                store.append([e.get("ts", ""), e.get("modo", ""), e.get("texto", "")])
            view = Gtk.TreeView(model=store)
            for i, (titulo, ancho) in enumerate((
                (i18n.t("history.col_date"), 140),
                (i18n.t("history.col_mode"), 100),
                (i18n.t("history.col_text"), 360),
            )):
                render = Gtk.CellRendererText()
                render.set_property("ellipsize", Pango.EllipsizeMode.END)
                col = Gtk.TreeViewColumn(titulo, render, text=i)
                col.set_resizable(True)
                col.set_fixed_width(ancho)
                view.append_column(col)
            sw = Gtk.ScrolledWindow()
            sw.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
            sw.set_vexpand(True)
            sw.add(view)
            area.pack_start(sw, True, True, 0)
            detalle = Gtk.TextView()
            detalle.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
            detalle.set_editable(False)
            sw2 = Gtk.ScrolledWindow()
            sw2.set_size_request(-1, 120)
            sw2.add(detalle)
            area.pack_start(sw2, False, False, 0)

            def al_elegir(sel):
                modelo, it = sel.get_selected()
                if it is not None:
                    detalle.get_buffer().set_text(modelo[it][2])

            view.get_selection().connect("changed", al_elegir)
            view.connect("row-activated", lambda *_: dlg.response(Gtk.ResponseType.OK))
            dlg.show_all()
            if len(store):
                view.get_selection().select_path(Gtk.TreePath.new_first())
            self._register_dialog(dlg)
            resp = Gtk.ResponseType.CLOSE
            try:
                while True:
                    resp = dlg.run()
                    if resp != Gtk.ResponseType.OK:
                        break
                    modelo, it = view.get_selection().get_selected()
                    if it is None:
                        break
                    copy_to_clipboard(modelo[it][2])
                    self.status.set_text(i18n.t("history.copied"))
                    break
                if resp == Gtk.ResponseType.REJECT:
                    historial_clear()
                    store.clear()
                    self.status.set_text(i18n.t("history.cleared"))
            finally:
                self._unregister_dialog(dlg)
                dlg.destroy()
            return False

        # ---- icono de la bandeja según el estado
        def _set_icon(self, estado):
            """Rojo grabando · ámbar transcribiendo · verde un momento al terminar."""
            self._icon_state = estado
            dot = getattr(self, "status_dot", None)
            if dot is not None:
                ctx = dot.get_style_context()
                for st in ("normal", "grabando", "transcribiendo", "listo"):
                    ctx.remove_class(f"dictastt-status-dot-{st}")
                if estado in ("normal", "grabando", "transcribiendo", "listo"):
                    ctx.add_class(f"dictastt-status-dot-{estado}")
            if estado != "listo" and self._icon_timer:
                GLib.source_remove(self._icon_timer)
                self._icon_timer = 0
            if self.indicator is None:
                return False
            ruta = generar_icono(estado)
            try:
                if ruta is not None and hasattr(self.indicator, "set_icon_full"):
                    self.indicator.set_icon_full(str(ruta), f"{i18n.t('app.title')} · {estado}")
                elif ruta is not None and hasattr(self.indicator, "set_icon_name"):
                    self.indicator.set_icon_name(str(ruta))
                elif ruta is not None and hasattr(self.indicator, "set_from_file"):
                    self.indicator.set_from_file(str(ruta))
                self.indicator.set_tooltip_text(
                    f"{i18n.t('app.title')} · {estado} · {format_stt_indicator(self.cfg)}"
                )
            except Exception:
                pass
            return False

        def _icono_listo_un_momento(self):
            """Verde durante un segundo y vuelta al azul (sin pisar una grabación nueva)."""
            if self._icon_timer:
                GLib.source_remove(self._icon_timer)
                self._icon_timer = 0
            self._set_icon("listo")

            def volver():
                self._icon_timer = 0
                if self.rec is None and not self.busy:
                    self._set_icon("normal")
                return False

            self._icon_timer = GLib.timeout_add(1200, volver)
            return False

        # ---- tray
        def _sync_hud_tray(self):
            items = getattr(self, "_tray_hud_items", None)
            if not items:
                return False
            actual = config.hud_mode(self.cfg)
            self._updating_hud_tray = True
            try:
                for clave, item in items.items():
                    item.set_active(clave == actual)
            finally:
                self._updating_hud_tray = False
            return False

        def set_hud_mode(self, mode_value, preview=False):
            m = config.set_hud_mode(self.cfg, mode_value)
            config.save_config(self.cfg)
            self._sync_hud_tray()
            if m == "never":
                self.hud.hide(force=True)
            elif m == "always":
                self.hud.apply_config(preview=False)
            else:
                if self.hud.state == "idle":
                    self.hud.hide(force=True)
                self.hud.apply_config(preview=preview)
            self.status.set_text(
                i18n.t("status.hud_mode_changed", mode=i18n.t(f"hud.mode.{m}"))
            )
            return False

        def set_hud_visible(self, visible):
            return self.set_hud_mode("active" if visible else "never")

        def _build_hud_mode_menu(self):
            menu = Gtk.Menu()
            self._tray_hud_items = {}
            actual = config.hud_mode(self.cfg)
            grupo = None
            for clave in ("active", "always", "never"):
                item = Gtk.RadioMenuItem(label=i18n.t(f"hud.mode.{clave}"))
                if grupo is None:
                    grupo = item
                else:
                    item.join_group(grupo)
                item.set_active(actual == clave)
                item.connect(
                    "toggled",
                    lambda it, c=clave: (
                        self.set_hud_mode(c)
                        if it.get_active() and not getattr(self, "_updating_hud_tray", False)
                        else None
                    ),
                )
                menu.append(item)
                self._tray_hud_items[clave] = item
            menu.show_all()
            return menu

        def _show_hud_menu(self, event):
            menu = Gtk.Menu()
            grupo = None
            actual = config.mode(self.cfg)
            for clave in config.available_modes(self.cfg):
                item = Gtk.RadioMenuItem(label=i18n.t(f"mode.{clave}"))
                if grupo is None:
                    grupo = item
                else:
                    item.join_group(grupo)
                item.set_active(actual == clave)
                item.connect(
                    "toggled",
                    lambda it, c=clave: self._set_modo(c) if it.get_active() else None,
                )
                menu.append(item)
            menu.append(Gtk.SeparatorMenuItem())
            open_item = Gtk.MenuItem(label=i18n.t("hud.menu.open"))
            open_item.connect("activate", lambda *_: self.show())
            menu.append(open_item)
            menu.append(Gtk.SeparatorMenuItem())
            hud_actual = config.hud_mode(self.cfg)
            hud_grupo = None
            for clave in ("always", "active", "never"):
                item = Gtk.RadioMenuItem(label=i18n.t(f"hud.mode.{clave}"))
                if hud_grupo is None:
                    hud_grupo = item
                else:
                    item.join_group(hud_grupo)
                item.set_active(hud_actual == clave)
                item.connect(
                    "toggled",
                    lambda it, c=clave: self.set_hud_mode(c) if it.get_active() else None,
                )
                menu.append(item)
            menu.show_all()
            self._hud_menu = menu
            try:
                menu.popup_at_pointer(event)
            except Exception:
                menu.popup(None, None, None, None, event.button, event.time)

        def _build_tray_menu(self):
            menu = Gtk.Menu()
            self._tray_items = {}
            for key, handler in (
                ("tray.show", lambda *_: self.show()),
                ("tray.toggle", lambda *_: self.toggle()),
                ("tray.cancel", lambda *_: self._cancelar_grabacion()),
                ("tray.stop_tts", lambda *_: self.stop_tts()),
            ):
                item = Gtk.MenuItem(label=i18n.t(key))
                item.connect("activate", handler)
                menu.append(item)
                self._tray_items[key] = item
            hud_sub = Gtk.MenuItem(label=i18n.t("tray.hud"))
            hud_sub.set_submenu(self._build_hud_mode_menu())
            menu.append(hud_sub)
            self._tray_items["tray.hud"] = hud_sub
            sub = Gtk.MenuItem(label=i18n.t("tray.on_dictate"))
            sub.set_submenu(self._build_modo_menu())
            menu.append(sub)
            self._tray_items["tray.on_dictate"] = sub
            menu.append(Gtk.SeparatorMenuItem())
            quit_item = Gtk.MenuItem(label=i18n.t("tray.quit"))
            quit_item.connect("activate", lambda *_: self.confirm_or_quit())
            menu.append(quit_item)
            self._tray_items["tray.quit"] = quit_item
            menu.show_all()
            return menu

        def _cancel_tray_click_timer(self):
            if self._tray_click_timer:
                try:
                    GLib.source_remove(self._tray_click_timer)
                except Exception:
                    pass
                self._tray_click_timer = 0
            self._tray_pending_popup = None
            self._tray_click_tracker.clear()

        def _double_click_ms(self):
            ms = 380
            try:
                settings = Gtk.Settings.get_default()
                if settings is not None:
                    val = int(settings.get_property("gtk-double-click-time") or 380)
                    ms = max(220, min(450, val))
            except Exception:
                ms = 380
            self._tray_click_tracker.threshold_s = ms / 1000.0
            return ms

        def _run_tray_double_click_action(self):
            action = config.tray_double_click_action(self.cfg)
            if action == "show":
                self.show()
            elif action == "toggle":
                self.toggle()
            elif action == "cycle_hud":
                next_mode = config.next_hud_mode(config.hud_mode(self.cfg))
                self.set_hud_mode(next_mode, preview=False)
                if next_mode == "active":
                    self.hud.show_state(
                        "done", i18n.t("tray.hud"), i18n.t("hud.mode.active"), auto_hide_ms=1500
                    )

        def _sync_tray_click_mode(self):
            self._cancel_tray_click_timer()
            if self.indicator is None:
                return False
            action = config.tray_double_click_action(self.cfg)
            if self._tray_backend == "xapp":
                try:
                    if action == "none":
                        self.indicator.set_primary_menu(self._tray_menu)
                    else:
                        self.indicator.set_primary_menu(None)
                except Exception:
                    pass
            elif self._tray_backend == "appindicator" and hasattr(
                self.indicator, "set_secondary_activate_target"
            ):
                try:
                    target = None
                    if action == "show":
                        target = getattr(self, "_tray_items", {}).get("tray.show")
                    elif action == "toggle":
                        target = getattr(self, "_tray_items", {}).get("tray.toggle")
                    self.indicator.set_secondary_activate_target(target)
                except Exception:
                    pass
            return False

        def _on_xapp_single_click_timeout(self):
            self._tray_click_timer = 0
            pending = self._tray_pending_popup
            self._tray_pending_popup = None
            self._tray_click_tracker.clear()
            if (not self._quitting and pending is not None
                    and self.indicator is not None and self._tray_menu is not None):
                x, y, button, panel_position = pending
                try:
                    self.indicator.popup_menu(self._tray_menu, x, y, button, 0, panel_position)
                except Exception:
                    pass
            return False

        def _on_xapp_button_release(self, _icon, x, y, button, _event_time, panel_position):
            if button == 3:
                self._cancel_tray_click_timer()
                return
            if button == 2:
                self._cancel_tray_click_timer()
                if config.tray_double_click_action(self.cfg) != "none":
                    self._run_tray_double_click_action()
                return
            if button != 1:
                return
            if config.tray_double_click_action(self.cfg) == "none":
                return
            if self._tray_menu is not None and self._tray_menu.get_visible():
                try:
                    self._tray_menu.popdown()
                except Exception:
                    pass
                self._cancel_tray_click_timer()
                return
            ms = self._double_click_ms()
            if self._tray_click_tracker.register_click(time.monotonic()):
                if self._tray_click_timer:
                    try:
                        GLib.source_remove(self._tray_click_timer)
                    except Exception:
                        pass
                    self._tray_click_timer = 0
                self._tray_pending_popup = None
                self._run_tray_double_click_action()
            else:
                self._tray_pending_popup = (x, y, button, panel_position)
                if self._tray_click_timer:
                    try:
                        GLib.source_remove(self._tray_click_timer)
                    except Exception:
                        pass
                self._tray_click_timer = GLib.timeout_add(ms, self._on_xapp_single_click_timeout)

        def _on_status_icon_single_click_timeout(self):
            self._tray_click_timer = 0
            self._tray_click_tracker.clear()
            if not self._quitting and self.indicator is not None:
                self._tray_popup(self.indicator, 1, 0)
            return False

        def _on_status_icon_activate(self, _icon):
            if config.tray_double_click_action(self.cfg) == "none":
                self._tray_popup(self.indicator, 1, 0)
                return
            ms = self._double_click_ms()
            if self._tray_click_tracker.register_click(time.monotonic()):
                if self._tray_click_timer:
                    try:
                        GLib.source_remove(self._tray_click_timer)
                    except Exception:
                        pass
                    self._tray_click_timer = 0
                self._run_tray_double_click_action()
            else:
                if self._tray_click_timer:
                    try:
                        GLib.source_remove(self._tray_click_timer)
                    except Exception:
                        pass
                self._tray_click_timer = GLib.timeout_add(
                    ms, self._on_status_icon_single_click_timeout
                )

        def _setup_tray(self):
            self.indicator = None
            self._app_indicator_cls = None
            self._tray_backend = None
            self._tray_menu = None

            # 1. XApp.StatusIcon nativo (Cinnamon/MATE/Xfce): soporta clic simple, doble y central
            try:
                gi.require_version("XApp", "1.0")
                from gi.repository import XApp
                if should_use_xapp_tray(XApp.StatusIcon.any_monitors()):
                    ind = XApp.StatusIcon()
                    ind.set_name("dictado")
                    self._tray_menu = self._build_tray_menu()
                    ind.set_secondary_menu(self._tray_menu)
                    ind.connect("button-release-event", self._on_xapp_button_release)
                    ind.set_visible(True)
                    self.indicator = ind
                    self._tray_backend = "xapp"
                    self._sync_tray_click_mode()
                    self._set_icon("normal")
                    return
            except Exception as e:
                print(f"[dictado] XApp.StatusIcon no disponible ({e}); usando AppIndicator3",
                      file=sys.stderr)

            # 2. AyatanaAppIndicator3 (fallback con menú y clic central)
            ind = None
            AppIndicator3 = None
            try:
                gi.require_version("AyatanaAppIndicator3", "0.1")
                from gi.repository import AyatanaAppIndicator3 as AppIndicator3
                ind = AppIndicator3.Indicator.new(
                    "dictado", "audio-input-microphone",
                    AppIndicator3.IndicatorCategory.APPLICATION_STATUS)
                if hasattr(ind, "set_title"):
                    ind.set_title("DictaSTT")
                self._tray_menu = self._build_tray_menu()
                ind.set_menu(self._tray_menu)
                ind.set_status(AppIndicator3.IndicatorStatus.ACTIVE)
                self.indicator = ind
                self._app_indicator_cls = AppIndicator3
                self._tray_backend = "appindicator"
                self._sync_tray_click_mode()
                self._set_icon("normal")  # también con AppIndicator, no solo StatusIcon
                return
            except Exception as e:
                if ind is not None and AppIndicator3 is not None:
                    try:
                        ind.set_status(AppIndicator3.IndicatorStatus.PASSIVE)
                    except Exception:
                        pass
                print(f"[dictado] AppIndicator3 no disponible ({e}); usando StatusIcon",
                      file=sys.stderr)

            # 3. Gtk.StatusIcon clásico
            try:
                self.indicator = Gtk.StatusIcon.new_from_icon_name("audio-input-microphone")
                self.indicator.set_tooltip_text(i18n.t("app.title"))
                self.indicator.connect("activate", self._on_status_icon_activate)
                self.indicator.connect("popup-menu", self._tray_popup)
                self.indicator.set_visible(True)
                self._tray_backend = "statusicon"
            except Exception:
                self.indicator = None
            self._set_icon("normal")     # arranca en azul y deja el icono en caché

        def _tray_popup(self, icon, button, activate_time):
            """Menú del icono cuando la bandeja usa Gtk.StatusIcon (sin AppIndicator)."""
            menu = self._build_tray_menu()
            menu.popup(None, None, icon.position_menu, icon, button, activate_time)

        def confirm_or_quit(self):
            if self.rec is not None and not self._confirm_quit():
                return
            self.quit()

        def _server_timestamp(self):
            ts = int(Gtk.get_current_event_time() or 0)
            if ts:
                return ts
            gdk_win = self.win.get_window()
            if gdk_win is not None:
                try:
                    gi.require_version("GdkX11", "3.0")
                    from gi.repository import GdkX11
                    return int(GdkX11.x11_get_server_time(gdk_win) or 0)
                except Exception:
                    pass
            return 0

        def _ensure_foreground(self):
            self._foreground_timer_id = 0
            gdk_win = self.win.get_window()
            is_iconified = bool(
                gdk_win is not None and (gdk_win.get_state() & Gdk.WindowState.ICONIFIED)
            )
            if self.win.get_visible() and (is_iconified or not self.win.is_active()):
                if is_iconified:
                    self.win.deiconify()
                ts = self._server_timestamp()
                if ts:
                    self.win.present_with_time(ts)
                else:
                    self.win.present()
                if gdk_win is not None and hasattr(gdk_win, "get_xid"):
                    try:
                        activate_window_xid(gdk_win.get_xid())
                    except Exception:
                        pass
                self.win.set_urgency_hint(False)
            return False

        def show(self):
            if self._hide_tray_idle_id:
                GLib.source_remove(self._hide_tray_idle_id)
                self._hide_tray_idle_id = 0
            if self._foreground_timer_id:
                GLib.source_remove(self._foreground_timer_id)
                self._foreground_timer_id = 0
            self._ignore_iconify_until = time.monotonic() + 0.6
            self.win.deiconify()
            self.win.show()
            self.win.deiconify()
            self.win.set_urgency_hint(False)
            ts = self._server_timestamp()
            gdk_win = self.win.get_window()
            if gdk_win is not None:
                try:
                    gdk_win.deiconify()
                    gdk_win.raise_()
                except Exception:
                    pass
            if ts:
                self.win.present_with_time(ts)
                if gdk_win is not None:
                    try:
                        gdk_win.focus(ts)
                    except Exception:
                        pass
            else:
                self.win.present()
            self._foreground_timer_id = GLib.timeout_add(50, self._ensure_foreground)

        def quit(self):
            if self._quitting:
                return
            self._quitting = True
            if self._hide_tray_idle_id:
                GLib.source_remove(self._hide_tray_idle_id)
                self._hide_tray_idle_id = 0
            if self._foreground_timer_id:
                GLib.source_remove(self._foreground_timer_id)
                self._foreground_timer_id = 0
            for dlg in reversed(list(self._open_dialogs)):
                try:
                    if dlg is self._settings_dialog:
                        dlg.response(Gtk.ResponseType.CANCEL)
                        dlg.destroy()
                    else:
                        dlg.response(Gtk.ResponseType.CANCEL)
                except Exception:
                    pass
            self._stop_timer()
            stop_speaking()
            ptt = getattr(self, "_ptt_stop", None)
            if ptt is not None:
                ptt.set()          # para el vigilante de la tecla
            self._cancel_stop_tail()
            if self.rec:
                rec, self.rec = self.rec, None
                try:
                    capturado = rec.stop()
                    if capturado is not None and not isinstance(rec, RecorderVAD):
                        capturado = preserve_recording(capturado, self.cfg)
                        cleanup_audio(capturado, self.cfg)
                except Exception:
                    cleanup_audio(getattr(rec, "out", None), dict(self.cfg, keep_recording=False))
            try:
                config.SOCK.unlink(missing_ok=True)
            except Exception:
                pass
            self._cancel_tray_click_timer()
            ind = getattr(self, "indicator", None)
            if ind is not None:
                try:
                    ai_cls = getattr(self, "_app_indicator_cls", None)
                    if ai_cls is not None and hasattr(ind, "set_status"):
                        ind.set_status(ai_cls.IndicatorStatus.PASSIVE)
                    elif hasattr(ind, "set_visible"):
                        ind.set_visible(False)
                except Exception:
                    pass
            self.hud.destroy()
            try:
                self.chat.clear()
            except Exception:
                pass
            try:
                self.win.destroy()
            except Exception:
                pass
            unload_whisper_models()
            if Gtk.main_level() > 1:
                GLib.idle_add(self._finish_quit)
            else:
                Gtk.main_quit()

        # ---- cerrar con confirmación y minimizar a la bandeja
        def _confirm_quit(self):
            grabando = self.rec is not None
            parent = self._open_dialogs[-1] if self._open_dialogs else self.win
            dlg = Gtk.MessageDialog(
                transient_for=parent, modal=True,
                message_type=Gtk.MessageType.QUESTION,
                buttons=Gtk.ButtonsType.NONE,
                text=i18n.t("quit.title"),
            )
            dlg.format_secondary_text(
                i18n.t("quit.recording") if grabando else i18n.t("quit.body")
            )
            dlg.add_button(i18n.t("quit.keep_open"), Gtk.ResponseType.CANCEL)
            cerrar = dlg.add_button(i18n.t("quit.close"), Gtk.ResponseType.ACCEPT)
            cerrar.get_style_context().add_class("destructive-action")
            dlg.set_default_response(Gtk.ResponseType.CANCEL)
            resp = dlg.run()
            dlg.destroy()
            return resp == Gtk.ResponseType.ACCEPT

        def on_delete(self, *_):
            """Comportamiento configurable al pulsar la X de la ventana."""
            if self._quitting:
                return False
            behavior = resolve_close_behavior(
                config.close_action(self.cfg),
                has_indicator=self.indicator is not None,
                is_recording=self.rec is not None,
            )
            if behavior == "hide":
                self._send_to_tray()
                return True
            if behavior == "quit":
                self.quit()
                return False
            if not self._confirm_quit():
                return True          # cancela el cierre
            self.quit()
            return False

        def on_key(self, _win, evento):
            """Ctrl+Q cierra la app; Esc cancela grabación o para la voz."""
            if (evento.state & Gdk.ModifierType.CONTROL_MASK) and evento.keyval in (
                Gdk.KEY_q, Gdk.KEY_Q
            ):
                self.confirm_or_quit()
                return True
            if evento.keyval == Gdk.KEY_Escape:
                if self.rec is not None:
                    self._cancelar_grabacion()
                    return True
                if is_speaking():
                    self.stop_tts()
                    return True
            return False

        def _cancelar_grabacion(self):
            if self.rec is None:
                self._cancel_stop_tail()
                return False
            self._cancel_stop_tail()
            rec, self.rec = self.rec, None
            self._stop_timer()
            self._set_mic_button(False)
            try:
                if isinstance(rec, RecorderVAD):
                    rec.cancel()
                else:
                    rec.stop()
                    try:
                        Path(rec.out).unlink(missing_ok=True)
                    except OSError:
                        pass
            except Exception:
                pass
            self._set_icon("normal")
            self.status.set_text(i18n.t("status.cancelled"))
            self.hud.show_state("cancelled", i18n.t("hud.cancelled"), auto_hide_ms=1100)
            return False

        def _send_to_tray(self):
            self.win.hide()
            # Limpia el estado interno iconify_initially de GTK3 mientras la ventana está oculta.
            self.win.deiconify()
            if not self._tray_hint_shown:
                self._tray_hint_shown = True
                self._append_notice(i18n.t("msg.tray_hint"), level="sys")
            self.status.set_text(i18n.t("status.in_tray"))

        def _hide_to_tray(self):
            self._hide_tray_idle_id = 0
            if (self._quitting or self.indicator is None
                    or not config.minimize_to_tray(self.cfg)
                    or not self.win.get_visible()):
                return False
            if time.monotonic() < self._ignore_iconify_until:
                return False
            gdk_win = self.win.get_window()
            if gdk_win is None:
                return False
            state = gdk_win.get_state()
            if not (state & Gdk.WindowState.ICONIFIED) or (state & Gdk.WindowState.WITHDRAWN):
                return False
            self._send_to_tray()
            return False

        def on_window_state(self, _win, event):
            """Oculta a la bandeja al minimizar solo si está activado y hay bandeja."""
            if should_hide_on_window_state(
                event.changed_mask,
                event.new_window_state,
                Gdk.WindowState.ICONIFIED,
                Gdk.WindowState.WITHDRAWN,
                has_indicator=(
                    self.indicator is not None and config.minimize_to_tray(self.cfg)
                ),
                visible=self.win.get_visible(),
                quitting=self._quitting,
                now=time.monotonic(),
                ignore_until=self._ignore_iconify_until,
            ):
                if not self._hide_tray_idle_id:
                    self._hide_tray_idle_id = GLib.idle_add(self._hide_to_tray)
            return False

        # ---- socket para el atajo global
        def _start_socket(self):
            try:
                config.SOCK.unlink(missing_ok=True)
                s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                s.bind(str(config.SOCK))
                os.chmod(config.SOCK, 0o600)
                s.listen(8)
            except Exception as e:
                self._append_notice(f"[aviso] atajo global desactivado: {e}", level="warn")
                return

            def handle(conn):
                # Solo se programa trabajo para GTK; nunca se toca un widget desde aquí.
                data = _read_socket_command(conn)
                try:
                    if data == "toggle":
                        GLib.idle_add(self.toggle)
                    elif data.startswith("toggle:"):
                        GLib.idle_add(self.toggle, data.split(":", 1)[1])
                    elif data == "cancel":
                        GLib.idle_add(self._cancelar_grabacion)
                    elif data == "stop-tts":
                        GLib.idle_add(self.stop_tts)
                    elif data == "show":
                        GLib.idle_add(self.show)
                    elif data == "undo":
                        GLib.idle_add(self.undo_last)
                    elif data == "repeat":
                        GLib.idle_add(self.repeat_last)
                except Exception:
                    pass

            def loop():
                while True:
                    try:
                        conn, _ = s.accept()
                    except Exception:
                        break
                    # Un cliente mudo o roto no bloquea ni termina el listener.
                    threading.Thread(target=handle, args=(conn,), daemon=True).start()
            threading.Thread(target=loop, daemon=True).start()

        # ---- manos libres: mantener una tecla para grabar
        def _start_ptt(self):
            if not self.cfg.get("ptt_enabled"):
                return
            clave = self.cfg.get("ptt_key", "Scroll_Lock")
            codigo = PTT_KEYS.get(clave, 78)
            self._ptt_stop = threading.Event()
            threading.Thread(
                target=ptt_monitor,
                args=(codigo,
                      lambda: GLib.idle_add(self._ptt_press),
                      lambda: GLib.idle_add(self._ptt_release),
                      self._ptt_stop),
                kwargs={"al_estado": lambda t: GLib.idle_add(self._ptt_estado, t, clave)},
                daemon=True,
            ).start()

        def _restart_ptt(self):
            """Detiene el vigilante de manos libres actual y lo relanza si sigue activo."""
            ptt = getattr(self, "_ptt_stop", None)
            if ptt is not None:
                ptt.set()
                self._ptt_stop = None
            if self.cfg.get("ptt_enabled"):
                self._start_ptt()
            else:
                self._append_notice(i18n.t("msg.ptt_disabled").strip(), level="sys")
                self.status.set_text(i18n.t("status.ptt_disabled"))
            return False

        def _ptt_estado(self, texto, clave):
            """Dice en la ventana si el vigilante arrancó o por qué no."""
            if texto == "listo":
                self._append_notice(
                    f"Manos libres activo: mantén {clave} (keycode "
                    f"{PTT_KEYS.get(clave, 78)}) para hablar, suelta para transcribir.",
                    level="sys",
                )
                self.status.set_text(f"Manos libres activo · {clave}")
            else:
                self._append_notice(f"⚠ Manos libres desactivado: {texto}", level="warn")
                self.status.set_text(f"Manos libres: {texto}")
            return False

        def _ptt_press(self):
            if self.rec is None and not self.busy:
                self._start_recording(from_ptt=True)
            return False

        def _ptt_release(self):
            if self.rec is None:
                return False
            if time.time() - self.rec_started < 0.4:
                self._descartar_grabacion()   # roce con la tecla: ni transcribir
            else:
                self._stop_recording()
            return False

        def _descartar_grabacion(self):
            self._stop_timer()
            self._cancel_stop_tail()
            rec, self.rec = self.rec, None
            self._set_mic_button(False)
            try:
                if isinstance(rec, RecorderVAD):
                    rec.cancel()
                else:
                    rec.stop()
                    Path(rec.out).unlink(missing_ok=True)
            except Exception:
                pass
            self.status.set_text(i18n.t("status.discarded"))
            self._set_icon("normal")
            self.hud.show_state("cancelled", i18n.t("hud.discarded"), auto_hide_ms=1100)
            return False

        # ---- grabación
        def _stop_timer(self):
            if self.rec_timer:
                GLib.source_remove(self.rec_timer)
                self.rec_timer = 0

        def _cancel_stop_tail(self):
            if self._stop_tail_timer:
                try:
                    GLib.source_remove(self._stop_tail_timer)
                except Exception:
                    pass
                self._stop_tail_timer = 0

        def toggle(self, forced_mode=None):
            if self.busy:
                return False
            if self.rec is None:
                if forced_mode in config.available_modes(self.cfg):
                    self._set_modo(forced_mode, avisar=False)
                self._start_recording()
            else:
                self._stop_recording()
            return False

        def _start_recording(self, from_ptt=False):
            stop_speaking()
            config.ensure_private_dir(config.STATE_DIR)
            # Cada captura usa un temporal nuevo: un fallo no destruye la grabación anterior.
            path = config.STATE_DIR / f".grabacion-{uuid.uuid4().hex}.wav"
            vad_solicitado = should_use_vad_for_recording(self.cfg, from_ptt=from_ptt)
            vad_activo = vad_solicitado
            modelo_vad = cargar_silero() if vad_activo else None
            if vad_activo and modelo_vad is None:
                vad_activo = False
                self._append_notice("⚠ No puedo cargar Silero VAD; usaré la parada manual en esta grabación.", level="warn")
            if vad_activo:
                # Corta sola al dejar de hablar; el audio se queda en memoria.
                self.rec = RecorderVAD(
                    self.cfg,
                    al_terminar=lambda motivo: GLib.idle_add(self._vad_terminado, motivo),
                    al_hablar=lambda: GLib.idle_add(self._vad_hablando),
                    modelo=modelo_vad,
                    on_level=lambda lvl: GLib.idle_add(self.hud.update_level, lvl),
                )
            else:
                self.rec = Recorder(path, source=self.cfg.get("audio_source", ""))
            try:
                self.rec.start()
            except Exception as e:
                self.rec = None
                cleanup_audio(path, dict(self.cfg, keep_recording=False))
                self.status.set_text(f"Error: {e}")
                self._set_icon("normal")
                self.hud.show_state("error", i18n.t("hud.error"), str(e)[:80], auto_hide_ms=2600)
                return
            self.last_path = None if vad_activo else path
            self.rec_started = time.time()
            self._set_mic_button(True)
            if vad_activo:
                self.status.set_text("Escuchando… habla y para solo al callarte (Esc cancela)")
            elif vad_solicitado:
                self.status.set_text("Grabando… VAD no disponible; pulsa otra vez para terminar")
            elif from_ptt:
                self.status.set_text("Grabando (manos libres)… suelta la tecla para transcribir")
            else:
                self.status.set_text("Grabando… pulsa otra vez para terminar")
            self._set_icon("grabando")
            self.hud.show_state(
                "recording",
                i18n.t("hud.listening" if vad_activo else "hud.recording"),
                self._mode_badge(),
                show_meter=vad_activo,
            )
            self.rec_timer = GLib.timeout_add(200, self._tick)
            self._feedback(
                "start",
                "🎤 Grabando",
                "Habla y para solo al callarte" if vad_activo
                else ("Suelta la tecla para transcribir" if from_ptt
                      else "Pulsa Ctrl+Alt+D otra vez para parar"),
            )

        # ---- Silero VAD: avisos desde el hilo de escucha
        def _vad_hablando(self):
            self.status.set_text("Te escucho… (para sola al callarte)")
            self.hud.show_state(
                "recording",
                i18n.t("hud.recording"),
                i18n.t("hud.vad_speech"),
                show_meter=True,
            )
            return False

        def _vad_terminado(self, motivo):
            """El vigilante decidió cortar: recoge el audio y transcribe."""
            if self.rec is None:
                self._cancel_stop_tail()
                return False                     # ya se paró o se canceló a mano
            self._cancel_stop_tail()
            rec, self.rec = self.rec, None
            self._stop_timer()
            self._set_mic_button(False)
            audio = rec.audio
            if motivo == "cancelado" or audio is None or len(audio) == 0:
                self._set_icon("normal")
                self.status.set_text(f"Sin dictado: {motivo}")
                self.hud.show_state("cancelled", i18n.t("hud.no_speech"), motivo, auto_hide_ms=1500)
                return False
            preserve_recording(audio, self.cfg)
            self._set_icon("transcribiendo")
            self._feedback("stop", "⏹ Grabación terminada", f"{motivo} · transcribiendo…")
            self._process(audio)
            return False

        def _feedback(self, kind, title="", body=""):
            """Avisa de que la pulsación ha entrado: pitido y/o notificación."""
            if self.cfg.get("feedback_sound", True):
                play_alert(kind)
            if title and self.cfg.get("feedback_notify", True):
                notify(title, body, ms=self.cfg.get("feedback_notify_ms", 1200))

        def _tick(self):
            if self.rec is None:
                return False
            elapsed = time.time() - self.rec_started
            self.status.set_text(f"Grabando… {int(elapsed // 60)}:{int(elapsed % 60):02d} · pulsa para terminar (máx {self.cfg['max_record_seconds']} s)")
            self.hud.update_timer(elapsed)
            if elapsed >= float(self.cfg["max_record_seconds"]):
                self._stop_recording(tail_ms=0)
                return False
            return True

        def _stop_recording(self, tail_ms=STOP_TAIL_MS):
            if self.rec is None:
                self._cancel_stop_tail()
                return
            if tail_ms > 0 and not self._quitting:
                if self._stop_tail_timer:
                    return
                self._stop_timer()
                self._set_mic_button(False)
                self._stop_tail_timer = GLib.timeout_add(
                    int(tail_ms), self._finish_stop_recording
                )
                return
            self._cancel_stop_tail()
            self._finish_stop_recording()

        def _finish_stop_recording(self):
            self._stop_tail_timer = 0
            if self.rec is None or self._quitting:
                return False
            self._stop_timer()
            rec, self.rec = self.rec, None
            self._set_mic_button(False)
            try:
                capturado = rec.stop()
            except Exception as e:
                # Solo se elimina el temporal de esta captura, nunca la anterior.
                cleanup_audio(getattr(rec, "out", None), dict(self.cfg, keep_recording=False))
                self.status.set_text(f"Error: {e}")
                self._set_icon("normal")
                self.hud.show_state("error", i18n.t("hud.error"), str(e)[:80], auto_hide_ms=2600)
                return False
            if capturado is not None:
                if not isinstance(rec, RecorderVAD):
                    capturado = preserve_recording(capturado, self.cfg)
                    self.last_path = capturado
                elif len(capturado) > 0:
                    preserve_recording(capturado, self.cfg)
            self._set_icon("transcribiendo")
            self._feedback("stop", "⏹ Grabación terminada", "Transcribiendo…")
            if capturado is None and isinstance(rec, RecorderVAD):
                self.status.set_text("No se captó audio")
                self._set_icon("normal")
                self.hud.show_state("cancelled", i18n.t("hud.no_speech"), auto_hide_ms=1500)
                return False
            self._process(capturado)
            return False

        # ---- procesado
        def _process(self, path):
            cfg = dict(self.cfg)
            keys = dict(self.keys)
            if self.busy:
                # La grabación ya terminó; no dejar su WAV si otra tarea ocupa el worker.
                cleanup_audio(path, cfg)
                return
            self.busy = True
            self.btn_mic.set_sensitive(False)
            self.btn_new.set_sensitive(False)
            speak_flag = bool(cfg.get("speak_replies") or self.btn_tts.get_active())
            self.status.set_text("Transcribiendo…" + (" (la primera vez descarga el modelo)" if cfg["stt_backend"] == "local" else ""))
            self.hud.show_state("transcribing", i18n.t("hud.transcribing"), format_stt_indicator(cfg))

            def worker():
                stream_id = None
                try:
                    text, cost = transcribe(path, cfg, keys)
                    if not text:
                        self._set_status("No se ha entendido nada. Prueba otra vez, más cerca del micro.")
                        GLib.idle_add(self._set_icon, "normal")
                        GLib.idle_add(self.hud.show_state, "cancelled", i18n.t("hud.no_speech"), "", 1600)
                        return
                    text = apply_replacements(text, cfg)   # diccionario propio
                    GLib.idle_add(self._append_user_message, text)
                    if config.mode(cfg) == "homeassistant":
                        # modo domótica: la frase va a Assist y respondemos con lo que diga HA
                        texto = text
                        if cfg.get("polish", False):
                            self._set_status("Puliendo el texto…")
                            GLib.idle_add(
                                self.hud.show_state, "transcribing",
                                i18n.t("hud.polishing"), self._mode_badge(cfg),
                            )
                            texto = apply_replacements(
                                polish_text(text, cfg, keys, self.session_id), cfg)
                            if texto.strip() != text.strip():
                                GLib.idle_add(self._append_polished_message, texto, text)
                        self._set_status("Enviando a Home Assistant…")
                        GLib.idle_add(self.hud.show_state, "thinking", i18n.t("hud.sending_ha"), "")
                        try:
                            dicho, tipo = ha_say(texto, cfg, keys)
                        except Exception as e:
                            self._append_notice_idle(f"Error: {e}", level="error")
                            self._set_status(f"Error: {e}")
                            GLib.idle_add(self._set_icon, "normal")
                            GLib.idle_add(self.hud.show_state, "error", i18n.t("hud.error"), str(e)[:80], 3000)
                            return
                        GLib.idle_add(self._finish_ha, dicho, tipo, texto)
                        return
                    if config.mode(cfg) == "transcribe":
                        # modo dictado: solo transcribir y dejar el texto en el portapapeles
                        final = text
                        if cfg.get("polish", False):
                            self._set_status("Puliendo el texto…")
                            GLib.idle_add(
                                self.hud.show_state, "transcribing",
                                i18n.t("hud.polishing"), self._mode_badge(cfg),
                            )
                            final = apply_replacements(
                                polish_text(text, cfg, keys, self.session_id), cfg)
                        GLib.idle_add(self._finish_transcript, final,
                                      text if final.strip() != text.strip() else None)
                        return
                    user_msg = {"role": "user", "content": text}
                    self.history.append(user_msg)
                    stream_id = uuid.uuid4().hex
                    GLib.idle_add(self._begin_assistant_stream, stream_id)
                    use_web = bool(cfg.get("web_search", False))
                    self._set_status(i18n.t("status.searching_web") if use_web else "Pensando…")
                    GLib.idle_add(
                        self.hud.show_state, "thinking",
                        i18n.t("hud.searching_web" if use_web else "hud.thinking"),
                        config.model_for(cfg),
                    )
                    holder = {"t0": time.time()}

                    def on_delta(piece):
                        GLib.idle_add(self._append_assistant_delta, stream_id, piece)

                    try:
                        answer, usage = ask_llm(
                            self.history, cfg, keys, self.session_id, on_delta=on_delta, use_web=use_web
                        )
                    except Exception:
                        if self.history and self.history[-1] is user_msg:
                            self.history.pop()
                        raise
                    self.history.append({"role": "assistant", "content": answer})
                    dt = time.time() - holder["t0"]
                    meta_bits = [f"{dt:.1f} s"]
                    bits = [f"Listo · {dt:.1f} s"]
                    if cost is not None:
                        stt_bit = f"STT ${cost:.4f}"
                        bits.append(stt_bit)
                        meta_bits.append(stt_bit)
                    if usage.get("total_tokens"):
                        tok_bit = f"{usage.get('total_tokens')} tok"
                        bits.append(tok_bit)
                        meta_bits.append(tok_bit)
                    GLib.idle_add(
                        self._finish_answer, answer, bits, text, speak_flag,
                        stream_id, " · ".join(meta_bits),
                    )
                    if speak_flag:
                        self._speak_async(answer, cfg, keys)
                except Exception as e:
                    if stream_id is not None:
                        GLib.idle_add(self._fail_assistant_stream, stream_id)
                    transcript = locals().get("text")
                    if (transcript and config.mode(cfg) == "answer"
                            and cfg.get("copy_transcript") and cfg.get("copy_reply", True)):
                        # Si el LLM falla, el dictado todavía queda disponible.
                        GLib.idle_add(self._maybe_copy_transcript, transcript)
                    self._append_notice_idle(f"Error: {e}", level="error")
                    self._set_status(f"Error: {e}")
                    GLib.idle_add(self._set_icon, "normal")
                    GLib.idle_add(self.hud.show_state, "error", i18n.t("hud.error"), str(e)[:80], 3000)
                finally:
                    # También se borra si transcribe() lanza una excepción.
                    cleanup_audio(path, cfg)

                    def _release_busy():
                        self.busy = False
                        self.btn_mic.set_sensitive(True)
                        self.btn_new.set_sensitive(True)
                        return False

                    GLib.idle_add(_release_busy)

            threading.Thread(target=worker, daemon=True).start()

        # ---- botones
        def on_new(self, *_):
            if self.busy or self.rec is not None:
                return
            self.history.clear()
            self._stream_entries.clear()
            self.session_id = str(uuid.uuid4())
            self.chat.clear()
            self.chat.add_notice(i18n.t("msg.new_conversation").strip(), level="sys")
            self.status.set_text(i18n.t("status.new_conversation"))

        def on_copy_conversation(self, *_):
            """Copia el texto seleccionado en pantalla o, si no hay selección, toda la conversación."""
            selected = self.chat.get_selected_text()
            has_selection = bool(selected.strip())
            texto = selected if has_selection else self.chat.export_conversation_text()
            if not texto.strip():
                self.status.set_text(i18n.t("status.nothing_to_copy"))
                return False
            if copy_to_clipboard(texto):
                self.status.set_text(
                    i18n.t("status.selection_copied" if has_selection else "status.conversation_copied")
                )
            else:
                self.status.set_text(i18n.t("status.copy_failed"))
            return False

        def on_settings(self, *_):
            return open_settings_dialog(self, Gtk, GLib)

        def _insert_text(self, texto):
            """Inserta el texto en la ventana activa: Ctrl+V o tecleándolo. True si lo hizo."""
            if not self.cfg.get("auto_paste") or not texto:
                return False
            if (self.cfg.get("insert_method") or "clipboard") == "type":
                ok = type_text(texto)
            else:
                ok = paste_clipboard()
            if ok:
                self._last = {"texto": texto, "chars": len(texto)}
            return ok

        def undo_last(self):
            """Borra hacia atrás lo que se insertó la última vez."""
            n = int(self._last.get("chars") or 0)
            if not n:
                self.status.set_text("No hay nada que deshacer")
                return False
            if borrar_caracteres(n):
                self.status.set_text(f"Deshecho · {n} caracteres borrados")
                self._last["chars"] = 0
            else:
                self.status.set_text("No se pudo deshacer (¿xdotool instalado?)")
            return False

        def repeat_last(self):
            """Vuelve a insertar el último texto dictado."""
            texto = self._last.get("texto")
            if not texto:
                self.status.set_text("No hay un dictado anterior que repetir")
                return False
            copy_to_clipboard(texto)
            if self.cfg.get("auto_paste"):
                self.status.set_text("Repitiendo el último dictado…")
                GLib.timeout_add(180, self._do_repeat_insert, texto)
            else:
                self.status.set_text("Repetido el último dictado (copiado)")
            return False

        def _do_repeat_insert(self, texto):
            insertado = self._insert_text(texto)
            self.status.set_text("Repetido el último dictado" + ("" if insertado else " (copiado)"))
            return False

        def _maybe_copy_transcript(self, text):
            if self.cfg.get("copy_reply", True) and self.cfg.get("copy_transcript"):
                copy_to_clipboard(text)
            return False

        def _finish_transcript(self, text, original=None):
            """Modo solo-transcribir: el texto al portapapeles y aviso de que está listo."""
            ok = copy_to_clipboard(text)
            historial_add(self.cfg, text, "transcribe", "pulido" if original else "")
            if original:
                self._append_polished_message(text, original=original)
            insertar = bool(self.cfg.get("auto_paste")) and ok
            if insertar:
                modo = "escribiendo" if (self.cfg.get("insert_method") or "clipboard") == "type" else "pegando"
                self.status.set_text(f"Transcrito · {modo} en la ventana activa…")
                self._pending_text = text
                GLib.timeout_add(180, self._do_insert)   # deja que el portapapeles se asiente
            else:
                self.status.set_text("Transcrito y copiado al portapapeles · pégalo donde quieras"
                                     if ok else "Transcrito (no se pudo copiar al portapapeles)")
            self._icono_listo_un_momento()
            self._feedback("done", "✅ Transcrito", (text[:160] + "…") if len(text) > 160 else text)
            self.hud.show_state("done", i18n.t("hud.done"), text[:48], auto_hide_ms=1500)
            return False

        def _do_insert(self):
            if self._insert_text(getattr(self, "_pending_text", "") or ""):
                modo = "escrito" if (self.cfg.get("insert_method") or "clipboard") == "type" else "pegado"
                self.status.set_text(f"Transcrito y {modo} en la ventana activa")
            else:
                self.status.set_text("Transcrito y copiado (no se pudo insertar: ¿xdotool instalado?)")
            return False

        def _finish_ha(self, dicho, tipo, frase=""):
            """Respuesta de Home Assistant: a pantalla, al portapapeles y en voz si toca."""
            self.chat.add_message(
                "ha", i18n.t("chat.role.ha"), dicho, copy_text=dicho, meta=tipo or ""
            )
            historial_add(self.cfg, frase, "homeassistant", dicho)
            bits = ["Home Assistant" + (f" · {tipo}" if tipo else "")]
            if self.cfg.get("copy_reply", True) and dicho:
                bits.append("copiado al portapapeles" if copy_to_clipboard(dicho) else "no se pudo copiar")
            self.status.set_text(" · ".join(bits))
            self._icono_listo_un_momento()
            self._feedback("done", "🏠 Home Assistant", dicho[:160])
            will_speak = bool(self.cfg.get("speak_replies") or self.btn_tts.get_active())
            if will_speak:
                self._speak_async(dicho, self.cfg, self.keys)
            else:
                self.hud.show_state("done", i18n.t("hud.done"), dicho[:48], auto_hide_ms=1800)
            return False

        def _finish_answer(self, answer, bits, transcript="", will_speak=False,
                           stream_id=None, card_meta=""):
            self._finish_assistant_stream(stream_id, answer, meta=card_meta)
            self._icono_listo_un_momento()
            historial_add(self.cfg, answer, "answer")
            texto = config.answer_clipboard_text(self.cfg, answer, transcript)
            if texto:
                ok = copy_to_clipboard(texto)
                origen = "transcrito" if self.cfg.get("copy_transcript") else "respuesta"
                bits.append(f"{origen} copiado al portapapeles" if ok else "no se pudo copiar")
            self.status.set_text(" · ".join(bits))
            if not will_speak:
                self.hud.show_state("done", i18n.t("hud.done"), answer[:48], auto_hide_ms=1600)
            return False

        def on_copy_toggled(self, btn):
            self.cfg["copy_reply"] = btn.get_active()
            config.save_config(self.cfg)

        def on_web_toggled(self, btn):
            active = btn.get_active()
            if (active and self.cfg.get("web_search_backend", "openrouter") == "searxng"
                    and not (self.cfg.get("searxng_url") or "").strip()):
                btn.set_active(False)
                self.status.set_text(i18n.t("status.web_missing_searxng"))
                return
            self.cfg["web_search"] = active
            config.save_config(self.cfg)

        def _on_tts_state(self, active):
            self.btn_stop_tts.set_sensitive(active)
            self.btn_stop_tts.set_visible(active)
            if active:
                self.hud.show_state("speaking", i18n.t("hud.speaking"), "")
            elif self.hud.state == "speaking" and self.rec is None and not self.busy:
                self.hud.hide()
            return False

        def _on_tts_error(self, msg):
            self.status.set_text(f"⚠ TTS: {msg}")
            self.hud.show_state("error", i18n.t("hud.error"), f"TTS: {msg}"[:80], auto_hide_ms=3000)
            return False

        def _speak_async(self, text, cfg, keys):
            threading.Thread(
                target=speak,
                args=(text, cfg, keys),
                kwargs={
                    "on_error": lambda msg: GLib.idle_add(self._on_tts_error, msg),
                    "on_state": lambda active: GLib.idle_add(self._on_tts_state, active),
                },
                daemon=True,
            ).start()

        def stop_tts(self, *_):
            stopped = stop_speaking()
            self.btn_stop_tts.set_sensitive(False)
            self.btn_stop_tts.set_visible(False)
            if self.hud.state == "speaking":
                self.hud.hide()
            if stopped:
                self.status.set_text(i18n.t("status.tts_stopped"))
            return False

        def on_tts_toggled(self, btn):
            active = btn.get_active()
            if not active:
                stop_speaking()
                self.btn_stop_tts.set_sensitive(False)
                self.btn_stop_tts.set_visible(False)
                if self.hud.state == "speaking":
                    self.hud.hide()
            if (active and self.cfg.get("tts_backend") == "openrouter"
                    and not self.keys.get("OPENROUTER_API_KEY")):
                btn.set_active(False)
                self.status.set_text("Activa la voz con OpenRouter: falta OPENROUTER_API_KEY en ⚙")
                return
            self.cfg["speak_replies"] = active
            if active and self.cfg.get("tts_backend") in ("off", "", None):
                # elige backend disponible la primera vez
                if shutil.which("espeak-ng") or shutil.which("espeak") or shutil.which("spd-say"):
                    self.cfg["tts_backend"] = "espeak"
                elif self.keys.get("OPENROUTER_API_KEY"):
                    self.cfg["tts_backend"] = "openrouter"
                else:
                    btn.set_active(False)
                    self.status.set_text("Sin TTS instalado: sudo apt install espeak-ng")
                    return
            config.save_config(self.cfg)

    app = App(cfg, keys)
    Gtk.main()
    return 0
