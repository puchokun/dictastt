"""Vista de conversación moderna con tarjetas de mensaje y botón de copiar."""

import time

from . import i18n

_BANNER_KINDS = ("welcome", "sys", "warn", "error")

_CHAT_CSS = b"""
.dictastt-chat-scroll,
.dictastt-chat-scroll viewport {
    background-color: transparent;
    border: none;
}
.dictastt-chat-feed {
    padding: 12px 12px 14px 12px;
}
.dictastt-msg {
    border-radius: 12px;
    padding: 9px 12px 10px 12px;
    border: 1px solid alpha(@theme_fg_color, 0.11);
}
.dictastt-msg-user {
    background-color: alpha(@theme_selected_bg_color, 0.14);
    border-color: alpha(@theme_selected_bg_color, 0.28);
    border-radius: 12px 12px 4px 12px;
}
.dictastt-msg-assistant {
    background-color: alpha(@theme_fg_color, 0.045);
    border-color: alpha(@theme_fg_color, 0.12);
    border-radius: 12px 12px 12px 4px;
}
.dictastt-msg-polish {
    background-color: alpha(#38bdf8, 0.10);
    border-color: alpha(#38bdf8, 0.26);
    border-radius: 12px 12px 12px 4px;
}
.dictastt-msg-ha {
    background-color: alpha(#22c55e, 0.10);
    border-color: alpha(#22c55e, 0.26);
    border-radius: 12px 12px 12px 4px;
}
.dictastt-msg-header {
    margin-bottom: 4px;
}
.dictastt-msg-role {
    font-size: 11.5px;
    font-weight: bold;
    color: alpha(@theme_fg_color, 0.85);
}
.dictastt-msg-time {
    font-size: 10.5px;
    color: alpha(@theme_fg_color, 0.48);
}
.dictastt-msg-body {
    font-size: 13.5px;
    color: @theme_fg_color;
}
.dictastt-msg-body-placeholder {
    font-style: italic;
    color: alpha(@theme_fg_color, 0.55);
}
.dictastt-msg-meta {
    font-size: 10.5px;
    color: alpha(@theme_fg_color, 0.52);
    margin-top: 4px;
}
.dictastt-copy-btn {
    min-height: 22px;
    min-width: 0;
    padding: 2px 9px;
    border-radius: 7px;
    font-size: 11px;
    background-image: none;
    background-color: alpha(@theme_fg_color, 0.06);
    border: 1px solid alpha(@theme_fg_color, 0.14);
    color: alpha(@theme_fg_color, 0.82);
    box-shadow: none;
}
.dictastt-copy-btn:hover {
    background-color: alpha(@theme_fg_color, 0.12);
    border-color: alpha(@theme_fg_color, 0.24);
}
.dictastt-copy-btn:active {
    background-color: alpha(@theme_fg_color, 0.18);
}
.dictastt-copy-btn-copied,
.dictastt-copy-btn-copied:hover {
    background-color: alpha(#22c55e, 0.20);
    border-color: alpha(#22c55e, 0.55);
    color: @theme_fg_color;
}
.dictastt-banner {
    border-radius: 9px;
    padding: 8px 11px;
    font-size: 11.5px;
    color: alpha(@theme_fg_color, 0.72);
    background-color: alpha(@theme_fg_color, 0.045);
    border: 1px solid alpha(@theme_fg_color, 0.09);
}
.dictastt-banner-warn {
    background-color: alpha(#f59e0b, 0.12);
    border-color: alpha(#f59e0b, 0.32);
    color: @theme_fg_color;
}
.dictastt-banner-error {
    background-color: alpha(#ef4444, 0.12);
    border-color: alpha(#ef4444, 0.32);
    color: @theme_fg_color;
}
"""

_chat_css_screens = set()


def _ensure_chat_css(Gtk, widget):
    screen = widget.get_screen()
    if screen is None:
        return
    key = id(screen)
    if key in _chat_css_screens:
        return
    try:
        provider = Gtk.CssProvider()
        provider.load_from_data(_CHAT_CSS)
        Gtk.StyleContext.add_provider_for_screen(
            screen, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
        )
        _chat_css_screens.add(key)
    except Exception:
        pass


def extract_label_selection(bounds, full_text):
    """Extrae el texto seleccionado de Gtk.Label.get_selection_bounds() de forma segura."""
    if not bounds or not full_text:
        return ""
    if len(bounds) == 3:
        ok, start, end = bounds
        if not ok:
            return ""
    elif len(bounds) == 2:
        start, end = bounds
    else:
        return ""
    try:
        s = int(start)
        e = int(end)
    except (TypeError, ValueError):
        return ""
    if s < 0 or e <= s or s >= len(full_text):
        return ""
    return full_text[s:min(e, len(full_text))]


def format_conversation_text(entries):
    """Serializa las tarjetas de conversación a texto plano excluyendo banners del sistema."""
    blocks = []
    for entry in entries or ():
        kind = entry.get("kind", "")
        if kind in _BANNER_KINDS:
            continue
        text = str(entry.get("text") or "").strip()
        if not text:
            continue
        role = str(entry.get("role") or "").strip()
        blocks.append(f"{role}: {text}" if role else text)
    return "\n\n".join(blocks)


class ChatFeed:
    """Lista scrollable de tarjetas de mensaje modernas sin usar Gtk.TextView plano."""

    def __init__(self, Gtk, GLib, Pango, on_copy=None):
        self.Gtk = Gtk
        self.GLib = GLib
        self.Pango = Pango
        self._on_copy = on_copy
        self._entries = []
        self._scroll_idle = 0
        self._stick_to_bottom = True

        self.widget = Gtk.ScrolledWindow()
        self.widget.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.widget.set_vexpand(True)
        self.widget.set_hexpand(True)
        self.widget.get_style_context().add_class("dictastt-chat-scroll")
        _ensure_chat_css(Gtk, self.widget)

        self._list_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        self._list_box.set_valign(Gtk.Align.START)
        self._list_box.set_hexpand(True)
        self._list_box.get_style_context().add_class("dictastt-chat-feed")
        self.widget.add(self._list_box)

        vadj = self.widget.get_vadjustment()
        if vadj is not None:
            vadj.connect("value-changed", self._on_vadj_value_changed)
            vadj.connect("changed", self._on_vadj_changed)

    def _is_near_bottom(self):
        vadj = self.widget.get_vadjustment()
        if vadj is None:
            return True
        upper = vadj.get_upper()
        page = vadj.get_page_size()
        if upper <= page:
            return True
        return (upper - page - vadj.get_value()) <= 48.0

    def _on_vadj_value_changed(self, _vadj):
        self._stick_to_bottom = self._is_near_bottom()

    def _on_vadj_changed(self, _vadj):
        if self._stick_to_bottom:
            self.scroll_to_bottom(force=False)

    def _do_scroll_bottom(self):
        self._scroll_idle = 0
        vadj = self.widget.get_vadjustment()
        if vadj is not None:
            target = max(0.0, vadj.get_upper() - vadj.get_page_size())
            vadj.set_value(target)
        return False

    def scroll_to_bottom(self, force=False):
        if force:
            self._stick_to_bottom = True
        if not self._stick_to_bottom:
            return False
        if not self._scroll_idle:
            self._scroll_idle = self.GLib.idle_add(self._do_scroll_bottom)
        return False

    def _make_body_label(self, text, *, selectable=True, css_class="dictastt-msg-body"):
        lbl = self.Gtk.Label(label=text)
        lbl.set_line_wrap(True)
        lbl.set_line_wrap_mode(self.Pango.WrapMode.WORD_CHAR)
        lbl.set_xalign(0.0)
        lbl.set_yalign(0.0)
        lbl.set_selectable(selectable)
        lbl.set_hexpand(True)
        if css_class:
            lbl.get_style_context().add_class(css_class)
        return lbl

    def add_welcome(self, summary_line, hint_line):
        """Añade la tarjeta de bienvenida compacta con resumen y sugerencia."""
        card = self.Gtk.Box(orientation=self.Gtk.Orientation.VERTICAL, spacing=4)
        card.set_hexpand(True)
        card.get_style_context().add_class("dictastt-banner")

        lbl_sum = self._make_body_label(summary_line, selectable=False, css_class="")
        lbl_sum.set_markup(
            f"<b>{self.GLib.markup_escape_text(str(summary_line or ''))}</b>"
        )
        card.pack_start(lbl_sum, False, False, 0)

        labels = [lbl_sum]
        if (hint_line or "").strip():
            lbl_hint = self._make_body_label(hint_line, selectable=False, css_class="")
            lbl_hint.set_opacity(0.86)
            card.pack_start(lbl_hint, False, False, 0)
            labels.append(lbl_hint)

        card.show_all()
        self._list_box.pack_start(card, False, False, 0)
        entry = {
            "kind": "welcome",
            "role": "",
            "text": "",
            "copy_text": "",
            "widget": card,
            "labels": labels,
            "copy_timer": 0,
        }
        self._entries.append(entry)
        self.scroll_to_bottom(force=True)
        return entry

    def add_notice(self, text, level="sys"):
        """Añade un aviso del sistema, advertencia o error como banner discreto."""
        clean = str(text or "").strip()
        if not clean:
            return None
        kind = level if level in ("sys", "warn", "error") else "sys"
        card = self.Gtk.Box(orientation=self.Gtk.Orientation.VERTICAL, spacing=2)
        card.set_hexpand(True)
        ctx = card.get_style_context()
        ctx.add_class("dictastt-banner")
        if kind == "warn":
            ctx.add_class("dictastt-banner-warn")
        elif kind == "error":
            ctx.add_class("dictastt-banner-error")

        selectable = kind in ("warn", "error")
        lbl = self._make_body_label(clean, selectable=selectable, css_class="")
        card.pack_start(lbl, False, False, 0)
        card.show_all()
        self._list_box.pack_start(card, False, False, 0)
        entry = {
            "kind": kind,
            "role": "",
            "text": clean,
            "copy_text": clean if selectable else "",
            "widget": card,
            "labels": [lbl] if selectable else [],
            "copy_timer": 0,
        }
        self._entries.append(entry)
        self.scroll_to_bottom(force=False)
        return entry

    def _cancel_copy_timer(self, entry):
        tid = entry.get("copy_timer", 0)
        if tid:
            try:
                self.GLib.source_remove(tid)
            except Exception:
                pass
            entry["copy_timer"] = 0

    def _set_copy_btn_state(self, entry, copied):
        btn = entry.get("copy_btn")
        icon = entry.get("copy_icon")
        lbl = entry.get("copy_label")
        if btn is None or icon is None or lbl is None:
            return
        ctx = btn.get_style_context()
        if copied:
            icon.set_from_icon_name("object-select-symbolic", self.Gtk.IconSize.MENU)
            lbl.set_text(i18n.t("btn.copied"))
            ctx.add_class("dictastt-copy-btn-copied")
        else:
            icon.set_from_icon_name("edit-copy-symbolic", self.Gtk.IconSize.MENU)
            lbl.set_text(i18n.t("btn.copy_entry"))
            ctx.remove_class("dictastt-copy-btn-copied")

    def _handle_copy_click(self, entry):
        text = entry.get("copy_text") or ""
        if not text.strip() or self._on_copy is None:
            return
        ok = False
        try:
            ok = bool(self._on_copy(text))
        except Exception:
            ok = False
        if not ok:
            return
        self._cancel_copy_timer(entry)
        self._set_copy_btn_state(entry, True)

        def _restore():
            entry["copy_timer"] = 0
            btn = entry.get("copy_btn")
            if btn is None or btn.get_parent() is None:
                return False
            self._set_copy_btn_state(entry, False)
            return False

        entry["copy_timer"] = self.GLib.timeout_add(1500, _restore)

    def add_message(self, kind, role_label, text, *, copy_text=None,
                    meta="", timestamp=None, placeholder=False):
        """Añade una tarjeta de mensaje estilizada con cabecera, hora y botón Copiar."""
        msg_kind = kind if kind in ("user", "assistant", "polish", "ha") else "assistant"
        ts = timestamp if timestamp is not None else time.strftime("%H:%M")
        body_text = str(text or "")
        effective_copy = body_text if copy_text is None else str(copy_text)

        card = self.Gtk.Box(orientation=self.Gtk.Orientation.VERTICAL, spacing=2)
        card.set_halign(self.Gtk.Align.FILL)
        card.set_hexpand(True)
        if msg_kind == "user":
            card.set_margin_start(36)
            card.set_margin_end(0)
        else:
            card.set_margin_start(0)
            card.set_margin_end(24)
        ctx = card.get_style_context()
        ctx.add_class("dictastt-msg")
        ctx.add_class(f"dictastt-msg-{msg_kind}")

        header = self.Gtk.Box(orientation=self.Gtk.Orientation.HORIZONTAL, spacing=6)
        header.get_style_context().add_class("dictastt-msg-header")

        role_lbl = self.Gtk.Label(label=role_label, xalign=0.0)
        role_lbl.get_style_context().add_class("dictastt-msg-role")
        header.pack_start(role_lbl, False, False, 0)

        time_lbl = self.Gtk.Label(label=ts, xalign=0.0)
        time_lbl.get_style_context().add_class("dictastt-msg-time")
        header.pack_start(time_lbl, False, False, 0)

        copy_btn = self.Gtk.Button()
        copy_btn.set_relief(self.Gtk.ReliefStyle.NONE)
        copy_btn.set_can_focus(False)
        copy_btn.set_valign(self.Gtk.Align.CENTER)
        copy_btn.set_tooltip_text(i18n.t("tooltip.copy_entry"))
        copy_btn.get_style_context().add_class("dictastt-copy-btn")
        copy_box = self.Gtk.Box(orientation=self.Gtk.Orientation.HORIZONTAL, spacing=4)
        copy_icon = self.Gtk.Image.new_from_icon_name("edit-copy-symbolic", self.Gtk.IconSize.MENU)
        copy_lbl = self.Gtk.Label(label=i18n.t("btn.copy_entry"))
        copy_box.pack_start(copy_icon, False, False, 0)
        copy_box.pack_start(copy_lbl, False, False, 0)
        copy_btn.add(copy_box)
        copy_btn.set_no_show_all(True)
        header.pack_end(copy_btn, False, False, 0)
        card.pack_start(header, False, False, 0)

        body_lbl = self._make_body_label(body_text, selectable=True)
        if placeholder:
            body_lbl.get_style_context().add_class("dictastt-msg-body-placeholder")
        card.pack_start(body_lbl, False, False, 0)

        meta_str = str(meta or "").strip()
        meta_lbl = self._make_body_label(meta_str, selectable=True, css_class="dictastt-msg-meta")
        meta_lbl.set_no_show_all(True)
        card.pack_start(meta_lbl, False, False, 0)

        entry = {
            "kind": msg_kind,
            "role": str(role_label or ""),
            "text": body_text,
            "copy_text": effective_copy,
            "widget": card,
            "body_label": body_lbl,
            "meta_label": meta_lbl,
            "copy_btn": copy_btn,
            "copy_icon": copy_icon,
            "copy_label": copy_lbl,
            "labels": [body_lbl, meta_lbl],
            "copy_timer": 0,
            "streaming": False,
        }
        copy_btn.connect("clicked", lambda _b, e=entry: self._handle_copy_click(e))

        card.show_all()
        copy_box.show_all()
        if effective_copy.strip():
            copy_btn.show()
        else:
            copy_btn.hide()
        if meta_str:
            meta_lbl.show()
        else:
            meta_lbl.hide()

        self._list_box.pack_start(card, False, False, 0)
        self._entries.append(entry)
        self.scroll_to_bottom(force=True)
        return entry

    def begin_stream(self, role_label, placeholder=""):
        """Crea una tarjeta de asistente en modo streaming con texto de espera."""
        wait_text = placeholder or i18n.t("chat.thinking_placeholder")
        entry = self.add_message(
            "assistant", role_label, wait_text, copy_text="", placeholder=True
        )
        entry["streaming"] = True
        entry["text"] = ""
        return entry

    def append_stream_delta(self, entry, piece):
        """Añade un fragmento de texto en vivo a una tarjeta en streaming."""
        if not entry or not piece:
            return False
        widget = entry.get("widget")
        if widget is None or widget.get_parent() is None:
            return False
        body_lbl = entry["body_label"]
        if not entry["text"]:
            body_lbl.get_style_context().remove_class("dictastt-msg-body-placeholder")
        entry["text"] += piece
        entry["copy_text"] = entry["text"]
        body_lbl.set_text(entry["text"])
        if entry["copy_text"].strip():
            entry["copy_btn"].show()
        self.scroll_to_bottom(force=False)
        return False

    def finish_stream(self, entry, final_text, meta=""):
        """Consolida la tarjeta en streaming con el texto definitivo y metadatos."""
        if not entry:
            return False
        widget = entry.get("widget")
        if widget is None or widget.get_parent() is None:
            return False
        text = str(final_text or "")
        body_lbl = entry["body_label"]
        body_lbl.get_style_context().remove_class("dictastt-msg-body-placeholder")
        entry["text"] = text
        entry["copy_text"] = text
        entry["streaming"] = False
        body_lbl.set_text(text)
        if text.strip():
            entry["copy_btn"].show()
        else:
            entry["copy_btn"].hide()
        meta_str = str(meta or "").strip()
        meta_lbl = entry["meta_label"]
        if meta_str:
            meta_lbl.set_text(meta_str)
            meta_lbl.show()
        else:
            meta_lbl.set_text("")
            meta_lbl.hide()
        self.scroll_to_bottom(force=False)
        return False

    def remove_entry(self, entry):
        """Elimina una tarjeta concreta (por ejemplo, placeholder tras error)."""
        if not entry:
            return False
        self._cancel_copy_timer(entry)
        widget = entry.get("widget")
        if widget is not None:
            if widget.get_parent() is self._list_box:
                self._list_box.remove(widget)
            try:
                widget.destroy()
            except Exception:
                pass
        try:
            self._entries.remove(entry)
        except ValueError:
            pass
        return False

    def clear(self):
        """Vacía todas las tarjetas y cancela temporizadores pendientes."""
        if self._scroll_idle:
            try:
                self.GLib.source_remove(self._scroll_idle)
            except Exception:
                pass
            self._scroll_idle = 0
        for entry in list(self._entries):
            self._cancel_copy_timer(entry)
            widget = entry.get("widget")
            if widget is not None:
                if widget.get_parent() is self._list_box:
                    self._list_box.remove(widget)
                try:
                    widget.destroy()
                except Exception:
                    pass
        self._entries.clear()
        self._stick_to_bottom = True

    def get_selected_text(self):
        """Devuelve el primer fragmento seleccionado en las etiquetas del historial."""
        for entry in self._entries:
            for lbl in entry.get("labels") or ():
                if not lbl.get_visible():
                    continue
                sel = extract_label_selection(lbl.get_selection_bounds(), lbl.get_text())
                if sel:
                    return sel
        return ""

    def export_conversation_text(self):
        """Devuelve la conversación formateada para copiar al portapapeles."""
        return format_conversation_text(self._entries)

    def apply_i18n(self):
        """Actualiza tooltips y etiquetas de botones Copiar existentes."""
        tip = i18n.t("tooltip.copy_entry")
        for entry in self._entries:
            btn = entry.get("copy_btn")
            if btn is None:
                continue
            btn.set_tooltip_text(tip)
            if not entry.get("copy_timer"):
                self._set_copy_btn_state(entry, False)
