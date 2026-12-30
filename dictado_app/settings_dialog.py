"""Diálogo de Configuración de DictaSTT con barra lateral (Gtk.StackSidebar) y tarjetas."""

import threading

from . import __version__, config, i18n
from .audio import list_audio_sources
from .backends import (
    ask_openrouter,
    configure_whisper_idle_unload,
    fetch_openrouter_models,
    ha_discover_agents,
    ha_say,
    load_cached_openrouter_models,
    probe_whisper_cuda,
    searxng_ping,
    unload_whisper_models,
    voices_for_tts_model,
)
from .desktop import PTT_KEYS
from .hud import HUD_POSITIONS

_SETTINGS_CSS = b"""
.dictastt-settings-sidebar {
    border-right: 1px solid alpha(@theme_fg_color, 0.12);
    background-color: alpha(@theme_base_color, 0.45);
}
.dictastt-settings-sidebar list {
    background-color: transparent;
}
.dictastt-settings-sidebar row {
    padding: 9px 14px;
    border-radius: 6px;
    margin: 2px 6px;
}
.dictastt-settings-page-title {
    font-size: 16px;
    font-weight: bold;
    margin-bottom: 4px;
}
.dictastt-settings-card-title {
    font-size: 12px;
    font-weight: bold;
    color: alpha(@theme_fg_color, 0.72);
    margin-bottom: 4px;
    margin-left: 2px;
}
.dictastt-settings-card {
    background-color: alpha(@theme_base_color, 0.65);
    border: 1px solid alpha(@theme_fg_color, 0.12);
    border-radius: 10px;
    padding: 12px 14px;
}
.dictastt-settings-row-title {
    font-weight: normal;
}
.dictastt-settings-subtitle {
    font-size: 11px;
    color: alpha(@theme_fg_color, 0.62);
}
.dictastt-settings-version {
    font-size: 11px;
    color: alpha(@theme_fg_color, 0.50);
    padding: 8px 12px;
}
"""

_css_loaded_screens = set()


def _ensure_settings_css(Gtk, widget):
    screen = widget.get_screen()
    if screen is None:
        return
    key = id(screen)
    if key in _css_loaded_screens:
        return
    try:
        provider = Gtk.CssProvider()
        provider.load_from_data(_SETTINGS_CSS)
        Gtk.StyleContext.add_provider_for_screen(
            screen, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
        )
        _css_loaded_screens.add(key)
    except Exception:
        pass


def _ignore_scroll(widget, _event):
    """Evita que la rueda cambie valores en combos/contadores y la deja subir al ScrollWindow."""
    try:
        widget.stop_emission_by_name("scroll-event")
    except Exception:
        pass
    return False


def _disable_scroll(widget):
    widget.connect("scroll-event", _ignore_scroll)
    child = widget.get_child() if hasattr(widget, "get_child") else None
    if child is not None:
        child.connect("scroll-event", _ignore_scroll)
    return widget


def _set_status_label(lbl, text):
    lbl.set_text(text)
    lbl.set_visible(bool(text))


def _set_combo_options(combo, options, current_text):
    """Repuebla un ComboBoxText editable manteniendo el texto actual."""
    combo.remove_all()
    for opt in options:
        combo.append_text(opt)
    entry = combo.get_child()
    if entry is not None:
        entry.set_text(current_text)


def _combo_entry_text(combo):
    entry = combo.get_child()
    if entry is not None:
        return entry.get_text().strip()
    return (combo.get_active_text() or "").strip()


def _label_block(Gtk, title, subtitle=""):
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
    box.set_valign(Gtk.Align.CENTER)
    lbl_t = Gtk.Label(label=title, xalign=0)
    lbl_t.set_line_wrap(True)
    lbl_t.get_style_context().add_class("dictastt-settings-row-title")
    box.pack_start(lbl_t, False, False, 0)
    if subtitle:
        lbl_s = Gtk.Label(label=subtitle, xalign=0)
        lbl_s.set_line_wrap(True)
        lbl_s.get_style_context().add_class("dictastt-settings-subtitle")
        box.pack_start(lbl_s, False, False, 0)
    return box


def _make_page(Gtk, stack, page_id, title):
    """Crea una página scrollable dentro del Gtk.Stack con título y helper de tarjetas."""
    scrolled = Gtk.ScrolledWindow()
    scrolled.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
    scrolled.set_hexpand(True)
    scrolled.set_vexpand(True)

    outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
    outer.set_margin_top(16)
    outer.set_margin_bottom(18)
    outer.set_margin_start(20)
    outer.set_margin_end(20)

    heading = Gtk.Label(label=title, xalign=0)
    heading.get_style_context().add_class("dictastt-settings-page-title")
    outer.pack_start(heading, False, False, 0)

    scrolled.add(outer)
    stack.add_titled(scrolled, page_id, title)

    def add_card(card_title=""):
        wrapper = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        if card_title:
            lbl = Gtk.Label(label=card_title, xalign=0)
            lbl.get_style_context().add_class("dictastt-settings-card-title")
            wrapper.pack_start(lbl, False, False, 0)
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        card.get_style_context().add_class("dictastt-settings-card")
        wrapper.pack_start(card, False, False, 0)
        outer.pack_start(wrapper, False, False, 0)

        def _row(title_text, control, subtitle="", expand_control=False):
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=14)
            row.set_valign(Gtk.Align.CENTER)
            row.pack_start(_label_block(Gtk, title_text, subtitle), True, True, 0)
            control.set_valign(Gtk.Align.CENTER)
            row.pack_end(control, expand_control, expand_control, 0)
            card.pack_start(row, False, False, 0)
            return row, control

        def add_switch(title_text, active, subtitle=""):
            sw = Gtk.Switch()
            sw.set_active(bool(active))
            return _row(title_text, sw, subtitle)

        def add_combo(title_text, options, current, subtitle=""):
            c = Gtk.ComboBoxText()
            c.set_size_request(240, -1)
            ids = []
            for opt in options:
                if isinstance(opt, tuple):
                    opt_id, opt_label = opt
                else:
                    opt_id, opt_label = opt, opt
                c.append(opt_id, opt_label)
                ids.append(opt_id)
            if current in ids:
                c.set_active_id(current)
            else:
                c.set_active(0)
            _disable_scroll(c)
            return _row(title_text, c, subtitle)

        def add_combo_entry(title_text, options, current, subtitle=""):
            c = Gtk.ComboBoxText.new_with_entry()
            c.set_size_request(255, -1)
            _set_combo_options(c, options, current or "")
            _disable_scroll(c)
            return _row(title_text, c, subtitle)

        def add_entry(title_text, value="", secret=False, placeholder="", subtitle=""):
            e = Gtk.Entry()
            e.set_size_request(255, -1)
            if value:
                e.set_text(value)
            if placeholder:
                e.set_placeholder_text(placeholder)
            if secret:
                e.set_visibility(False)
                e.set_input_purpose(Gtk.InputPurpose.PASSWORD)
                e.set_icon_from_icon_name(Gtk.EntryIconPosition.SECONDARY, "view-reveal-symbolic")
                e.set_icon_tooltip_text(
                    Gtk.EntryIconPosition.SECONDARY, i18n.t("settings.key.toggle_visibility")
                )

                def toggle_eye(entry, *_a):
                    entry.set_visibility(not entry.get_visibility())

                e.connect("icon-press", toggle_eye)
            return _row(title_text, e, subtitle)

        def add_spin(title_text, value, lower, upper, step, digits=0, subtitle=""):
            try:
                num = float(str(value).replace(",", ".").strip())
            except (TypeError, ValueError):
                num = float(lower)
            num = min(float(upper), max(float(lower), num))
            adj = Gtk.Adjustment(value=num, lower=float(lower), upper=float(upper),
                                 step_increment=float(step), page_increment=float(step) * 5)
            sp = Gtk.SpinButton(adjustment=adj, climb_rate=float(step), digits=int(digits))
            sp.set_numeric(True)
            sp.set_size_request(110, -1)
            _disable_scroll(sp)
            return _row(title_text, sp, subtitle)

        def add_widget(widget):
            card.pack_start(widget, False, False, 0)
            return widget

        return {
            "wrapper": wrapper,
            "card": card,
            "add_switch": add_switch,
            "add_combo": add_combo,
            "add_combo_entry": add_combo_entry,
            "add_entry": add_entry,
            "add_spin": add_spin,
            "add_widget": add_widget,
        }

    return {"scrolled": scrolled, "outer": outer, "add_card": add_card}


def open_settings_dialog(app, Gtk, GLib):
    """Abre el diálogo de configuración con barra lateral y aplica los cambios al guardar."""
    existing = getattr(app, "_settings_dialog", None)
    if existing is not None:
        existing.present()
        return False

    dialog = Gtk.Dialog(title=i18n.t("settings.title"), transient_for=app.win, modal=False)
    app._settings_dialog = dialog
    app._register_dialog(dialog)
    dialog.add_button(i18n.t("settings.cancel"), Gtk.ResponseType.CANCEL)
    save_btn = dialog.add_button(i18n.t("settings.save"), Gtk.ResponseType.OK)
    save_btn.get_style_context().add_class("suggested-action")
    dialog.set_default_response(Gtk.ResponseType.OK)
    dialog.set_default_size(760, 560)
    _ensure_settings_css(Gtk, dialog)

    area = dialog.get_content_area()
    for side in ("top", "bottom", "start", "end"):
        getattr(area, f"set_margin_{side}")(0)
    area.set_spacing(0)

    shell = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=0)
    shell.set_vexpand(True)
    shell.set_hexpand(True)
    area.pack_start(shell, True, True, 0)

    stack = Gtk.Stack()
    stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
    stack.set_transition_duration(140)
    stack.set_hexpand(True)
    stack.set_vexpand(True)

    sidebar_col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
    sidebar_col.set_size_request(185, -1)
    sidebar_col.get_style_context().add_class("dictastt-settings-sidebar")

    sidebar = Gtk.StackSidebar()
    sidebar.set_stack(stack)
    sidebar.set_vexpand(True)
    sidebar_col.pack_start(sidebar, True, True, 6)

    footer = Gtk.Label(label=i18n.t("settings.version_footer", version=__version__), xalign=0)
    footer.get_style_context().add_class("dictastt-settings-version")
    sidebar_col.pack_end(footer, False, False, 0)

    shell.pack_start(sidebar_col, False, False, 0)
    shell.pack_start(stack, True, True, 0)

    closed = {"value": False}
    agents_timer = {"id": 0}

    has_or = bool(app.keys.get("OPENROUTER_API_KEY"))
    has_ha = bool(app.keys.get("HA_TOKEN"))
    catalog = load_cached_openrouter_models()
    catalog_state = {"tts_voices": dict(catalog.get("tts_voices") or {})}

    # ── Página 1: General ──────────────────────────────────────────────
    page_gen = _make_page(Gtk, stack, "general", i18n.t("settings.tab.general"))

    card_beh = page_gen["add_card"](i18n.t("settings.card.behavior"))
    _r, c_action = card_beh["add_combo"](
        i18n.t("settings.action"),
        [
            ("answer", i18n.t("mode.answer.label")),
            ("transcribe", i18n.t("mode.transcribe.label")),
            ("homeassistant", i18n.t("mode.homeassistant.label")),
        ],
        config.mode(app.cfg),
    )
    _r, e_lang = card_beh["add_entry"](
        i18n.t("settings.dictation_language"),
        app.cfg.get("language", ""),
        placeholder=i18n.t("settings.dictation_language.placeholder"),
    )
    ui_lang_options = [("auto", i18n.t("settings.ui_language.auto"))]
    for code in i18n.available_languages():
        ui_lang_options.append((code, i18n.t(f"settings.ui_language.{code}", default=code)))
    _r, c_ui_lang = card_beh["add_combo"](
        i18n.t("settings.ui_language"),
        ui_lang_options,
        app.cfg.get("ui_language", "auto"),
    )
    _r, sw_polish = card_beh["add_switch"](
        i18n.t("settings.polish"),
        app.cfg.get("polish", False),
        i18n.t("settings.polish.tip"),
    )
    _r, sw_ha_enabled = card_beh["add_switch"](
        i18n.t("settings.ha_enabled"),
        config.ha_enabled(app.cfg),
        i18n.t("settings.ha_enabled.tip"),
    )

    card_txt = page_gen["add_card"](i18n.t("settings.card.text_insert"))
    _r, sw_paste = card_txt["add_switch"](
        i18n.t("settings.auto_paste"),
        app.cfg.get("auto_paste", False),
        i18n.t("settings.auto_paste.tip"),
    )
    row_insert, c_insert = card_txt["add_combo"](
        i18n.t("settings.insert_method"),
        [
            ("clipboard", i18n.t("settings.insert_method.clipboard")),
            ("type", i18n.t("settings.insert_method.type")),
        ],
        app.cfg.get("insert_method", "clipboard"),
        i18n.t("settings.insert_method.tip"),
    )
    dicc_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
    dicc_label_box = _label_block(
        Gtk,
        i18n.t("settings.dictionary").rstrip("…."),
        i18n.t("settings.dictionary.count", count=len(app.cfg.get("replacements") or [])),
    )
    lbl_dicc = dicc_label_box.get_children()[-1]
    dicc_row.pack_start(dicc_label_box, True, True, 0)
    btn_dicc = Gtk.Button(label=i18n.t("settings.dictionary"))
    btn_dicc.set_valign(Gtk.Align.CENTER)
    btn_dicc.set_tooltip_text(i18n.t("settings.dictionary.tip"))
    dicc_row.pack_end(btn_dicc, False, False, 0)
    card_txt["add_widget"](dicc_row)

    def on_dicc(*_a):
        app._edit_replacements(lbl_dicc)
        return False

    btn_dicc.connect("clicked", on_dicc)

    card_priv = page_gen["add_card"](i18n.t("settings.card.privacy"))
    _r, sw_history = card_priv["add_switch"](
        i18n.t("settings.keep_history"),
        app.cfg.get("keep_history", True),
        i18n.t("settings.keep_history.tip"),
    )
    _r, sw_keep = card_priv["add_switch"](
        i18n.t("settings.keep_recording"),
        app.cfg.get("keep_recording", False),
        i18n.t("settings.keep_recording.tip"),
    )

    # ── Página 2: Audio y grabación ────────────────────────────────────
    page_audio = _make_page(Gtk, stack, "audio", i18n.t("settings.tab.audio"))

    card_mic = page_audio["add_card"](i18n.t("settings.card.mic"))
    current_source = (app.cfg.get("audio_source") or "").strip()
    source_options = [("", i18n.t("settings.audio_source.default"))] + list_audio_sources()
    if current_source and current_source not in {opt[0] for opt in source_options}:
        source_options.append((current_source, current_source))
    _r, c_audio_source = card_mic["add_combo"](
        i18n.t("settings.audio_source"),
        source_options,
        current_source,
    )
    _r, sp_max_rec = card_mic["add_spin"](
        i18n.t("settings.max_record_seconds"),
        app.cfg.get("max_record_seconds", config.DEFAULTS["max_record_seconds"]),
        5, 600, 5, digits=0,
    )

    card_vad = page_audio["add_card"](i18n.t("settings.section.vad"))
    _r, sw_vad = card_vad["add_switch"](
        i18n.t("settings.vad_stop"),
        app.cfg.get("vad_stop", False),
        i18n.t("settings.vad_stop.tip"),
    )
    row_vad_silence, sp_silencio = card_vad["add_spin"](
        i18n.t("settings.vad_silence_s"),
        app.cfg.get("vad_silence_s", config.DEFAULTS["vad_silence_s"]),
        0.2, 10.0, 0.1, digits=1,
    )
    row_vad_wait, sp_espera = card_vad["add_spin"](
        i18n.t("settings.vad_initial_wait_s"),
        app.cfg.get("vad_initial_wait_s", config.DEFAULTS["vad_initial_wait_s"]),
        1.0, 60.0, 1.0, digits=1,
    )

    card_ptt = page_audio["add_card"](i18n.t("settings.section.ptt"))
    _r, sw_ptt = card_ptt["add_switch"](
        i18n.t("settings.ptt_enabled"),
        app.cfg.get("ptt_enabled", False),
        i18n.t("settings.ptt_enabled.tip"),
    )
    row_ptt_key, c_ptt = card_ptt["add_combo"](
        i18n.t("settings.ptt_key"),
        list(PTT_KEYS),
        app.cfg.get("ptt_key", "Scroll_Lock"),
        i18n.t("settings.ptt_key.tip"),
    )

    # ── Página 3: Transcripción y voz ──────────────────────────────────
    page_speech = _make_page(Gtk, stack, "speech", i18n.t("settings.tab.speech"))

    card_stt = page_speech["add_card"](i18n.t("settings.card.stt"))
    _r, c_stt = card_stt["add_combo"](
        i18n.t("settings.stt_backend"),
        [
            ("local", i18n.t("settings.stt_backend.local")),
            ("openrouter", i18n.t("settings.stt_backend.openrouter")),
        ],
        app.cfg.get("stt_backend", "local"),
    )
    row_whisper, c_whisper = card_stt["add_combo"](
        i18n.t("settings.whisper_model"),
        ["tiny", "base", "small", "medium", "large-v3-turbo"],
        app.cfg.get("whisper_model", "small"),
    )
    cuda_info = probe_whisper_cuda()
    if cuda_info.get("available"):
        whisper_device_status = i18n.t(
            "settings.whisper_device.status.ready",
            compute=cuda_info.get("compute_type") or "float16",
        )
    elif int(cuda_info.get("gpu_count") or 0) > 0:
        whisper_device_status = i18n.t(
            "settings.whisper_device.status.missing",
            missing=", ".join(cuda_info.get("missing") or ("cuDNN 9",)),
        )
    else:
        whisper_device_status = i18n.t("settings.whisper_device.status.cpu_only")
    row_whisper_device, c_whisper_device = card_stt["add_combo"](
        i18n.t("settings.whisper_device"),
        [
            ("auto", i18n.t("settings.whisper_device.auto")),
            ("cpu", i18n.t("settings.whisper_device.cpu")),
            ("cuda", i18n.t("settings.whisper_device.cuda")),
        ],
        config.whisper_device(app.cfg),
        whisper_device_status,
    )
    whisper_device_tip = i18n.t("settings.whisper_device.tip")
    row_whisper_device.set_tooltip_text(whisper_device_tip)
    c_whisper_device.set_tooltip_text(whisper_device_tip)
    row_whisper_cache, c_whisper_cache = card_stt["add_combo"](
        i18n.t("settings.whisper_cache_mode"),
        [
            ("keep", i18n.t("settings.whisper_cache.keep")),
            ("idle", i18n.t("settings.whisper_cache.idle")),
            ("unload", i18n.t("settings.whisper_cache.unload")),
        ],
        app.cfg.get("whisper_cache_mode", "keep"),
        i18n.t("settings.whisper_cache_mode.tip"),
    )
    row_whisper_idle, sp_whisper_idle = card_stt["add_spin"](
        i18n.t("settings.whisper_idle_minutes"),
        app.cfg.get("whisper_idle_minutes", config.DEFAULTS["whisper_idle_minutes"]),
        1, 120, 1, digits=0,
    )
    row_or_stt, c_or_stt = card_stt["add_combo_entry"](
        i18n.t("settings.openrouter_stt_model"),
        catalog["stt"],
        app.cfg.get("openrouter_stt_model", config.DEFAULTS["openrouter_stt_model"]),
    )

    card_tts = page_speech["add_card"](i18n.t("settings.card.tts"))
    _r, c_tts = card_tts["add_combo"](
        i18n.t("settings.tts_backend"),
        [
            ("off", i18n.t("settings.tts_backend.off")),
            ("espeak", i18n.t("settings.tts_backend.espeak")),
            ("piper", i18n.t("settings.tts_backend.piper")),
            ("openrouter", i18n.t("settings.tts_backend.openrouter")),
        ],
        app.cfg.get("tts_backend", "off"),
    )
    current_tts_model = app.cfg.get("openrouter_tts_model", config.DEFAULTS["openrouter_tts_model"])
    row_or_tts, c_or_tts = card_tts["add_combo_entry"](
        i18n.t("settings.openrouter_tts_model"),
        catalog["tts"],
        current_tts_model,
    )
    current_tts_voice = app.cfg.get("tts_voice_openrouter", config.DEFAULTS["tts_voice_openrouter"])
    row_or_tts_voice, c_or_tts_voice = card_tts["add_combo_entry"](
        i18n.t("settings.openrouter_tts_voice"),
        voices_for_tts_model(current_tts_model, catalog_state["tts_voices"]),
        current_tts_voice,
        i18n.t("settings.openrouter_tts_voice.placeholder"),
    )
    voice_guard = {"updating": False}

    def _sync_tts_voices(auto_pick=True):
        if voice_guard["updating"]:
            return
        voice_guard["updating"] = True
        try:
            model_id = _combo_entry_text(c_or_tts)
            voices = voices_for_tts_model(model_id, catalog_state["tts_voices"])
            cur_voice = _combo_entry_text(c_or_tts_voice)
            if auto_pick and voices and (not cur_voice or cur_voice not in voices):
                cur_voice = voices[0]
            _set_combo_options(c_or_tts_voice, voices, cur_voice)
        finally:
            voice_guard["updating"] = False

    c_or_tts.connect("changed", lambda *_a: _sync_tts_voices(auto_pick=True))

    # ── Página 4: IA y búsqueda ────────────────────────────────────────
    page_ai = _make_page(Gtk, stack, "ai", i18n.t("settings.tab.ai"))

    card_or = page_ai["add_card"](i18n.t("settings.card.openrouter"))
    _r, e_or = card_or["add_entry"](
        i18n.t("settings.openrouter_key"),
        secret=True,
        placeholder=i18n.t(
            "settings.key.placeholder_saved_f" if has_or else "settings.key.placeholder_empty_f"
        ),
    )
    or_actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
    btn_probe = Gtk.Button(label=i18n.t("settings.probe"))
    btn_probe.set_tooltip_text(i18n.t("settings.probe.tip"))
    or_actions.pack_start(btn_probe, False, False, 0)
    btn_refresh_models = Gtk.Button(label=i18n.t("settings.models_refresh"))
    btn_refresh_models.set_tooltip_text(i18n.t("settings.models_refresh.tip"))
    or_actions.pack_start(btn_refresh_models, False, False, 0)
    card_or["add_widget"](or_actions)

    lbl_probe = Gtk.Label(label="", xalign=0)
    lbl_probe.set_line_wrap(True)
    lbl_probe.set_selectable(True)
    lbl_probe.set_no_show_all(True)
    lbl_probe.hide()
    lbl_probe.get_style_context().add_class("dictastt-settings-subtitle")
    card_or["add_widget"](lbl_probe)

    lbl_models_status = Gtk.Label(label="", xalign=0)
    lbl_models_status.set_line_wrap(True)
    lbl_models_status.set_no_show_all(True)
    lbl_models_status.hide()
    lbl_models_status.get_style_context().add_class("dictastt-settings-subtitle")
    card_or["add_widget"](lbl_models_status)

    note = Gtk.Label(label=i18n.t("settings.keys_note"), xalign=0)
    note.set_line_wrap(True)
    note.get_style_context().add_class("dictastt-settings-subtitle")
    card_or["add_widget"](note)

    card_llm = page_ai["add_card"](i18n.t("settings.card.llm"))
    _r, c_or_llm = card_llm["add_combo_entry"](
        i18n.t("settings.llm_model"),
        catalog["llm"],
        config.model_for(app.cfg),
    )
    _r, sp_context_turns = card_llm["add_spin"](
        i18n.t("settings.context_turns"),
        app.cfg.get("context_turns", config.DEFAULTS["context_turns"]),
        0, 200, 1, digits=0,
        subtitle=i18n.t("settings.context_turns.tip"),
    )
    lbl_prompt = Gtk.Label(label=i18n.t("settings.system_prompt"), xalign=0)
    lbl_prompt.get_style_context().add_class("dictastt-settings-row-title")
    card_llm["add_widget"](lbl_prompt)

    sw_prompt = Gtk.ScrolledWindow()
    sw_prompt.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
    sw_prompt.set_size_request(-1, 78)
    sw_prompt.set_shadow_type(Gtk.ShadowType.IN)
    tv_system_prompt = Gtk.TextView()
    tv_system_prompt.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
    tv_system_prompt.set_left_margin(6)
    tv_system_prompt.set_right_margin(6)
    tv_system_prompt.set_top_margin(4)
    tv_system_prompt.set_bottom_margin(4)
    tv_system_prompt.get_buffer().set_text(app.cfg.get("system_prompt", config.DEFAULTS["system_prompt"]))
    sw_prompt.add(tv_system_prompt)
    card_llm["add_widget"](sw_prompt)

    card_web = page_ai["add_card"](i18n.t("settings.section.web"))
    _r, c_web_backend = card_web["add_combo"](
        i18n.t("settings.web_backend"),
        [
            ("openrouter", i18n.t("settings.web_backend.openrouter")),
            ("searxng", i18n.t("settings.web_backend.searxng")),
        ],
        app.cfg.get("web_search_backend", "openrouter"),
    )
    _r, sp_web_results = card_web["add_spin"](
        i18n.t("settings.web_results"),
        app.cfg.get("web_search_results", config.DEFAULTS["web_search_results"]),
        1, 20, 1, digits=0,
    )
    row_searxng_url, e_searxng_url = card_web["add_entry"](
        i18n.t("settings.searxng_url"),
        app.cfg.get("searxng_url", ""),
        placeholder=i18n.t("settings.searxng_url.placeholder"),
    )
    row_searxng_test = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
    btn_test_searxng = Gtk.Button(label=i18n.t("settings.searxng_test"))
    row_searxng_test.pack_start(btn_test_searxng, False, False, 0)
    lbl_searxng_test = Gtk.Label(label="", xalign=0)
    lbl_searxng_test.set_line_wrap(True)
    lbl_searxng_test.set_selectable(True)
    lbl_searxng_test.set_no_show_all(True)
    lbl_searxng_test.hide()
    lbl_searxng_test.get_style_context().add_class("dictastt-settings-subtitle")
    row_searxng_test.pack_start(lbl_searxng_test, True, True, 0)
    card_web["add_widget"](row_searxng_test)

    # ── Página 5: Escritorio y HUD ─────────────────────────────────────
    page_desk = _make_page(Gtk, stack, "desktop", i18n.t("settings.tab.desktop_hud"))

    card_hud = page_desk["add_card"](i18n.t("settings.card.hud"))
    _r, c_hud_mode = card_hud["add_combo"](
        i18n.t("settings.hud_mode"),
        [
            ("active", i18n.t("settings.hud_mode.active")),
            ("always", i18n.t("settings.hud_mode.always")),
            ("never", i18n.t("settings.hud_mode.never")),
        ],
        config.hud_mode(app.cfg),
        i18n.t("settings.hud_mode.tip"),
    )
    row_hud_hide_fs, sw_hud_hide_fs = card_hud["add_switch"](
        i18n.t("settings.hud_hide_fullscreen"),
        app.cfg.get("hud_hide_fullscreen", True),
        i18n.t("settings.hud_hide_fullscreen.tip"),
    )
    row_hud_pos, c_hud_pos = card_hud["add_combo"](
        i18n.t("settings.hud_position"),
        [(p, i18n.t(f"settings.hud_position.{p}")) for p in HUD_POSITIONS],
        app.cfg.get("hud_position", "bottom-center"),
    )

    card_win = page_desk["add_card"](i18n.t("settings.card.window_tray"))
    _r, sw_start_min = card_win["add_switch"](
        i18n.t("settings.start_minimized"),
        app.cfg.get("start_minimized", False),
        i18n.t("settings.start_minimized.tip"),
    )
    _r, c_tray_dblclick = card_win["add_combo"](
        i18n.t("settings.tray_double_click"),
        [(a, i18n.t(f"settings.tray_double_click.{a}")) for a in config.TRAY_DOUBLE_CLICK_ACTIONS],
        config.tray_double_click_action(app.cfg),
        i18n.t("settings.tray_double_click.tip"),
    )
    _r, c_close_action = card_win["add_combo"](
        i18n.t("settings.close_action"),
        [(a, i18n.t(f"settings.close_action.{a}")) for a in config.CLOSE_ACTIONS],
        config.close_action(app.cfg),
        i18n.t("settings.close_action.tip"),
    )
    _r, sw_min_to_tray = card_win["add_switch"](
        i18n.t("settings.minimize_to_tray"),
        config.minimize_to_tray(app.cfg),
        i18n.t("settings.minimize_to_tray.tip"),
    )
    card_alerts = page_desk["add_card"](i18n.t("settings.card.alerts"))
    _r, sw_sound = card_alerts["add_switch"](
        i18n.t("settings.feedback_sound"),
        app.cfg.get("feedback_sound", True),
        i18n.t("settings.feedback_sound.tip"),
    )
    _r, sw_notify = card_alerts["add_switch"](
        i18n.t("settings.feedback_notify"),
        app.cfg.get("feedback_notify", True),
        i18n.t("settings.feedback_notify.tip"),
    )

    # ── Página 6: Home Assistant ───────────────────────────────────────
    page_ha = _make_page(Gtk, stack, "homeassistant", i18n.t("settings.tab.homeassistant"))

    card_ha_conn = page_ha["add_card"](i18n.t("settings.card.ha_conn"))
    _r, e_ha_url = card_ha_conn["add_entry"](
        i18n.t("settings.ha_url"),
        app.cfg.get("ha_url", ""),
        placeholder=i18n.t("settings.ha_url.placeholder"),
    )
    _r, e_ha_token = card_ha_conn["add_entry"](
        i18n.t("settings.ha_token"),
        secret=True,
        placeholder=i18n.t(
            "settings.key.placeholder_saved_m" if has_ha else "settings.key.placeholder_empty_m"
        ),
    )

    card_ha_agent = page_ha["add_card"](i18n.t("settings.card.ha_agent"))
    c_ha_agent = Gtk.ComboBoxText()
    c_ha_agent.set_hexpand(True)
    c_ha_agent.append("", i18n.t("settings.ha_agent.default"))
    agente_guardado = (app.cfg.get("ha_agent") or "").strip()
    if agente_guardado:
        c_ha_agent.append(agente_guardado, agente_guardado)
    c_ha_agent.set_active_id(agente_guardado)
    _disable_scroll(c_ha_agent)
    card_ha_agent["add_widget"](c_ha_agent)

    agents_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
    btn_agents = Gtk.Button(label=i18n.t("settings.ha_find_agents"))
    btn_agents.set_tooltip_text(i18n.t("settings.ha_find_agents.tip"))
    agents_row.pack_start(btn_agents, False, False, 0)
    lbl_agents = Gtk.Label(label="", xalign=0)
    lbl_agents.set_line_wrap(True)
    lbl_agents.set_no_show_all(True)
    lbl_agents.hide()
    lbl_agents.get_style_context().add_class("dictastt-settings-subtitle")
    agents_row.pack_start(lbl_agents, True, True, 0)
    card_ha_agent["add_widget"](agents_row)

    card_ha_test = page_ha["add_card"](i18n.t("settings.card.ha_test"))
    ha_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
    e_ha_test = Gtk.Entry()
    e_ha_test.set_text(i18n.t("settings.ha_test.default"))
    e_ha_test.set_hexpand(True)
    e_ha_test.set_tooltip_text(i18n.t("settings.ha_test.placeholder"))
    btn_ha = Gtk.Button(label=i18n.t("settings.ha_test.button"))
    btn_ha.set_tooltip_text(i18n.t("settings.ha_test.tip"))
    ha_row.pack_start(e_ha_test, True, True, 0)
    ha_row.pack_start(btn_ha, False, False, 0)
    card_ha_test["add_widget"](ha_row)

    lbl_ha_test = Gtk.Label(label="", xalign=0)
    lbl_ha_test.set_line_wrap(True)
    lbl_ha_test.set_selectable(True)
    lbl_ha_test.set_no_show_all(True)
    lbl_ha_test.hide()
    lbl_ha_test.get_style_context().add_class("dictastt-settings-subtitle")
    card_ha_test["add_widget"](lbl_ha_test)

    # ── Visibilidad progresiva (solo lo relevante) ─────────────────────
    action_guard = {"ha_on": None}

    def _sync_action_combo(ha_on):
        if action_guard["ha_on"] == ha_on:
            return
        cur_action = c_action.get_active_id() or config.mode(app.cfg)
        if not ha_on and cur_action == "homeassistant":
            cur_action = "answer"
        c_action.remove_all()
        opts = [
            ("answer", i18n.t("mode.answer.label")),
            ("transcribe", i18n.t("mode.transcribe.label")),
        ]
        if ha_on:
            opts.append(("homeassistant", i18n.t("mode.homeassistant.label")))
        for opt_id, opt_label in opts:
            c_action.append(opt_id, opt_label)
        c_action.set_active_id(cur_action)
        action_guard["ha_on"] = ha_on

    def _update_visibility(*_a):
        ha_on = sw_ha_enabled.get_active()
        _sync_action_combo(ha_on)
        page_ha["scrolled"].set_visible(ha_on)
        if not ha_on and stack.get_visible_child() == page_ha["scrolled"]:
            stack.set_visible_child_name("general")

        row_insert.set_visible(sw_paste.get_active())

        vad_on = sw_vad.get_active()
        row_vad_silence.set_visible(vad_on)
        row_vad_wait.set_visible(vad_on)

        row_ptt_key.set_visible(sw_ptt.get_active())

        stt_id = c_stt.get_active_id() or "local"
        is_local = stt_id == "local"
        row_whisper.set_visible(is_local)
        row_whisper_device.set_visible(is_local)
        row_whisper_cache.set_visible(is_local)
        row_whisper_idle.set_visible(is_local and (c_whisper_cache.get_active_id() == "idle"))
        row_or_stt.set_visible(stt_id == "openrouter")

        tts_id = c_tts.get_active_id() or "off"
        row_or_tts.set_visible(tts_id == "openrouter")
        row_or_tts_voice.set_visible(tts_id == "openrouter")

        web_id = c_web_backend.get_active_id() or "openrouter"
        row_searxng_url.set_visible(web_id == "searxng")
        row_searxng_test.set_visible(web_id == "searxng")

        hud_m = c_hud_mode.get_active_id() or "active"
        row_hud_hide_fs.set_visible(hud_m == "always")
        row_hud_pos.set_visible(hud_m != "never")

    for sw in (sw_ha_enabled, sw_paste, sw_vad, sw_ptt):
        sw.connect("notify::active", _update_visibility)
    for combo in (c_stt, c_whisper_cache, c_tts, c_web_backend, c_hud_mode):
        combo.connect("changed", _update_visibility)

    # ── Acciones asíncronas (protegidas contra widgets destruidos) ─────
    def _typed_keys():
        ks = dict(app.keys)
        v = e_or.get_text().strip()
        if v:
            ks["OPENROUTER_API_KEY"] = v
        v = e_ha_token.get_text().strip()
        if v:
            ks["HA_TOKEN"] = v
        return ks

    def on_refresh_models(*_a):
        if closed["value"]:
            return False
        btn_refresh_models.set_sensitive(False)
        _set_status_label(lbl_models_status, i18n.t("settings.models_loading"))
        ks = _typed_keys()

        def aplicar(data):
            if closed["value"]:
                return False
            catalog_state["tts_voices"] = dict(data.get("tts_voices") or {})
            _set_combo_options(c_or_llm, data["llm"], _combo_entry_text(c_or_llm))
            _set_combo_options(c_or_stt, data["stt"], _combo_entry_text(c_or_stt))
            voice_guard["updating"] = True
            try:
                _set_combo_options(c_or_tts, data["tts"], _combo_entry_text(c_or_tts))
            finally:
                voice_guard["updating"] = False
            _sync_tts_voices(auto_pick=False)
            _set_status_label(
                lbl_models_status,
                i18n.t(
                    "settings.models_loaded",
                    llm=len(data["llm"]),
                    stt=len(data["stt"]),
                    tts=len(data["tts"]),
                ),
            )
            btn_refresh_models.set_sensitive(True)
            return False

        def fallo(msg):
            if closed["value"]:
                return False
            _set_status_label(lbl_models_status, msg)
            btn_refresh_models.set_sensitive(True)
            return False

        def worker():
            try:
                data = fetch_openrouter_models(ks, force=True)
            except Exception as e:
                GLib.idle_add(fallo, i18n.t("settings.models_error", error=e))
                return
            GLib.idle_add(aplicar, data)

        threading.Thread(target=worker, daemon=True).start()
        return False

    btn_refresh_models.connect("clicked", on_refresh_models)

    def on_test_ha(*_a):
        """Manda una frase de prueba a Home Assistant sin guardar nada."""
        frase = e_ha_test.get_text().strip()
        if not frase or closed["value"]:
            return False
        btn_ha.set_sensitive(False)
        _set_status_label(lbl_ha_test, i18n.t("settings.ha_test.sending"))
        ks = _typed_keys()
        test_cfg = dict(
            app.cfg,
            action="homeassistant",
            ha_url=e_ha_url.get_text().strip() or app.cfg.get("ha_url", ""),
            ha_agent=c_ha_agent.get_active_id() or "",
        )

        def done(t):
            if closed["value"]:
                return False
            _set_status_label(lbl_ha_test, t)
            btn_ha.set_sensitive(True)
            return False

        def worker():
            try:
                dicho, tipo = ha_say(frase, test_cfg, ks)
                GLib.idle_add(done, f"🏠 {dicho}" + (f"  [{tipo}]" if tipo else ""))
            except Exception as e:
                GLib.idle_add(done, f"🏠 error: {e}")

        threading.Thread(target=worker, daemon=True).start()
        return False

    btn_ha.connect("clicked", on_test_ha)

    def on_agents(*_a):
        """Rellena el desplegable con los agentes de conversación de HA."""
        if closed["value"]:
            return False
        ks = _typed_keys()
        test_cfg = dict(app.cfg, ha_url=e_ha_url.get_text().strip() or app.cfg.get("ha_url", ""))
        actual = c_ha_agent.get_active_id() or ""
        btn_agents.set_sensitive(False)
        _set_status_label(lbl_agents, i18n.t("settings.ha_agents.loading"))

        def aplicar(pares):
            if closed["value"]:
                return False
            modelo = c_ha_agent.get_model()
            it = modelo.get_iter_first()
            existentes = set()
            while it is not None:
                existentes.add(modelo.get_value(it, 0))
                it = modelo.iter_next(it)
            for eid, nombre in pares:
                if eid not in existentes:
                    c_ha_agent.append(eid, f"{nombre} — {eid}")
            if actual:
                c_ha_agent.set_active_id(actual)
            _set_status_label(lbl_agents, i18n.t("settings.ha_agents.found", count=len(pares)))
            btn_agents.set_sensitive(True)
            return False

        def fallo(msg):
            if closed["value"]:
                return False
            _set_status_label(lbl_agents, msg)
            btn_agents.set_sensitive(True)
            return False

        def worker():
            try:
                pares = ha_discover_agents(test_cfg, ks)
            except Exception as e:
                GLib.idle_add(fallo, i18n.t("settings.ha_agents.error", error=e))
                return
            GLib.idle_add(aplicar, pares)

        threading.Thread(target=worker, daemon=True).start()
        return False

    btn_agents.connect("clicked", on_agents)

    def on_agents_timer():
        agents_timer["id"] = 0
        if closed["value"]:
            return False
        on_agents()
        return False

    if (config.ha_enabled(app.cfg)
            and (app.cfg.get("ha_url") or "").strip()
            and app.keys.get("HA_TOKEN")):
        agents_timer["id"] = GLib.timeout_add(400, on_agents_timer)

    def on_probe(*_a):
        if closed["value"]:
            return False
        btn_probe.set_sensitive(False)
        _set_status_label(lbl_probe, i18n.t("settings.probe.running"))
        ks = _typed_keys()
        test_cfg = dict(app.cfg)
        test_cfg["stt_backend"] = c_stt.get_active_id()
        modelo = _combo_entry_text(c_or_llm) or config.DEFAULTS["openrouter_llm_model"]
        test_cfg["openrouter_llm_model"] = modelo
        stt_now, tts_now = c_stt.get_active_id(), c_tts.get_active_id()

        def done(text):
            if closed["value"]:
                return False
            _set_status_label(lbl_probe, text)
            btn_probe.set_sensitive(True)
            return False

        def worker():
            msgs = []
            if ks.get("OPENROUTER_API_KEY"):
                try:
                    ask_openrouter([{"role": "user", "content": "Responde solo: ok"}], test_cfg, ks)
                    msgs.append(f"OpenRouter ({modelo}): OK")
                except Exception as e:
                    msgs.append(f"OpenRouter ({modelo}): {e}")
            else:
                msgs.append(i18n.t("settings.probe.missing_key", provider="OpenRouter"))
            if not ks.get("OPENROUTER_API_KEY") and "openrouter" in (stt_now, tts_now):
                msgs.append(i18n.t("settings.probe.missing_or_stt_tts"))
            GLib.idle_add(done, " · ".join(msgs))

        threading.Thread(target=worker, daemon=True).start()
        return False

    btn_probe.connect("clicked", on_probe)

    def on_test_searxng(*_a):
        if closed["value"]:
            return False
        btn_test_searxng.set_sensitive(False)
        _set_status_label(lbl_searxng_test, i18n.t("settings.searxng_testing"))
        test_cfg = dict(app.cfg, searxng_url=e_searxng_url.get_text().strip())

        def done(text):
            if closed["value"]:
                return False
            _set_status_label(lbl_searxng_test, text)
            btn_test_searxng.set_sensitive(True)
            return False

        def worker():
            try:
                GLib.idle_add(done, f"🌐 {searxng_ping(test_cfg)}")
            except Exception as e:
                GLib.idle_add(done, f"🌐 error: {e}")

        threading.Thread(target=worker, daemon=True).start()
        return False

    btn_test_searxng.connect("clicked", on_test_searxng)

    def on_response(_dlg, resp):
        if closed["value"]:
            return
        closed["value"] = True
        if agents_timer["id"]:
            GLib.source_remove(agents_timer["id"])
            agents_timer["id"] = 0

        updates = {}
        new_cfg = None
        if resp == Gtk.ResponseType.OK and not getattr(app, "_quitting", False):
            v = e_or.get_text().strip()
            if v:
                updates["OPENROUTER_API_KEY"] = v
            v = e_ha_token.get_text().strip()
            if v:
                updates["HA_TOKEN"] = v
            ha_is_on = sw_ha_enabled.get_active()
            accion = c_action.get_active_id() or "answer"
            if not ha_is_on and accion == "homeassistant":
                accion = "answer"
            p_buf = tv_system_prompt.get_buffer()
            sys_prompt = p_buf.get_text(p_buf.get_start_iter(), p_buf.get_end_iter(), False).strip()
            hud_m = c_hud_mode.get_active_id() or "active"
            new_cfg = {
                "ui_language": c_ui_lang.get_active_id() or "auto",
                "language": e_lang.get_text().strip(),
                "audio_source": c_audio_source.get_active_id() or "",
                "max_record_seconds": max(5, int(sp_max_rec.get_value_as_int())),
                "action": accion,
                "answer_replies": accion == "answer",
                "ha_enabled": ha_is_on,
                "ha_url": e_ha_url.get_text().strip(),
                "ha_agent": c_ha_agent.get_active_id() or "",
                "stt_backend": c_stt.get_active_id() or "local",
                "whisper_model": c_whisper.get_active_id() or config.DEFAULTS["whisper_model"],
                "whisper_device": c_whisper_device.get_active_id() or config.DEFAULTS["whisper_device"],
                "whisper_cache_mode": c_whisper_cache.get_active_id() or "keep",
                "whisper_idle_minutes": max(1, int(sp_whisper_idle.get_value_as_int())),
                "openrouter_stt_model": _combo_entry_text(c_or_stt) or config.DEFAULTS["openrouter_stt_model"],
                "tts_backend": c_tts.get_active_id() or "off",
                "openrouter_tts_model": _combo_entry_text(c_or_tts) or config.DEFAULTS["openrouter_tts_model"],
                "tts_voice_openrouter": _combo_entry_text(c_or_tts_voice),
                "openrouter_llm_model": _combo_entry_text(c_or_llm) or config.DEFAULTS["openrouter_llm_model"],
                "context_turns": max(0, int(sp_context_turns.get_value_as_int())),
                "system_prompt": sys_prompt or config.DEFAULTS["system_prompt"],
                "web_search_backend": c_web_backend.get_active_id() or "openrouter",
                "searxng_url": e_searxng_url.get_text().strip(),
                "web_search_results": max(1, int(sp_web_results.get_value_as_int())),
                "feedback_sound": sw_sound.get_active(),
                "feedback_notify": sw_notify.get_active(),
                "hud_mode": hud_m,
                "hud_enabled": hud_m != "never",
                "hud_always_visible": hud_m == "always",
                "hud_hide_fullscreen": sw_hud_hide_fs.get_active(),
                "hud_position": c_hud_pos.get_active_id() or "bottom-center",
                "start_minimized": sw_start_min.get_active(),
                "tray_double_click_action": (
                    c_tray_dblclick.get_active_id() or config.DEFAULTS["tray_double_click_action"]
                ),
                "close_action": c_close_action.get_active_id() or config.DEFAULTS["close_action"],
                "minimize_to_tray": sw_min_to_tray.get_active(),
                "auto_paste": sw_paste.get_active(),
                "insert_method": c_insert.get_active_id() or "clipboard",
                "keep_history": sw_history.get_active(),
                "ptt_enabled": sw_ptt.get_active(),
                "ptt_key": c_ptt.get_active_id() or "Scroll_Lock",
                "vad_stop": sw_vad.get_active(),
                "vad_silence_s": round(float(sp_silencio.get_value()), 2),
                "vad_initial_wait_s": round(float(sp_espera.get_value()), 1),
                "polish": sw_polish.get_active(),
                "keep_recording": sw_keep.get_active(),
            }

        app._unregister_dialog(dialog)
        app._settings_dialog = None
        dialog.destroy()

        if new_cfg is None or getattr(app, "_quitting", False):
            return
        if updates:
            try:
                config.save_keys(updates)
                app.keys.update(updates)
            except Exception as e:
                app.status.set_text(i18n.t("settings.keys_save_error", error=e))
                return

        old_ptt = (bool(app.cfg.get("ptt_enabled", False)), app.cfg.get("ptt_key", "Scroll_Lock"))
        old_hud_mode = config.hud_mode(app.cfg)
        old_hud_pos = app.cfg.get("hud_position", "bottom-center")
        old_whisper_model = app.cfg.get("whisper_model", config.DEFAULTS["whisper_model"])
        old_whisper_device = config.whisper_device(app.cfg)
        old_ui_lang = app.cfg.get("ui_language", "auto")

        app.cfg.update(new_cfg)
        config.save_config(app.cfg)
        if (new_cfg["stt_backend"] != "local"
                or new_cfg["whisper_model"] != old_whisper_model
                or new_cfg["whisper_device"] != old_whisper_device
                or new_cfg["whisper_cache_mode"] == "unload"):
            unload_whisper_models()
        elif new_cfg["whisper_cache_mode"] == "idle":
            configure_whisper_idle_unload(new_cfg["whisper_idle_minutes"])
        else:
            configure_whisper_idle_unload(None)
        if new_cfg["ui_language"] != old_ui_lang:
            i18n.set_language(new_cfg["ui_language"])
        app._sync_modo()
        app._update_stt_indicator()
        app._apply_i18n()
        if (bool(new_cfg["ptt_enabled"]), new_cfg["ptt_key"]) != old_ptt:
            app._restart_ptt()
        want_preview = (
            hud_m == "active"
            and (old_hud_mode == "never" or new_cfg["hud_position"] != old_hud_pos)
        )
        app.hud.apply_config(preview=want_preview)
        app._sync_hud_tray()
        app._sync_tray_click_mode()

        app.status.set_text(i18n.t("settings.saved_keys" if updates else "settings.saved"))

    def on_delete_event(*_a):
        dialog.response(Gtk.ResponseType.CANCEL)
        return True

    dialog.connect("response", on_response)
    dialog.connect("delete-event", on_delete_event)
    dialog.show_all()
    _update_visibility()
    dialog.present()
    return False
