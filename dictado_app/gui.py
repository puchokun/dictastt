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
from .backends import ask_llm, ha_say, polish_text, transcribe
from .desktop import (
    PTT_KEYS,
    _read_socket_command,
    borrar_caracteres,
    copy_to_clipboard,
    generar_icono,
    notify,
    paste_clipboard,
    ptt_monitor,
    type_text,
)
from .history import apply_replacements, historial_add, historial_clear, historial_load
from .settings_dialog import open_settings_dialog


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

    class App:
        def __init__(self, cfg, keys):
            self.cfg = cfg
            self.keys = keys
            self.history = []
            self.session_id = str(uuid.uuid4())
            self.rec = None
            self.rec_started = 0.0
            self.rec_timer = 0
            self.busy = False
            self.last_path = None
            self._tray_hint_shown = False
            self._icon_timer = 0
            self._icon_state = "normal"
            self._ptt_stop = None
            self._last = {"texto": "", "chars": 0}   # último texto insertado, para deshacer/repetir

            self.win = Gtk.Window(title=i18n.t("app.title"))
            self.win.set_default_size(560, 640)
            self.win.set_position(Gtk.WindowPosition.CENTER)
            self.win.connect("delete-event", self.on_delete)

            self.header = Gtk.HeaderBar()
            self.header.set_show_close_button(True)
            self.header.set_title(i18n.t("app.title"))
            self.win.set_titlebar(self.header)

            self.btn_new = Gtk.Button(label=i18n.t("btn.new_conversation"))
            self.btn_new.connect("clicked", self.on_new)
            self.header.pack_start(self.btn_new)

            self.btn_copy_all = Gtk.Button(label=i18n.t("btn.copy_conversation"))
            self.btn_copy_all.set_tooltip_text(i18n.t("tooltip.copy_conversation"))
            self.btn_copy_all.connect("clicked", self.on_copy_conversation)
            self.header.pack_start(self.btn_copy_all)

            self.btn_tts = Gtk.ToggleButton(label="🔊")
            self.btn_tts.set_tooltip_text(i18n.t("tooltip.tts"))
            self.btn_tts.set_active(bool(cfg.get("speak_replies")))
            self.btn_tts.connect("toggled", self.on_tts_toggled)
            self.header.pack_end(self.btn_tts)

            self.btn_stop_tts = Gtk.Button(label="🔇")
            self.btn_stop_tts.set_tooltip_text(i18n.t("tooltip.stop_tts"))
            self.btn_stop_tts.set_sensitive(False)
            self.btn_stop_tts.connect("clicked", self.stop_tts)
            self.header.pack_end(self.btn_stop_tts)

            self.btn_web = Gtk.ToggleButton(label="🌐")
            self.btn_web.set_active(bool(cfg.get("web_search", False)))
            self.btn_web.connect("toggled", self.on_web_toggled)
            self.header.pack_end(self.btn_web)

            self.btn_copy = Gtk.ToggleButton(label="📋")
            self.btn_copy.set_tooltip_text(i18n.t("tooltip.copy"))
            self.btn_copy.set_active(bool(cfg.get("copy_reply", True)))
            self.btn_copy.connect("toggled", self.on_copy_toggled)
            self.header.pack_end(self.btn_copy)

            self.btn_cfg = Gtk.Button(label="⚙")
            self.btn_cfg.set_tooltip_text(i18n.t("tooltip.settings"))
            self.btn_cfg.connect("clicked", self.on_settings)
            self.header.pack_end(self.btn_cfg)

            self.btn_hist = Gtk.Button(label="🕘")
            self.btn_hist.set_tooltip_text(i18n.t("tooltip.history"))
            self.btn_hist.connect("clicked", self.on_history)
            self.header.pack_end(self.btn_hist)

            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
            for side in ("top", "bottom", "start", "end"):
                getattr(box, f"set_margin_{side}")(12)
            self.win.add(box)

            self.status = Gtk.Label(label=i18n.t("status.ready"), xalign=0)
            self.status.set_ellipsize(Pango.EllipsizeMode.END)
            box.pack_start(self.status, False, False, 0)

            sw = Gtk.ScrolledWindow()
            sw.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
            sw.set_vexpand(True)
            self.view = Gtk.TextView()
            self.view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
            self.view.set_editable(False)
            self.view.set_cursor_visible(False)
            self.view.set_left_margin(6)
            self.view.set_right_margin(6)
            self.view.set_pixels_below_lines(2)
            self.buf = self.view.get_buffer()
            self.buf.create_tag("you", weight=Pango.Weight.BOLD)
            self.buf.create_tag("bot")
            self.buf.create_tag("sys", style=Pango.Style.ITALIC, foreground="#888")
            sw.add(self.view)
            box.pack_start(sw, True, True, 0)

            # ---- qué hacer al dictar, a la vista porque se cambia a menudo
            modo_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
            self.lbl_modo = Gtk.Label(label=i18n.t("label.on_dictate"), xalign=0)
            self.lbl_modo.set_opacity(0.7)
            modo_box.pack_start(self.lbl_modo, False, False, 0)
            self.modo_btns = {}
            for clave in ("answer", "transcribe", "homeassistant"):
                b = Gtk.ToggleButton(label=i18n.t(f"mode.{clave}"))
                b.set_tooltip_text(i18n.t(f"mode.{clave}.tip"))
                b.connect("toggled", self.on_modo, clave)
                modo_box.pack_start(b, True, True, 0)
                self.modo_btns[clave] = b
            box.pack_start(modo_box, False, False, 0)
            self._sync_modo()

            self.btn_mic = Gtk.Button(label=i18n.t("btn.speak"))
            self.btn_mic.set_size_request(-1, 56)
            self._set_mic_button(False)
            self.btn_mic.connect("clicked", lambda *_: self.toggle())
            box.pack_start(self.btn_mic, False, False, 0)

            self.hint = Gtk.Label(label=i18n.t("hint.shortcut"), xalign=0)
            self.hint.set_line_wrap(True)
            self.hint.set_opacity(0.6)
            box.pack_start(self.hint, False, False, 0)

            self._apply_i18n()
            self.win.show_all()
            self._setup_tray()
            self.win.connect("window-state-event", self.on_window_state)
            self.win.connect("key-press-event", self.on_key)
            self._start_socket()
            self._start_ptt()
            modos = {
                "answer": f"responde (OpenRouter · {config.model_for(cfg)})",
                "transcribe": "solo transcribe (copia el texto)",
                "homeassistant": f"manda a Home Assistant ({cfg.get('ha_url') or 'sin URL'})",
            }
            self._append(f"DictaSTT v{__version__} · Modo: {modos.get(config.mode(cfg), config.mode(cfg))} · STT: {cfg['stt_backend']} "
                         f"({cfg['whisper_model'] if cfg['stt_backend']=='local' else cfg['openrouter_stt_model']})"
                         + (" · pulido activado" if cfg.get("polish") else "") + "\n", "sys")
            self._append("Pulsa Hablar o el atajo. La primera vez el modelo local puede tardar en descargarse.\n\n", "sys")
            if config.missing_secrets(cfg, self.keys):
                self._warn_missing_key()
                GLib.timeout_add(500, self._first_run_prompt)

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
            self._append(f"⚠ Falta: {faltan}.\n"
                         f"   El modo actual no funcionará completamente hasta configurarlo en ⚙ "
                         f"(arriba a la derecha); {detalle}.\n\n", "sys")

        def _first_run_prompt(self):
            if config.missing_secrets(self.cfg, self.keys) and self.win.get_visible():
                self.on_settings()
            return False

        # ---- texto en pantalla
        def _append(self, text, tag=None):
            end = self.buf.get_end_iter()
            if tag:
                self.buf.insert_with_tags_by_name(end, text, tag)
            else:
                self.buf.insert(end, text)
            self.view.scroll_mark_onscreen(self.buf.get_insert())

        def _append_idle(self, text, tag=None):
            GLib.idle_add(self._append, text, tag)

        def _copy_entry(self, texto):
            if copy_to_clipboard(texto):
                self.status.set_text(i18n.t("status.entry_copied"))
            else:
                self.status.set_text(i18n.t("status.copy_failed"))
            return False

        def _append_copy_button(self, copy_text):
            if not (copy_text or "").strip():
                return False
            self.buf.insert(self.buf.get_end_iter(), " ")
            anchor = self.buf.create_child_anchor(self.buf.get_end_iter())
            btn = Gtk.Button(label="📋")
            btn.set_relief(Gtk.ReliefStyle.NONE)
            btn.set_can_focus(False)
            btn.set_tooltip_text(i18n.t("tooltip.copy_entry"))
            btn.connect("clicked", lambda _b, t=copy_text: self._copy_entry(t))
            btn.show()
            self.view.add_child_at_anchor(btn, anchor)
            return False

        def _append_copyable(self, display_text, copy_text, tag=None, trailing="\n"):
            self._append(display_text, tag)
            self._append_copy_button(copy_text)
            if trailing:
                self._append(trailing)
            return False

        def _set_status(self, text):
            GLib.idle_add(self.status.set_text, text)

        # ---- modo de dictado (botones de la ventana y menú de la bandeja)
        def _set_mic_button(self, recording):
            txt = i18n.t("btn.stop" if recording else "btn.speak")
            self.btn_mic.set_label(txt)
            self.btn_mic.get_child().set_markup(f'<span size="large">{GLib.markup_escape_text(txt)}</span>')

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
            self.btn_new.set_label(i18n.t("btn.new_conversation"))
            self.btn_copy_all.set_label(i18n.t("btn.copy_conversation"))
            self.btn_copy_all.set_tooltip_text(i18n.t("tooltip.copy_conversation"))
            self.btn_tts.set_tooltip_text(i18n.t("tooltip.tts"))
            self.btn_stop_tts.set_tooltip_text(i18n.t("tooltip.stop_tts"))
            web_name = "SearXNG" if self.cfg.get("web_search_backend") == "searxng" else "OpenRouter"
            self.btn_web.set_tooltip_text(i18n.t("tooltip.web", backend=web_name))
            self.btn_copy.set_tooltip_text(i18n.t("tooltip.copy"))
            self.btn_cfg.set_tooltip_text(i18n.t("tooltip.settings"))
            self.btn_hist.set_tooltip_text(i18n.t("tooltip.history"))
            self.lbl_modo.set_text(i18n.t("label.on_dictate"))
            self.hint.set_text(i18n.t("hint.shortcut"))
            for clave, boton in self.modo_btns.items():
                boton.set_label(i18n.t(f"mode.{clave}"))
                boton.set_tooltip_text(i18n.t(f"mode.{clave}.tip"))
            for clave, item in getattr(self, "_tray_modo_items", {}).items():
                item.set_label(self.MODOS[clave])
            for key, item in getattr(self, "_tray_items", {}).items():
                item.set_label(i18n.t(key))
            self._set_mic_button(self.rec is not None)
            return False

        MODOS = {"answer": "Responder (LLM)", "transcribe": "Solo texto",
                 "homeassistant": "Casa (Home Assistant)"}

        def _set_modo(self, clave, avisar=True):
            """Cambia y guarda el modo. No hace nada si ya estaba puesto."""
            if clave not in self.MODOS or config.mode(self.cfg) == clave:
                return False
            self.cfg["action"] = clave
            self.cfg["answer_replies"] = clave == "answer"   # compatibilidad
            config.save_config(self.cfg)
            self._sync_modo()
            if avisar:
                self.status.set_text(f"Al dictar: {self.MODOS[clave]}")
                if clave == "homeassistant" and config.missing_secrets(self.cfg, self.keys):
                    self._append("⚠ Para el modo Casa falta configurar Home Assistant en ⚙.\n", "sys")
            return False

        def _sync_modo(self):
            """Pone los botones y el menú de la bandeja de acuerdo con la config."""
            self._updating_modo = True
            actual = config.mode(self.cfg)
            for clave, boton in getattr(self, "modo_btns", {}).items():
                boton.set_active(clave == actual)
            for clave, item in getattr(self, "_tray_modo_items", {}).items():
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
            """Submenú de la bandeja con los tres modos, en radio."""
            menu = Gtk.Menu()
            self._tray_modo_items = {}
            grupo = None
            for clave, texto in self.MODOS.items():
                item = Gtk.RadioMenuItem(label=texto)
                if grupo is None:
                    grupo = item
                else:
                    item.join_group(grupo)
                item.set_active(config.mode(self.cfg) == clave)
                item.connect("activate", lambda _i, c=clave: self._set_modo(c))
                menu.append(item)
                self._tray_modo_items[clave] = item
            menu.show_all()
            return menu

        # ---- diccionario propio e historial
        def _edit_replacements(self, etiqueta=None):
            """Editor del diccionario: una regla por línea, «como se oye = como se escribe»."""
            dlg = Gtk.Dialog(title=i18n.t("dict.title"), transient_for=self.win, modal=True)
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
            resp = dlg.run()
            texto = buf.get_text(buf.get_start_iter(), buf.get_end_iter(), False)
            dlg.destroy()
            if resp != Gtk.ResponseType.OK:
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
            dlg.destroy()
            return False

        # ---- icono de la bandeja según el estado
        def _set_icon(self, estado):
            """Rojo grabando · ámbar transcribiendo · verde un momento al terminar."""
            self._icon_state = estado
            if estado != "listo" and self._icon_timer:
                GLib.source_remove(self._icon_timer)
                self._icon_timer = 0
            if self.indicator is None:
                return False
            ruta = generar_icono(estado)
            try:
                if ruta is not None and hasattr(self.indicator, "set_icon_full"):
                    self.indicator.set_icon_full(str(ruta), f"{i18n.t('app.title')} · {estado}")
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

        def _setup_tray(self):
            self.indicator = None
            try:
                gi.require_version("AyatanaAppIndicator3", "0.1")
                from gi.repository import AyatanaAppIndicator3 as AppIndicator3
                self.indicator = AppIndicator3.Indicator.new(
                    "dictado", "audio-input-microphone",
                    AppIndicator3.IndicatorCategory.APPLICATION_STATUS)
                self.indicator.set_status(AppIndicator3.IndicatorStatus.ACTIVE)
                self.indicator.set_menu(self._build_tray_menu())
                self._set_icon("normal")  # también con AppIndicator, no solo StatusIcon
                return
            except Exception:
                pass
            try:
                self.indicator = Gtk.StatusIcon.new_from_icon_name("audio-input-microphone")
                self.indicator.set_tooltip_text(i18n.t("app.title"))
                self.indicator.connect("activate", lambda *_: self.toggle())
                self.indicator.connect("popup-menu", self._tray_popup)
                self.indicator.set_visible(True)
            except Exception:
                self.indicator = None
            self._set_icon("normal")     # arranca en azul y deja el icono en caché

        def _tray_popup(self, icon, button, activate_time):
            """Menú del icono cuando la bandeja usa Gtk.StatusIcon (sin AppIndicator)."""
            menu = self._build_tray_menu()
            menu.popup(None, None, icon.position_menu, icon, button, activate_time)

        def confirm_or_quit(self):
            if self._confirm_quit():
                self.quit()

        def show(self):
            self.win.deiconify()   # vuelve desde la bandeja o desde minimizada
            self.win.present()

        def quit(self):
            self._stop_timer()
            stop_speaking()
            ptt = getattr(self, "_ptt_stop", None)
            if ptt is not None:
                ptt.set()          # para el vigilante de la tecla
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
            Gtk.main_quit()

        # ---- cerrar con confirmación y minimizar a la bandeja
        def _confirm_quit(self):
            grabando = self.rec is not None
            dlg = Gtk.MessageDialog(
                transient_for=self.win, modal=True,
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
            """La X de la ventana pide confirmación en vez de cerrar a la primera."""
            if not self._confirm_quit():
                return True          # cancela el cierre
            self.quit()
            return False

        def on_key(self, _win, evento):
            """Esc mientras grabas o suena TTS: cancela la grabación o para la voz."""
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
                return False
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
            return False

        def on_window_state(self, _win, event):
            """Minimizar = a la bandeja (solo si hay icono donde volver)."""
            if not (event.new_window_state & Gdk.WindowState.ICONIFIED):
                return False
            if self.indicator is None:
                return False         # sin bandeja: minimizar normal, para no perder la ventana
            self.win.hide()
            if not self._tray_hint_shown:
                self._tray_hint_shown = True
                self._append("Sigue en la bandeja (icono 🎤). Pulsa ahí para volver, "
                             "o usa Ctrl+Alt+D para dictar sin abrir la ventana.\n\n", "sys")
            self.status.set_text("En la bandeja · Ctrl+Alt+D para dictar")
            return True              # no llegues a minimizar de verdad

        # ---- socket para el atajo global
        def _start_socket(self):
            try:
                config.SOCK.unlink(missing_ok=True)
                s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                s.bind(str(config.SOCK))
                os.chmod(config.SOCK, 0o600)
                s.listen(8)
            except Exception as e:
                self._append(f"[aviso] atajo global desactivado: {e}\n", "sys")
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
                self._append(i18n.t("msg.ptt_disabled"), "sys")
                self.status.set_text(i18n.t("status.ptt_disabled"))
            return False

        def _ptt_estado(self, texto, clave):
            """Dice en la ventana si el vigilante arrancó o por qué no."""
            if texto == "listo":
                self._append(f"Manos libres activo: mantén {clave} (keycode "
                             f"{PTT_KEYS.get(clave, 78)}) para hablar, suelta para transcribir.\n", "sys")
                self.status.set_text(f"Manos libres activo · {clave}")
            else:
                self._append(f"⚠ Manos libres desactivado: {texto}\n", "sys")
                self.status.set_text(f"Manos libres: {texto}")
            return False

        def _ptt_press(self):
            if self.rec is None and not self.busy:
                self._start_recording()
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
            return False

        # ---- grabación
        def _stop_timer(self):
            if self.rec_timer:
                GLib.source_remove(self.rec_timer)
                self.rec_timer = 0

        def toggle(self, forced_mode=None):
            if self.busy:
                return False
            if self.rec is None:
                if forced_mode in self.MODOS:
                    self._set_modo(forced_mode, avisar=False)
                self._start_recording()
            else:
                self._stop_recording()
            return False

        def _start_recording(self):
            stop_speaking()
            config.ensure_private_dir(config.STATE_DIR)
            # Cada captura usa un temporal nuevo: un fallo no destruye la grabación anterior.
            path = config.STATE_DIR / f".grabacion-{uuid.uuid4().hex}.wav"
            vad_activo = bool(self.cfg.get("vad_stop"))
            modelo_vad = cargar_silero() if vad_activo else None
            if vad_activo and modelo_vad is None:
                vad_activo = False
                self._append("⚠ No puedo cargar Silero VAD; usaré la parada manual en esta grabación.\n", "sys")
            if vad_activo:
                # Corta sola al dejar de hablar; el audio se queda en memoria.
                self.rec = RecorderVAD(
                    self.cfg,
                    al_terminar=lambda motivo: GLib.idle_add(self._vad_terminado, motivo),
                    al_hablar=lambda: GLib.idle_add(self._vad_hablando),
                    modelo=modelo_vad,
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
                return
            self.last_path = None if vad_activo else path
            self.rec_started = time.time()
            self._set_mic_button(True)
            if vad_activo:
                self.status.set_text("Escuchando… habla y para solo al callarte (Esc cancela)")
            elif self.cfg.get("vad_stop"):
                self.status.set_text("Grabando… VAD no disponible; pulsa otra vez para terminar")
            else:
                self.status.set_text("Grabando… pulsa otra vez para terminar")
            self._set_icon("grabando")
            self.rec_timer = GLib.timeout_add(200, self._tick)
            self._feedback("start", "🎤 Grabando",
                           "Habla y para solo al callarte" if vad_activo
                           else "Pulsa Ctrl+Alt+D otra vez para parar")

        # ---- Silero VAD: avisos desde el hilo de escucha
        def _vad_hablando(self):
            self.status.set_text("Te escucho… (para sola al callarte)")
            return False

        def _vad_terminado(self, motivo):
            """El vigilante decidió cortar: recoge el audio y transcribe."""
            if self.rec is None:
                return False                     # ya se paró o se canceló a mano
            rec, self.rec = self.rec, None
            self._stop_timer()
            self._set_mic_button(False)
            audio = rec.audio
            if motivo == "cancelado" or audio is None or len(audio) == 0:
                self._set_icon("normal")
                self.status.set_text(f"Sin dictado: {motivo}")
                return False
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
            if elapsed >= float(self.cfg["max_record_seconds"]):
                self._stop_recording()
                return False
            return True

        def _stop_recording(self):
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
                return
            if capturado is not None and not isinstance(rec, RecorderVAD):
                capturado = preserve_recording(capturado, self.cfg)
                self.last_path = capturado
            self._set_icon("transcribiendo")
            self._feedback("stop", "⏹ Grabación terminada", "Transcribiendo…")
            if capturado is None and isinstance(rec, RecorderVAD):
                self.status.set_text("No se captó audio")
                self._set_icon("normal")
                return
            self._process(capturado)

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

            def worker():
                try:
                    text, cost = transcribe(path, cfg, keys)
                    if not text:
                        self._set_status("No se ha entendido nada. Prueba otra vez, más cerca del micro.")
                        GLib.idle_add(self._set_icon, "normal")
                        return
                    text = apply_replacements(text, cfg)   # diccionario propio
                    GLib.idle_add(self._append_copyable, f"Tú: {text}", text, "you")
                    if config.mode(cfg) == "homeassistant":
                        # modo domótica: la frase va a Assist y respondemos con lo que diga HA
                        texto = text
                        if cfg.get("polish", False):
                            self._set_status("Puliendo el texto…")
                            texto = apply_replacements(
                                polish_text(text, cfg, keys, self.session_id), cfg)
                            self._append_idle(f"→ {texto}\n", "sys")
                        self._set_status("Enviando a Home Assistant…")
                        try:
                            dicho, tipo = ha_say(texto, cfg, keys)
                        except Exception as e:
                            self._append_idle(f"[error] {e}\n\n", "sys")
                            self._set_status(f"Error: {e}")
                            GLib.idle_add(self._set_icon, "normal")
                            return
                        GLib.idle_add(self._finish_ha, dicho, tipo, texto)
                        return
                    if config.mode(cfg) == "transcribe":
                        # modo dictado: solo transcribir y dejar el texto en el portapapeles
                        final = text
                        if cfg.get("polish", False):
                            self._set_status("Puliendo el texto…")
                            final = apply_replacements(
                                polish_text(text, cfg, keys, self.session_id), cfg)
                        GLib.idle_add(self._finish_transcript, final,
                                      text if final.strip() != text.strip() else None)
                        return
                    user_msg = {"role": "user", "content": text}
                    self.history.append(user_msg)
                    self._append_idle(f"{i18n.t('app.title')}: ", "sys")
                    use_web = bool(cfg.get("web_search", False))
                    self._set_status(i18n.t("status.searching_web") if use_web else "Pensando…")
                    holder = {"t0": time.time()}

                    def on_delta(piece):
                        GLib.idle_add(self._append, piece, "bot")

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
                    bits = [f"Listo · {dt:.1f} s"]
                    if cost is not None:
                        bits.append(f"STT ${cost:.4f}")
                    if usage.get("total_tokens"):
                        bits.append(f"{usage.get('total_tokens')} tok")
                    GLib.idle_add(self._finish_answer, answer, bits, text)
                    if speak_flag:
                        self._speak_async(answer, cfg, keys)
                except Exception as e:
                    transcript = locals().get("text")
                    if (transcript and config.mode(cfg) == "answer"
                            and cfg.get("copy_transcript") and cfg.get("copy_reply", True)):
                        # Si el LLM falla, el dictado todavía queda disponible.
                        GLib.idle_add(self._maybe_copy_transcript, transcript)
                    self._append_idle(f"[error] {e}\n\n", "sys")
                    self._set_status(f"Error: {e}")
                    GLib.idle_add(self._set_icon, "normal")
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
            self.session_id = str(uuid.uuid4())
            self.buf.set_text("")
            self._append(i18n.t("msg.new_conversation"), "sys")
            self.status.set_text(i18n.t("status.new_conversation"))

        def on_copy_conversation(self, *_):
            """Copia el texto seleccionado en pantalla o, si no hay selección, toda la conversación."""
            bounds = self.buf.get_selection_bounds()
            has_selection = bool(bounds and len(bounds) == 2)
            if has_selection:
                texto = self.buf.get_text(bounds[0], bounds[1], False)
            else:
                texto = self.buf.get_text(self.buf.get_start_iter(), self.buf.get_end_iter(), False)
            texto = texto.replace("\ufffc", "")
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
                self._append_copyable(f"Pulido: {text}", text, "bot")
                self._append(f"   (tal cual se oyó: {original})\n", "sys")
            self._append("\n", "sys")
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
            self._append_copyable(f"🏠 {dicho}", dicho, "bot")
            historial_add(self.cfg, frase, "homeassistant", dicho)
            bits = ["Home Assistant" + (f" · {tipo}" if tipo else "")]
            if self.cfg.get("copy_reply", True) and dicho:
                bits.append("copiado al portapapeles" if copy_to_clipboard(dicho) else "no se pudo copiar")
            self.status.set_text(" · ".join(bits))
            self._icono_listo_un_momento()
            self._feedback("done", "🏠 Home Assistant", dicho[:160])
            if self.cfg.get("speak_replies") or self.btn_tts.get_active():
                self._speak_async(dicho, self.cfg, self.keys)
            return False

        def _finish_answer(self, answer, bits, transcript=""):
            self._append_copy_button(answer)
            self._append("\n\n")
            self._icono_listo_un_momento()
            historial_add(self.cfg, answer, "answer")
            texto = config.answer_clipboard_text(self.cfg, answer, transcript)
            if texto:
                ok = copy_to_clipboard(texto)
                origen = "transcrito" if self.cfg.get("copy_transcript") else "respuesta"
                bits.append(f"{origen} copiado al portapapeles" if ok else "no se pudo copiar")
            self.status.set_text(" · ".join(bits))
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

        def _speak_async(self, text, cfg, keys):
            threading.Thread(
                target=speak,
                args=(text, cfg, keys),
                kwargs={
                    "on_error": lambda msg: GLib.idle_add(self.status.set_text, f"⚠ TTS: {msg}"),
                    "on_state": lambda active: GLib.idle_add(self.btn_stop_tts.set_sensitive, active),
                },
                daemon=True,
            ).start()

        def stop_tts(self, *_):
            stopped = stop_speaking()
            self.btn_stop_tts.set_sensitive(False)
            if stopped:
                self.status.set_text(i18n.t("status.tts_stopped"))
            return False

        def on_tts_toggled(self, btn):
            active = btn.get_active()
            if not active:
                stop_speaking()
                self.btn_stop_tts.set_sensitive(False)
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
