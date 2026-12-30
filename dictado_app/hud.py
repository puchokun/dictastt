"""Pastilla flotante (HUD) GTK3 para mostrar el estado de DictaSTT sin robar el foco."""

import math

from . import i18n
from .desktop import X11FullscreenDetector

try:
    import cairo
except Exception:  # pragma: no cover - cairo suele estar junto a GTK3
    cairo = None

HUD_POSITIONS = ("bottom-center", "top-center", "top-right", "bottom-right", "custom")
HUD_ACTIVE_WIDTH = 360
HUD_ACTIVE_HEIGHT = 42
HUD_IDLE_HEIGHT = 32

_HUD_STATES = (
    "idle",
    "recording",
    "transcribing",
    "thinking",
    "speaking",
    "done",
    "cancelled",
    "error",
)

_HUD_CSS = b"""
window.dictastt-hud-window {
    background-color: transparent;
}
.dictastt-hud-pill {
    background-color: rgba(24, 28, 36, 0.93);
    border: 1px solid rgba(255, 255, 255, 0.14);
    border-radius: 999px;
    padding: 5px 12px;
    color: #f8fafc;
}
.dictastt-hud-grip {
    color: rgba(203, 213, 225, 0.45);
    font-size: 12px;
}
.dictastt-hud-dot {
    font-size: 13px;
    font-weight: bold;
    color: #94a3b8;
}
.dictastt-hud-dot-idle { color: #7dd3fc; }
.dictastt-hud-dot-recording { color: #ef4444; }
.dictastt-hud-dot-transcribing { color: #f59e0b; }
.dictastt-hud-dot-thinking { color: #38bdf8; }
.dictastt-hud-dot-speaking { color: #a855f7; }
.dictastt-hud-dot-done { color: #22c55e; }
.dictastt-hud-dot-cancelled { color: #94a3b8; }
.dictastt-hud-dot-error { color: #f97316; }
.dictastt-hud-dot-dim { opacity: 0.35; }
.dictastt-hud-title {
    color: #f8fafc;
    font-size: 13px;
    font-weight: bold;
    font-feature-settings: "tnum";
}
.dictastt-hud-detail {
    color: #cbd5e1;
    font-size: 12px;
}
.dictastt-hud-btn {
    min-height: 22px;
    min-width: 24px;
    padding: 1px 6px;
    border-radius: 999px;
    background-image: none;
    background-color: rgba(255, 255, 255, 0.10);
    color: #f8fafc;
    border: none;
    box-shadow: none;
}
.dictastt-hud-btn:hover {
    background-color: rgba(255, 255, 255, 0.22);
}
"""

_css_loaded_screens = set()


def format_elapsed(seconds):
    """Formatea segundos transcurridos como 'M:SS' (mínimo '0:00')."""
    try:
        total = max(0, int(float(seconds)))
    except (TypeError, ValueError):
        total = 0
    return f"{total // 60}:{total % 60:02d}"


def normalize_rms_level(rms):
    """Convierte un valor RMS en [0.0, 1.0] con realce perceptual para voz."""
    try:
        val = float(rms)
    except (TypeError, ValueError):
        return 0.0
    if not math.isfinite(val) or val <= 0.0:
        return 0.0
    return min(1.0, max(0.0, (val ** 0.5) * 2.2))


def _valid_custom_pos(custom_pos):
    if not isinstance(custom_pos, (tuple, list)) or len(custom_pos) != 2:
        return None
    cx, cy = custom_pos
    if cx is None or cy is None or isinstance(cx, bool) or isinstance(cy, bool):
        return None
    try:
        fx, fy = float(cx), float(cy)
    except (TypeError, ValueError):
        return None
    if not (math.isfinite(fx) and math.isfinite(fy)):
        return None
    return int(fx), int(fy)


def compute_hud_geometry(workarea, width, height, position="bottom-center", margin=28,
                         custom_pos=None, anchor="left"):
    """Calcula la posición (x, y) de la pastilla dentro del área útil del monitor."""
    wx, wy, ww, wh = workarea
    pos = position if position in HUD_POSITIONS else "bottom-center"
    custom = _valid_custom_pos(custom_pos) if pos == "custom" else None
    if custom is not None:
        if anchor == "right":
            x = custom[0] - width
            y = custom[1]
        else:
            x, y = custom
    elif pos == "top-center":
        x = wx + (ww - width) // 2
        y = wy + margin
    elif pos == "top-right":
        x = wx + ww - width - margin
        y = wy + margin
    elif pos == "bottom-right":
        x = wx + ww - width - margin
        y = wy + wh - height - margin
    else:  # bottom-center (o custom sin coordenadas válidas)
        x = wx + (ww - width) // 2
        y = wy + wh - height - margin

    max_x = max(wx, wx + ww - width)
    max_y = max(wy, wy + wh - height)
    x = min(max(x, wx), max_x)
    y = min(max(y, wy), max_y)
    return int(x), int(y)


class DictationHUD:
    """Ventana flotante tipo pastilla siempre encima, arrastrable y sin robar el foco."""

    def __init__(self, Gtk, Gdk, GLib, Pango, cfg,
                 on_start=None, on_stop=None, on_cancel=None, on_stop_tts=None,
                 on_position_changed=None, on_context_menu=None,
                 fullscreen_detector=None):
        self.Gtk = Gtk
        self.Gdk = Gdk
        self.GLib = GLib
        self.Pango = Pango
        self.cfg = cfg
        self._on_start = on_start
        self._on_stop = on_stop
        self._on_cancel = on_cancel
        self._on_stop_tts = on_stop_tts
        self._on_position_changed = on_position_changed
        self._on_context_menu = on_context_menu

        self.state = "hidden"
        self._base_title = ""
        self._last_sec = -1
        self._hide_timer = 0
        self._pulse_timer = 0
        self._pulse_on = True
        self._level = 0.0
        self._bars = [0.0] * 5
        self._drag = None
        self._pending_reposition = False
        self._reposition_attempts = 0
        self._fs_detector = (
            fullscreen_detector if fullscreen_detector is not None else X11FullscreenDetector()
        )
        self._fs_timer = 0
        self._fullscreen_suppressed = False
        self._last_monitor_rect = None

        self.win = Gtk.Window(type=Gtk.WindowType.TOPLEVEL)
        self.win.set_title("DictaSTT HUD")
        self.win.set_decorated(False)
        self.win.set_resizable(False)
        self.win.set_keep_above(True)
        self.win.set_skip_taskbar_hint(True)
        self.win.set_skip_pager_hint(True)
        self.win.set_accept_focus(False)
        self.win.set_focus_on_map(False)
        try:
            self.win.set_type_hint(Gdk.WindowTypeHint.NOTIFICATION)
        except Exception:
            pass
        try:
            self.win.stick()
        except Exception:
            pass
        self.win.get_style_context().add_class("dictastt-hud-window")
        self.win.add_events(
            Gdk.EventMask.BUTTON_PRESS_MASK
            | Gdk.EventMask.BUTTON_RELEASE_MASK
            | Gdk.EventMask.POINTER_MOTION_MASK
        )
        self.win.connect("button-press-event", self._on_button_press)
        self.win.connect("motion-notify-event", self._on_motion)
        self.win.connect("button-release-event", self._on_button_release)
        self.win.connect("configure-event", self._on_configure_event)

        screen = self.win.get_screen()
        if screen is not None:
            self._ensure_css(screen)
            try:
                visual = screen.get_rgba_visual()
                if visual is not None and screen.is_composited():
                    self.win.set_visual(visual)
                    self.win.set_app_paintable(True)
            except Exception:
                pass

        self.win.connect("draw", self._on_window_draw)

        self.pill = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.pill.set_valign(Gtk.Align.CENTER)
        self.pill.get_style_context().add_class("dictastt-hud-pill")
        self.win.add(self.pill)

        self.grip = Gtk.Label(label="⠿")
        self.grip.set_valign(Gtk.Align.CENTER)
        self.grip.get_style_context().add_class("dictastt-hud-grip")
        self.pill.pack_start(self.grip, False, False, 0)

        self.dot = Gtk.Label(label="●")
        self.dot.set_valign(Gtk.Align.CENTER)
        self.dot.get_style_context().add_class("dictastt-hud-dot")
        self.pill.pack_start(self.dot, False, False, 0)

        self.lbl_title = Gtk.Label(label="")
        self.lbl_title.set_valign(Gtk.Align.CENTER)
        self.lbl_title.set_xalign(0.0)
        self.lbl_title.set_ellipsize(Pango.EllipsizeMode.END)
        self.lbl_title.set_width_chars(1)
        self.lbl_title.set_max_width_chars(16)
        self.lbl_title.get_style_context().add_class("dictastt-hud-title")
        self.pill.pack_start(self.lbl_title, False, False, 0)

        self.lbl_detail = Gtk.Label(label="")
        self.lbl_detail.set_valign(Gtk.Align.CENTER)
        self.lbl_detail.set_hexpand(True)
        self.lbl_detail.set_xalign(0.0)
        self.lbl_detail.set_ellipsize(Pango.EllipsizeMode.END)
        # width_chars=1 + hexpand=True hace que ocupe el hueco sobrante sin ensanchar la pastilla.
        self.lbl_detail.set_width_chars(1)
        self.lbl_detail.set_max_width_chars(1)
        self.lbl_detail.get_style_context().add_class("dictastt-hud-detail")
        self.pill.pack_start(self.lbl_detail, True, True, 0)

        self.meter = Gtk.DrawingArea()
        self.meter.set_valign(Gtk.Align.CENTER)
        self.meter.set_size_request(34, 16)
        self.meter.connect("draw", self._on_meter_draw)
        self.pill.pack_start(self.meter, False, False, 0)

        self.btn_mic = self._make_button("🎤", self._handle_start)
        self.pill.pack_start(self.btn_mic, False, False, 0)

        self.btn_stop = self._make_button("⏹", self._handle_stop)
        self.pill.pack_start(self.btn_stop, False, False, 0)

        self.btn_cancel = self._make_button("✕", self._handle_cancel)
        self.pill.pack_start(self.btn_cancel, False, False, 0)

        self.btn_stop_tts = self._make_button("🔇", self._handle_stop_tts)
        self.pill.pack_start(self.btn_stop_tts, False, False, 0)

        self.pill.show()
        self.grip.show()
        self.dot.show()
        self.lbl_title.show()
        self.lbl_detail.hide()
        self.meter.hide()
        self.btn_mic.hide()
        self.btn_stop.hide()
        self.btn_cancel.hide()
        self.btn_stop_tts.hide()

        self.apply_i18n()

    def _ensure_css(self, screen):
        key = id(screen)
        if key in _css_loaded_screens:
            return
        try:
            provider = self.Gtk.CssProvider()
            provider.load_from_data(_HUD_CSS)
            self.Gtk.StyleContext.add_provider_for_screen(
                screen,
                provider,
                self.Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION,
            )
            _css_loaded_screens.add(key)
        except Exception:
            pass

    def _make_button(self, label, handler):
        btn = self.Gtk.Button(label=label)
        btn.set_valign(self.Gtk.Align.CENTER)
        btn.set_relief(self.Gtk.ReliefStyle.NONE)
        btn.set_can_focus(False)
        btn.get_style_context().add_class("dictastt-hud-btn")
        btn.connect("clicked", handler)
        btn.connect("button-press-event", self._on_child_button_press)
        return btn

    def _on_child_button_press(self, _widget, event):
        if event.button == 3 and self._on_context_menu is not None:
            self._drag = None
            self._on_context_menu(event)
            return True
        return False

    def _handle_start(self, *_args):
        if self._on_start is not None:
            self._on_start()
        return False

    def _handle_stop(self, *_args):
        if self._on_stop is not None:
            self._on_stop()
        return False

    def _handle_cancel(self, *_args):
        if self._on_cancel is not None:
            self._on_cancel()
        return False

    def _handle_stop_tts(self, *_args):
        if self._on_stop_tts is not None:
            self._on_stop_tts()
        return False

    def _on_button_press(self, _widget, event):
        if event.button == 3:
            self._drag = None
            if self._on_context_menu is not None:
                self._on_context_menu(event)
            return True
        if event.button != 1:
            return False
        self._pending_reposition = False
        self._reposition_attempts = 0
        win_x, win_y = self.win.get_position()
        self._drag = {
            "start_root_x": float(event.x_root),
            "start_root_y": float(event.y_root),
            "win_x": int(win_x),
            "win_y": int(win_y),
            "last_x": int(win_x),
            "last_y": int(win_y),
            "moved": False,
        }
        return True

    def _on_motion(self, _widget, event):
        drag = self._drag
        if not drag:
            return False
        dx = float(event.x_root) - drag["start_root_x"]
        dy = float(event.y_root) - drag["start_root_y"]
        if not drag["moved"] and abs(dx) < 4.0 and abs(dy) < 4.0:
            return False
        drag["moved"] = True
        nx = int(drag["win_x"] + dx)
        ny = int(drag["win_y"] + dy)
        drag["last_x"] = nx
        drag["last_y"] = ny
        self.win.move(nx, ny)
        return True

    def _on_button_release(self, _widget, event):
        if event.button != 1:
            return False
        drag = self._drag
        self._drag = None
        if drag and drag["moved"]:
            wx, _wy, ww, _wh = self._get_workarea()
            cur_w = max(1, self.win.get_size()[0])
            last_x = int(drag["last_x"])
            last_y = int(drag["last_y"])
            self.cfg["hud_position"] = "custom"
            self.cfg["hud_x"] = last_x
            self.cfg["hud_y"] = last_y
            self._last_monitor_rect = None
            if (last_x + cur_w / 2.0) >= (wx + ww / 2.0):
                self.cfg["hud_anchor"] = "right"
                self.cfg["hud_right_x"] = int(last_x + cur_w)
            else:
                self.cfg["hud_anchor"] = "left"
                self.cfg["hud_right_x"] = None
            if self._on_position_changed is not None:
                try:
                    self._on_position_changed()
                except Exception:
                    pass
        return True

    def _on_window_draw(self, widget, cr):
        if cairo is not None and widget.get_app_paintable():
            try:
                cr.save()
                cr.set_operator(cairo.OPERATOR_SOURCE)
                cr.set_source_rgba(0.0, 0.0, 0.0, 0.0)
                cr.paint()
                cr.restore()
            except Exception:
                pass
        return False

    def _on_meter_draw(self, widget, cr):
        alloc = widget.get_allocation()
        w = max(1, alloc.width)
        h = max(1, alloc.height)
        n = len(self._bars)
        gap = 2.0
        bar_w = max(2.0, (w - gap * (n - 1)) / n)
        for i, level in enumerate(self._bars):
            bh = max(3.0, min(float(h), 3.0 + level * (h - 3.0)))
            x = i * (bar_w + gap)
            y = (h - bh) / 2.0
            cr.set_source_rgba(0.937, 0.267, 0.267, 0.45 + 0.55 * level)
            cr.rectangle(x, y, bar_w, bh)
            cr.fill()
        return False

    def _cancel_hide_timer(self):
        if self._hide_timer:
            self.GLib.source_remove(self._hide_timer)
            self._hide_timer = 0

    def _cancel_pulse_timer(self):
        if self._pulse_timer:
            self.GLib.source_remove(self._pulse_timer)
            self._pulse_timer = 0
        self._pulse_on = True
        self.dot.get_style_context().remove_class("dictastt-hud-dot-dim")

    def _pulse_tick(self):
        if self.state != "recording":
            self._pulse_timer = 0
            self.dot.get_style_context().remove_class("dictastt-hud-dot-dim")
            return False
        self._pulse_on = not self._pulse_on
        ctx = self.dot.get_style_context()
        if self._pulse_on:
            ctx.remove_class("dictastt-hud-dot-dim")
        else:
            ctx.add_class("dictastt-hud-dot-dim")
        return True

    def _set_dot_state(self, state):
        ctx = self.dot.get_style_context()
        for name in _HUD_STATES:
            ctx.remove_class(f"dictastt-hud-dot-{name}")
        if state in _HUD_STATES:
            ctx.add_class(f"dictastt-hud-dot-{state}")

    def _on_auto_hide(self):
        self._hide_timer = 0
        self.hide(force=False)
        return False

    def _cancel_fs_timer(self):
        if self._fs_timer:
            self.GLib.source_remove(self._fs_timer)
            self._fs_timer = 0

    def _sync_fs_timer(self):
        needed = bool(
            self.cfg.get("hud_enabled", True)
            and self.cfg.get("hud_always_visible", False)
            and self.cfg.get("hud_hide_fullscreen", True)
        )
        if needed and not self._fs_timer:
            self._fs_timer = self.GLib.timeout_add(600, self._poll_fullscreen)
        elif not needed:
            self._cancel_fs_timer()

    def _own_xids(self):
        gdk_win = self.win.get_window()
        if gdk_win is not None and hasattr(gdk_win, "get_xid"):
            try:
                return (gdk_win.get_xid(),)
            except Exception:
                pass
        return ()

    def _should_hide_for_fullscreen(self):
        if not self.cfg.get("hud_hide_fullscreen", True) or self._fs_detector is None:
            return False
        rect = self._get_monitor_rect()
        return bool(
            self._fs_detector.has_fullscreen_on_monitor(rect, exclude_xids=self._own_xids())
        )

    def _poll_fullscreen(self):
        if not (self.cfg.get("hud_enabled", True)
                and self.cfg.get("hud_always_visible", False)
                and self.cfg.get("hud_hide_fullscreen", True)):
            self._fs_timer = 0
            return False
        if self.state != "idle" or self._drag:
            return True
        fs = self._should_hide_for_fullscreen()
        if fs and not self._fullscreen_suppressed:
            self._fullscreen_suppressed = True
            self._pending_reposition = False
            self.win.hide()
        elif not fs and self._fullscreen_suppressed:
            self._fullscreen_suppressed = False
            self.show_idle()
        return True

    def show_idle(self):
        """Muestra la pastilla compacta en reposo para dictar en un clic sin robar foco."""
        if not self.cfg.get("hud_enabled", True) or not self.cfg.get("hud_always_visible", False):
            self.hide(force=True)
            return False

        self._sync_fs_timer()
        self._cancel_hide_timer()
        self._cancel_pulse_timer()
        self.state = "idle"
        self._last_sec = -1
        self._bars = [0.0] * 5
        if self._should_hide_for_fullscreen():
            self._fullscreen_suppressed = True
            self._pending_reposition = False
            self.win.hide()
            return False
        self._fullscreen_suppressed = False
        self._set_dot_state("idle")

        self.grip.show()
        self.dot.show()
        self.lbl_title.hide()
        self.lbl_detail.hide()
        self.meter.hide()
        self.btn_mic.show()
        self.btn_stop.hide()
        self.btn_cancel.hide()
        self.btn_stop_tts.hide()

        self.pill.set_size_request(-1, HUD_IDLE_HEIGHT)
        self.win.set_size_request(-1, -1)
        self.win.resize(1, 1)
        self.win.show()
        self._schedule_reposition()
        self._get_monitor_rect()
        return False

    def show_state(self, state, title, detail="", auto_hide_ms=0, show_meter=False):
        """Muestra o actualiza la pastilla del HUD con tamaño continuo para estados activos."""
        if not self.cfg.get("hud_enabled", True):
            self.hide(force=True)
            return False

        self._cancel_hide_timer()
        self._fullscreen_suppressed = False
        prev_state = self.state
        was_visible = self.win.get_visible()
        self.state = state
        self._set_dot_state(state)

        self._base_title = str(title or "").strip()
        if state != "recording" or prev_state != "recording":
            self._last_sec = -1
        self.lbl_title.set_text(self._base_title)

        clean_detail = " ".join(str(detail or "").split())
        self.lbl_detail.set_text(clean_detail)

        self.grip.show()
        self.dot.show()
        self.lbl_title.show()
        # Mantener lbl_detail visible (hexpand=True) para anclar los botones y evitar saltos de tamaño.
        self.lbl_detail.show()
        self.btn_mic.hide()

        if state == "recording" and show_meter:
            if prev_state != "recording":
                self._bars = [0.0] * 5
            self.meter.show()
        else:
            self._bars = [0.0] * 5
            self.meter.hide()

        if state == "recording":
            self.btn_stop.show()
            self.btn_cancel.show()
            self.btn_stop_tts.hide()
            if not self._pulse_timer:
                self._pulse_on = True
                self.dot.get_style_context().remove_class("dictastt-hud-dot-dim")
                self._pulse_timer = self.GLib.timeout_add(450, self._pulse_tick)
        elif state == "speaking":
            self._cancel_pulse_timer()
            self.btn_stop.hide()
            self.btn_cancel.hide()
            self.btn_stop_tts.show()
        else:
            self._cancel_pulse_timer()
            self.btn_stop.hide()
            self.btn_cancel.hide()
            self.btn_stop_tts.hide()

        self.pill.set_size_request(HUD_ACTIVE_WIDTH, HUD_ACTIVE_HEIGHT)
        self.win.set_size_request(HUD_ACTIVE_WIDTH, HUD_ACTIVE_HEIGHT)
        need_relayout = prev_state in ("hidden", "idle") or not was_visible
        self.win.show()
        if need_relayout:
            self.win.resize(HUD_ACTIVE_WIDTH, HUD_ACTIVE_HEIGHT)
            self._schedule_reposition()

        if auto_hide_ms and auto_hide_ms > 0:
            self._hide_timer = self.GLib.timeout_add(int(auto_hide_ms), self._on_auto_hide)
        return False

    def update_timer(self, elapsed_s):
        """Actualiza el cronómetro mientras se graba (solo al cambiar de segundo)."""
        if self.state != "recording":
            return False
        sec = max(0, int(elapsed_s))
        if sec == self._last_sec:
            return False
        self._last_sec = sec
        self.lbl_title.set_text(f"{self._base_title} · {format_elapsed(sec)}")
        return False

    def update_level(self, rms):
        """Actualiza el vúmetro en vivo con el nivel RMS del micrófono."""
        if self.state != "recording" or not self.meter.get_visible():
            return False
        self._level = normalize_rms_level(rms)
        self._bars = self._bars[1:] + [self._level]
        self.meter.queue_draw()
        return False

    def _get_monitor(self, use_window=False):
        display = self.Gdk.Display.get_default()
        if display is None:
            return None
        monitor = None
        if self.cfg.get("hud_position") == "custom":
            custom = _valid_custom_pos((self.cfg.get("hud_x"), self.cfg.get("hud_y")))
            if custom is not None:
                try:
                    monitor = display.get_monitor_at_point(custom[0], custom[1])
                except Exception:
                    monitor = None
        if monitor is None and use_window:
            try:
                if self.win.get_visible() and self.win.get_window() is not None:
                    monitor = display.get_monitor_at_window(self.win.get_window())
            except Exception:
                monitor = None
        if monitor is None:
            try:
                seat = display.get_default_seat()
                pointer = seat.get_pointer() if seat is not None else None
                if pointer is not None:
                    _screen, px, py = pointer.get_position()
                    monitor = display.get_monitor_at_point(px, py)
            except Exception:
                monitor = None
        if monitor is None:
            try:
                monitor = display.get_primary_monitor()
            except Exception:
                monitor = None
        if monitor is None:
            try:
                if display.get_n_monitors() > 0:
                    monitor = display.get_monitor(0)
            except Exception:
                monitor = None
        return monitor

    def _get_workarea(self):
        monitor = self._get_monitor(use_window=False)
        if monitor is not None:
            try:
                wa = monitor.get_workarea()
                return (wa.x, wa.y, wa.width, wa.height)
            except Exception:
                pass
        return (0, 0, 1280, 720)

    def _get_monitor_rect(self):
        is_custom = (
            self.cfg.get("hud_position") == "custom"
            and _valid_custom_pos((self.cfg.get("hud_x"), self.cfg.get("hud_y"))) is not None
        )
        if not is_custom and not self.win.get_visible() and self._last_monitor_rect is not None:
            return self._last_monitor_rect
        monitor = self._get_monitor(use_window=True)
        if monitor is not None:
            try:
                g = monitor.get_geometry()
                scale = max(1, int(monitor.get_scale_factor() or 1))
                rect = (g.x * scale, g.y * scale, g.width * scale, g.height * scale)
                self._last_monitor_rect = rect
                return rect
            except Exception:
                pass
        return self._last_monitor_rect

    def _compute_target_pos(self, actual_size=None):
        workarea = self._get_workarea()
        if actual_size is not None:
            width = max(1, int(actual_size[0]))
            height = max(1, int(actual_size[1]))
        else:
            nat_req = self.win.get_preferred_size()[1]
            if self.state == "idle":
                width = max(68, nat_req.width)
                height = max(HUD_IDLE_HEIGHT, nat_req.height)
            else:
                width = max(HUD_ACTIVE_WIDTH, nat_req.width)
                height = max(HUD_ACTIVE_HEIGHT, nat_req.height)
        pos = self.cfg.get("hud_position", "bottom-center")
        if (pos == "custom"
                and self.cfg.get("hud_anchor") == "right"
                and self.cfg.get("hud_right_x") is not None):
            custom_pos = (self.cfg.get("hud_right_x"), self.cfg.get("hud_y"))
            anchor = "right"
        else:
            custom_pos = (self.cfg.get("hud_x"), self.cfg.get("hud_y"))
            anchor = "left"
        return compute_hud_geometry(
            workarea, width, height, position=pos, custom_pos=custom_pos, anchor=anchor
        )

    def reposition(self, actual_size=None):
        """Coloca la pastilla en la posición configurada del monitor activo."""
        try:
            x, y = self._compute_target_pos(actual_size=actual_size)
            self.win.move(x, y)
            return (x, y)
        except Exception:
            return None

    def _schedule_reposition(self):
        self._pending_reposition = True
        self._reposition_attempts = 0
        self.reposition()
        self.GLib.idle_add(self._deferred_reposition)

    def _deferred_reposition(self):
        if not self._pending_reposition or self._drag or self.state == "hidden":
            return False
        w, h = self.win.get_size()
        if self.state == "idle" and w >= HUD_ACTIVE_WIDTH:
            # Esperar a que el gestor de ventanas termine de encoger la ventana (configure-event).
            return False
        self.reposition(actual_size=(w, h))
        return False

    def _on_configure_event(self, _widget, event):
        if not self._pending_reposition or self._drag or self.state == "hidden":
            return False
        if self.state == "idle":
            if event.width >= HUD_ACTIVE_WIDTH:
                return False
        else:
            if event.width < HUD_ACTIVE_WIDTH - 4:
                return False
        target = self._compute_target_pos(actual_size=(event.width, event.height))
        tx, ty = target
        if (abs(event.x - tx) > 1 or abs(event.y - ty) > 1) and self._reposition_attempts < 3:
            self._reposition_attempts += 1
            self.win.move(tx, ty)
        else:
            self._pending_reposition = False
            self._reposition_attempts = 0
        return False

    def apply_i18n(self):
        """Actualiza los tooltips según el idioma activo."""
        self.grip.set_tooltip_text(i18n.t("hud.tooltip.drag"))
        self.btn_mic.set_tooltip_text(i18n.t("hud.tooltip.start"))
        self.btn_stop.set_tooltip_text(i18n.t("hud.tooltip.stop"))
        self.btn_cancel.set_tooltip_text(i18n.t("hud.tooltip.cancel"))
        self.btn_stop_tts.set_tooltip_text(i18n.t("hud.tooltip.stop_tts"))
        return False

    def apply_config(self, preview=False):
        """Aplica cambios de configuración del HUD en caliente."""
        self._sync_fs_timer()
        if not self.cfg.get("hud_enabled", True):
            self.hide(force=True)
            return False
        if self.state == "hidden":
            if preview:
                pos = self.cfg.get("hud_position", "bottom-center")
                if pos not in HUD_POSITIONS:
                    pos = "bottom-center"
                self.show_state(
                    "done",
                    i18n.t("hud.preview"),
                    i18n.t(f"settings.hud_position.{pos}"),
                    auto_hide_ms=1600,
                )
            elif self.cfg.get("hud_always_visible", False):
                self.show_idle()
        elif self.state == "idle":
            if not self.cfg.get("hud_always_visible", False):
                self.hide(force=True)
            elif not self.cfg.get("hud_hide_fullscreen", True) and self._fullscreen_suppressed:
                self._fullscreen_suppressed = False
                self.show_idle()
            elif self.cfg.get("hud_hide_fullscreen", True):
                self._poll_fullscreen()
                if not self._fullscreen_suppressed:
                    self._schedule_reposition()
            else:
                self._schedule_reposition()
        else:
            self._schedule_reposition()
        return False

    def hide(self, force=False):
        """Oculta la pastilla (o vuelve a modo compacto si hud_always_visible está activo)."""
        if not force and self.cfg.get("hud_enabled", True) and self.cfg.get("hud_always_visible", False):
            self.show_idle()
            return False
        self._cancel_hide_timer()
        self._cancel_pulse_timer()
        self._cancel_fs_timer()
        self._fullscreen_suppressed = False
        self._pending_reposition = False
        self._reposition_attempts = 0
        self.state = "hidden"
        self._last_sec = -1
        self._bars = [0.0] * 5
        self.win.hide()
        return False

    def destroy(self):
        """Libera la ventana del HUD al salir de la aplicación."""
        self.hide(force=True)
        if self._fs_detector is not None:
            try:
                self._fs_detector.close()
            except Exception:
                pass
        self.win.destroy()
