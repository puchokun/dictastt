"""Diálogo de Configuración de DictaSTT organizado en pestañas (Gtk.Notebook)."""

import threading

from . import __version__, config, i18n
from .audio import list_audio_sources
from .backends import (
    ask_openrouter,
    fetch_openrouter_models,
    ha_discover_agents,
    ha_ping,
    ha_say,
    load_cached_openrouter_models,
    searxng_ping,
    voices_for_tts_model,
)
from .desktop import PTT_KEYS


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


def _make_tab_builder(Gtk, notebook, title):
    """Crea una pestaña basada en Gtk.Grid con márgenes y helpers para añadir controles."""
    grid = Gtk.Grid(column_spacing=12, row_spacing=10)
    for side in ("top", "bottom", "start", "end"):
        getattr(grid, f"set_margin_{side}")(12)
    scrolled = Gtk.ScrolledWindow()
    scrolled.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
    scrolled.add(grid)
    notebook.append_page(scrolled, Gtk.Label(label=title))
    state = {"row": 0}

    def add_entry(label, value="", secret=False, placeholder=""):
        row = state["row"]
        grid.attach(Gtk.Label(label=label, xalign=0), 0, row, 1, 1)
        e = Gtk.Entry()
        e.set_hexpand(True)
        if value:
            e.set_text(value)
        if placeholder:
            e.set_placeholder_text(placeholder)
        if secret:
            e.set_visibility(False)
            e.set_input_purpose(Gtk.InputPurpose.PASSWORD)
            e.set_icon_from_icon_name(Gtk.EntryIconPosition.SECONDARY, "view-reveal-symbolic")
            e.set_icon_tooltip_text(Gtk.EntryIconPosition.SECONDARY, i18n.t("settings.key.toggle_visibility"))

            def toggle_eye(entry, *_a):
                entry.set_visibility(not entry.get_visibility())

            e.connect("icon-press", toggle_eye)
        grid.attach(e, 1, row, 1, 1)
        state["row"] += 1
        return e

    def add_combo(label, options, current, tooltip=""):
        """options puede ser lista de strings o de tuplas (id, texto_visible)."""
        row = state["row"]
        grid.attach(Gtk.Label(label=label, xalign=0), 0, row, 1, 1)
        c = Gtk.ComboBoxText()
        c.set_hexpand(True)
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
        if tooltip:
            c.set_tooltip_text(tooltip)
        grid.attach(c, 1, row, 1, 1)
        state["row"] += 1
        return c

    def add_combo_entry(label, options, current, tooltip=""):
        row = state["row"]
        grid.attach(Gtk.Label(label=label, xalign=0), 0, row, 1, 1)
        c = Gtk.ComboBoxText.new_with_entry()
        c.set_hexpand(True)
        _set_combo_options(c, options, current or "")
        if tooltip:
            c.set_tooltip_text(tooltip)
        grid.attach(c, 1, row, 1, 1)
        state["row"] += 1
        return c

    def add_check(label, active, tooltip=""):
        row = state["row"]
        chk = Gtk.CheckButton(label=label)
        chk.set_active(bool(active))
        if tooltip:
            chk.set_tooltip_text(tooltip)
        grid.attach(chk, 0, row, 2, 1)
        state["row"] += 1
        return chk

    def add_separator(heading=""):
        row = state["row"]
        sep = Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL)
        sep.set_margin_top(6)
        sep.set_margin_bottom(2)
        grid.attach(sep, 0, row, 2, 1)
        state["row"] += 1
        if heading:
            lbl = Gtk.Label(xalign=0)
            lbl.set_markup(f"<b>{heading}</b>")
            grid.attach(lbl, 0, state["row"], 2, 1)
            state["row"] += 1

    def add_row(widget):
        row = state["row"]
        grid.attach(widget, 0, row, 2, 1)
        state["row"] += 1
        return widget

    def add_labeled_widget(label, widget):
        row = state["row"]
        grid.attach(Gtk.Label(label=label, xalign=0, yalign=0), 0, row, 1, 1)
        grid.attach(widget, 1, row, 1, 1)
        state["row"] += 1
        return widget

    return {
        "grid": grid,
        "add_entry": add_entry,
        "add_combo": add_combo,
        "add_combo_entry": add_combo_entry,
        "add_check": add_check,
        "add_separator": add_separator,
        "add_row": add_row,
        "add_labeled_widget": add_labeled_widget,
    }


def open_settings_dialog(app, Gtk, GLib):
    """Abre el diálogo modal de configuración con pestañas y aplica los cambios si se guarda."""
    dialog = Gtk.Dialog(title=i18n.t("settings.title"), transient_for=app.win, modal=True)
    dialog.add_button(i18n.t("settings.cancel"), Gtk.ResponseType.CANCEL)
    dialog.add_button(i18n.t("settings.save"), Gtk.ResponseType.OK)
    dialog.set_default_response(Gtk.ResponseType.OK)
    dialog.set_default_size(600, 520)
    area = dialog.get_content_area()
    for side in ("top", "bottom", "start", "end"):
        getattr(area, f"set_margin_{side}")(10)
    area.set_spacing(8)

    notebook = Gtk.Notebook()
    notebook.set_vexpand(True)
    area.pack_start(notebook, True, True, 0)

    closed = {"value": False}
    agents_timer = {"id": 0}

    has_or = bool(app.keys.get("OPENROUTER_API_KEY"))
    has_ha = bool(app.keys.get("HA_TOKEN"))
    catalog = load_cached_openrouter_models()
    catalog_state = {"tts_voices": dict(catalog.get("tts_voices") or {})}

    # ── Pestaña 1: General ─────────────────────────────────────────────
    tab_gen = _make_tab_builder(Gtk, notebook, i18n.t("settings.tab.general"))
    c_action = tab_gen["add_combo"](
        i18n.t("settings.action"),
        [
            ("answer", i18n.t("mode.answer.label")),
            ("transcribe", i18n.t("mode.transcribe.label")),
            ("homeassistant", i18n.t("mode.homeassistant.label")),
        ],
        config.mode(app.cfg),
    )
    ui_lang_options = [("auto", i18n.t("settings.ui_language.auto"))]
    for code in i18n.available_languages():
        ui_lang_options.append((code, i18n.t(f"settings.ui_language.{code}", default=code)))
    c_ui_lang = tab_gen["add_combo"](
        i18n.t("settings.ui_language"),
        ui_lang_options,
        app.cfg.get("ui_language", "auto"),
    )
    e_lang = tab_gen["add_entry"](
        i18n.t("settings.dictation_language"),
        app.cfg.get("language", ""),
        placeholder=i18n.t("settings.dictation_language.placeholder"),
    )
    tab_gen["add_separator"]()
    chk_polish = tab_gen["add_check"](
        i18n.t("settings.polish"),
        app.cfg.get("polish", False),
        i18n.t("settings.polish.tip"),
    )
    chk_history = tab_gen["add_check"](
        i18n.t("settings.keep_history"),
        app.cfg.get("keep_history", True),
        i18n.t("settings.keep_history.tip"),
    )
    chk_keep = tab_gen["add_check"](
        i18n.t("settings.keep_recording"),
        app.cfg.get("keep_recording", False),
        i18n.t("settings.keep_recording.tip"),
    )

    # ── Pestaña 2: Voz y micro ─────────────────────────────────────────
    tab_voice = _make_tab_builder(Gtk, notebook, i18n.t("settings.tab.voice"))
    current_source = (app.cfg.get("audio_source") or "").strip()
    source_options = [("", i18n.t("settings.audio_source.default"))] + list_audio_sources()
    if current_source and current_source not in {opt[0] for opt in source_options}:
        source_options.append((current_source, current_source))
    c_audio_source = tab_voice["add_combo"](
        i18n.t("settings.audio_source"),
        source_options,
        current_source,
    )
    e_max_rec = tab_voice["add_entry"](
        i18n.t("settings.max_record_seconds"),
        str(app.cfg.get("max_record_seconds", config.DEFAULTS["max_record_seconds"])),
    )
    c_stt = tab_voice["add_combo"](
        i18n.t("settings.stt_backend"),
        ["local", "openrouter"],
        app.cfg.get("stt_backend", "local"),
    )
    c_whisper = tab_voice["add_combo"](
        i18n.t("settings.whisper_model"),
        ["tiny", "base", "small", "medium", "large-v3-turbo"],
        app.cfg.get("whisper_model", "small"),
    )
    c_or_stt = tab_voice["add_combo_entry"](
        i18n.t("settings.openrouter_stt_model"),
        catalog["stt"],
        app.cfg.get("openrouter_stt_model", config.DEFAULTS["openrouter_stt_model"]),
    )
    c_tts = tab_voice["add_combo"](
        i18n.t("settings.tts_backend"),
        ["off", "espeak", "piper", "openrouter"],
        app.cfg.get("tts_backend", "off"),
    )
    current_tts_model = app.cfg.get("openrouter_tts_model", config.DEFAULTS["openrouter_tts_model"])
    c_or_tts = tab_voice["add_combo_entry"](
        i18n.t("settings.openrouter_tts_model"),
        catalog["tts"],
        current_tts_model,
    )
    current_tts_voice = app.cfg.get("tts_voice_openrouter", config.DEFAULTS["tts_voice_openrouter"])
    c_or_tts_voice = tab_voice["add_combo_entry"](
        i18n.t("settings.openrouter_tts_voice"),
        voices_for_tts_model(current_tts_model, catalog_state["tts_voices"]),
        current_tts_voice,
        tooltip=i18n.t("settings.openrouter_tts_voice.placeholder"),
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
    tab_voice["add_separator"](i18n.t("settings.section.vad"))
    chk_vad = tab_voice["add_check"](
        i18n.t("settings.vad_stop"),
        app.cfg.get("vad_stop", False),
        i18n.t("settings.vad_stop.tip"),
    )
    e_silencio = tab_voice["add_entry"](
        i18n.t("settings.vad_silence_s"),
        str(app.cfg.get("vad_silence_s", config.DEFAULTS["vad_silence_s"])),
    )
    e_espera = tab_voice["add_entry"](
        i18n.t("settings.vad_initial_wait_s"),
        str(app.cfg.get("vad_initial_wait_s", config.DEFAULTS["vad_initial_wait_s"])),
    )
    tab_voice["add_separator"](i18n.t("settings.section.ptt"))
    chk_ptt = tab_voice["add_check"](
        i18n.t("settings.ptt_enabled"),
        app.cfg.get("ptt_enabled", False),
        i18n.t("settings.ptt_enabled.tip"),
    )
    c_ptt = tab_voice["add_combo"](
        i18n.t("settings.ptt_key"),
        list(PTT_KEYS),
        app.cfg.get("ptt_key", "Scroll_Lock"),
        tooltip=i18n.t("settings.ptt_key.tip"),
    )

    # ── Pestaña 3: Modelos y claves ────────────────────────────────────
    tab_models = _make_tab_builder(Gtk, notebook, i18n.t("settings.tab.models"))
    c_or_llm = tab_models["add_combo_entry"](
        i18n.t("settings.llm_model"),
        catalog["llm"],
        config.model_for(app.cfg),
    )

    refresh_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
    btn_refresh_models = Gtk.Button(label=i18n.t("settings.models_refresh"))
    btn_refresh_models.set_tooltip_text(i18n.t("settings.models_refresh.tip"))
    refresh_row.pack_start(btn_refresh_models, False, False, 0)
    lbl_models_status = Gtk.Label(label="", xalign=0)
    lbl_models_status.set_line_wrap(True)
    lbl_models_status.set_opacity(0.75)
    refresh_row.pack_start(lbl_models_status, True, True, 0)
    tab_models["add_row"](refresh_row)

    sw_prompt = Gtk.ScrolledWindow()
    sw_prompt.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
    sw_prompt.set_size_request(-1, 72)
    sw_prompt.set_shadow_type(Gtk.ShadowType.IN)
    tv_system_prompt = Gtk.TextView()
    tv_system_prompt.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
    tv_system_prompt.get_buffer().set_text(app.cfg.get("system_prompt", config.DEFAULTS["system_prompt"]))
    sw_prompt.add(tv_system_prompt)
    tab_models["add_labeled_widget"](i18n.t("settings.system_prompt"), sw_prompt)

    e_context_turns = tab_models["add_entry"](
        i18n.t("settings.context_turns"),
        str(app.cfg.get("context_turns", config.DEFAULTS["context_turns"])),
    )
    e_context_turns.set_tooltip_text(i18n.t("settings.context_turns.tip"))

    tab_models["add_separator"]()
    e_or = tab_models["add_entry"](
        i18n.t("settings.openrouter_key"),
        secret=True,
        placeholder=i18n.t("settings.key.placeholder_saved_f" if has_or else "settings.key.placeholder_empty_f"),
    )

    note = Gtk.Label(label=i18n.t("settings.keys_note"), xalign=0)
    note.set_line_wrap(True)
    note.set_opacity(0.65)
    tab_models["add_row"](note)

    probe_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
    btn_probe = Gtk.Button(label=i18n.t("settings.probe"))
    btn_probe.set_tooltip_text(i18n.t("settings.probe.tip"))
    probe_row.pack_start(btn_probe, False, False, 0)
    lbl_probe = Gtk.Label(label="", xalign=0)
    lbl_probe.set_line_wrap(True)
    lbl_probe.set_selectable(True)
    lbl_probe.set_opacity(0.85)
    probe_row.pack_start(lbl_probe, True, True, 0)
    tab_models["add_row"](probe_row)

    tab_models["add_separator"](i18n.t("settings.section.web"))
    c_web_backend = tab_models["add_combo"](
        i18n.t("settings.web_backend"),
        [
            ("openrouter", i18n.t("settings.web_backend.openrouter")),
            ("searxng", i18n.t("settings.web_backend.searxng")),
        ],
        app.cfg.get("web_search_backend", "openrouter"),
    )
    e_searxng_url = tab_models["add_entry"](
        i18n.t("settings.searxng_url"),
        app.cfg.get("searxng_url", ""),
        placeholder=i18n.t("settings.searxng_url.placeholder"),
    )
    e_web_results = tab_models["add_entry"](
        i18n.t("settings.web_results"),
        str(app.cfg.get("web_search_results", config.DEFAULTS["web_search_results"])),
    )
    searx_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
    btn_test_searxng = Gtk.Button(label=i18n.t("settings.searxng_test"))
    searx_row.pack_start(btn_test_searxng, False, False, 0)
    lbl_searxng_test = Gtk.Label(label="", xalign=0)
    lbl_searxng_test.set_line_wrap(True)
    lbl_searxng_test.set_selectable(True)
    lbl_searxng_test.set_opacity(0.85)
    searx_row.pack_start(lbl_searxng_test, True, True, 0)
    tab_models["add_row"](searx_row)

    # ── Pestaña 4: Home Assistant ──────────────────────────────────────
    tab_ha = _make_tab_builder(Gtk, notebook, i18n.t("settings.tab.homeassistant"))
    e_ha_url = tab_ha["add_entry"](
        i18n.t("settings.ha_url"),
        app.cfg.get("ha_url", ""),
        placeholder=i18n.t("settings.ha_url.placeholder"),
    )
    e_ha_token = tab_ha["add_entry"](
        i18n.t("settings.ha_token"),
        secret=True,
        placeholder=i18n.t("settings.key.placeholder_saved_m" if has_ha else "settings.key.placeholder_empty_m"),
    )
    c_ha_agent = Gtk.ComboBoxText()
    c_ha_agent.set_hexpand(True)
    c_ha_agent.append("", i18n.t("settings.ha_agent.default"))
    agente_guardado = (app.cfg.get("ha_agent") or "").strip()
    if agente_guardado:
        c_ha_agent.append(agente_guardado, agente_guardado)
    c_ha_agent.set_active_id(agente_guardado)
    tab_ha["add_labeled_widget"](i18n.t("settings.ha_agent"), c_ha_agent)

    agents_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
    btn_agents = Gtk.Button(label=i18n.t("settings.ha_find_agents"))
    btn_agents.set_tooltip_text(i18n.t("settings.ha_find_agents.tip"))
    agents_row.pack_start(btn_agents, False, False, 0)
    lbl_agents = Gtk.Label(label="", xalign=0)
    lbl_agents.set_line_wrap(True)
    lbl_agents.set_opacity(0.75)
    agents_row.pack_start(lbl_agents, True, True, 0)
    tab_ha["add_row"](agents_row)

    tab_ha["add_separator"]()

    ha_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
    e_ha_test = Gtk.Entry()
    e_ha_test.set_text(i18n.t("settings.ha_test.default"))
    e_ha_test.set_hexpand(True)
    e_ha_test.set_tooltip_text(i18n.t("settings.ha_test.placeholder"))
    btn_ha = Gtk.Button(label=i18n.t("settings.ha_test.button"))
    btn_ha.set_tooltip_text(i18n.t("settings.ha_test.tip"))
    ha_row.pack_start(e_ha_test, True, True, 0)
    ha_row.pack_start(btn_ha, False, False, 0)
    tab_ha["add_row"](ha_row)

    lbl_ha_test = Gtk.Label(label="", xalign=0)
    lbl_ha_test.set_line_wrap(True)
    lbl_ha_test.set_selectable(True)
    lbl_ha_test.set_opacity(0.85)
    tab_ha["add_row"](lbl_ha_test)

    # ── Pestaña 5: Escritorio ──────────────────────────────────────────
    tab_desk = _make_tab_builder(Gtk, notebook, i18n.t("settings.tab.desktop"))
    chk_sound = tab_desk["add_check"](
        i18n.t("settings.feedback_sound"),
        app.cfg.get("feedback_sound", True),
        i18n.t("settings.feedback_sound.tip"),
    )
    chk_notify = tab_desk["add_check"](
        i18n.t("settings.feedback_notify"),
        app.cfg.get("feedback_notify", True),
        i18n.t("settings.feedback_notify.tip"),
    )
    chk_paste = tab_desk["add_check"](
        i18n.t("settings.auto_paste"),
        app.cfg.get("auto_paste", False),
        i18n.t("settings.auto_paste.tip"),
    )
    c_insert = tab_desk["add_combo"](
        i18n.t("settings.insert_method"),
        ["clipboard", "type"],
        app.cfg.get("insert_method", "clipboard"),
        tooltip=i18n.t("settings.insert_method.tip"),
    )
    tab_desk["add_separator"]()
    dicc_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
    btn_dicc = Gtk.Button(label=i18n.t("settings.dictionary"))
    btn_dicc.set_tooltip_text(i18n.t("settings.dictionary.tip"))
    dicc_row.pack_start(btn_dicc, False, False, 0)
    lbl_dicc = Gtk.Label(
        label=i18n.t("settings.dictionary.count", count=len(app.cfg.get("replacements") or [])),
        xalign=0,
    )
    lbl_dicc.set_opacity(0.75)
    dicc_row.pack_start(lbl_dicc, True, True, 0)
    tab_desk["add_row"](dicc_row)

    def on_dicc(*_a):
        app._edit_replacements(lbl_dicc)
        return False

    btn_dicc.connect("clicked", on_dicc)

    # Pie discreto con la versión
    footer = Gtk.Label(label=i18n.t("settings.version_footer", version=__version__), xalign=1)
    footer.set_opacity(0.55)
    area.pack_start(footer, False, False, 0)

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
        lbl_models_status.set_text(i18n.t("settings.models_loading"))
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
            lbl_models_status.set_text(
                i18n.t("settings.models_loaded", llm=len(data["llm"]), stt=len(data["stt"]), tts=len(data["tts"]))
            )
            btn_refresh_models.set_sensitive(True)
            return False

        def fallo(msg):
            if closed["value"]:
                return False
            lbl_models_status.set_text(msg)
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
        lbl_ha_test.set_text(i18n.t("settings.ha_test.sending"))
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
            lbl_ha_test.set_text(t)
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
        lbl_agents.set_text(i18n.t("settings.ha_agents.loading"))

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
            lbl_agents.set_text(i18n.t("settings.ha_agents.found", count=len(pares)))
            btn_agents.set_sensitive(True)
            return False

        def fallo(msg):
            if closed["value"]:
                return False
            lbl_agents.set_text(msg)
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

    if (app.cfg.get("ha_url") or "").strip() and app.keys.get("HA_TOKEN"):
        agents_timer["id"] = GLib.timeout_add(400, on_agents_timer)

    def on_probe(*_a):
        if closed["value"]:
            return False
        btn_probe.set_sensitive(False)
        lbl_probe.set_text(i18n.t("settings.probe.running"))
        ks = _typed_keys()
        test_cfg = dict(app.cfg)
        test_cfg["stt_backend"] = c_stt.get_active_id()
        test_cfg["action"] = c_action.get_active_id()
        test_cfg["ha_url"] = e_ha_url.get_text().strip()
        test_cfg["ha_agent"] = c_ha_agent.get_active_id() or ""
        modelo = _combo_entry_text(c_or_llm) or config.DEFAULTS["openrouter_llm_model"]
        test_cfg["openrouter_llm_model"] = modelo
        stt_now, tts_now = c_stt.get_active_id(), c_tts.get_active_id()

        def done(text):
            if closed["value"]:
                return False
            lbl_probe.set_text(text)
            btn_probe.set_sensitive(True)
            return False

        def worker():
            msgs = []
            if test_cfg["action"] == "homeassistant":
                try:
                    msgs.append("Home Assistant: " + ha_ping(test_cfg, ks))
                except Exception as e:
                    msgs.append(f"Home Assistant: {e}")
                GLib.idle_add(done, " · ".join(msgs))
                return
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
        lbl_searxng_test.set_text(i18n.t("settings.searxng_testing"))
        test_cfg = dict(app.cfg, searxng_url=e_searxng_url.get_text().strip())

        def done(text):
            if closed["value"]:
                return False
            lbl_searxng_test.set_text(text)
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

    dialog.show_all()
    resp = dialog.run()

    # Leer todo antes de marcar cerrado y destruir el diálogo
    updates = {}
    v = e_or.get_text().strip()
    if v:
        updates["OPENROUTER_API_KEY"] = v
    v = e_ha_token.get_text().strip()
    if v:
        updates["HA_TOKEN"] = v
    accion = c_action.get_active_id()
    p_buf = tv_system_prompt.get_buffer()
    sys_prompt = p_buf.get_text(p_buf.get_start_iter(), p_buf.get_end_iter(), False).strip()
    raw_turns = e_context_turns.get_text().strip()
    try:
        context_turns = max(0, int(raw_turns))
    except ValueError:
        context_turns = config.DEFAULTS["context_turns"]
    raw_web_results = e_web_results.get_text().strip()
    try:
        web_search_results = max(1, int(raw_web_results))
    except ValueError:
        web_search_results = config.DEFAULTS["web_search_results"]
    new_cfg = {
        "ui_language": c_ui_lang.get_active_id() or "auto",
        "language": e_lang.get_text().strip(),
        "audio_source": c_audio_source.get_active_id() or "",
        "max_record_seconds": max(5, int(config._a_float(e_max_rec.get_text(), config.DEFAULTS["max_record_seconds"]))),
        "action": accion,
        "answer_replies": accion == "answer",
        "ha_url": e_ha_url.get_text().strip(),
        "ha_agent": c_ha_agent.get_active_id() or "",
        "stt_backend": c_stt.get_active_id(),
        "whisper_model": c_whisper.get_active_id(),
        "openrouter_stt_model": _combo_entry_text(c_or_stt) or config.DEFAULTS["openrouter_stt_model"],
        "tts_backend": c_tts.get_active_id(),
        "openrouter_tts_model": _combo_entry_text(c_or_tts) or config.DEFAULTS["openrouter_tts_model"],
        "tts_voice_openrouter": _combo_entry_text(c_or_tts_voice),
        "openrouter_llm_model": _combo_entry_text(c_or_llm) or config.DEFAULTS["openrouter_llm_model"],
        "context_turns": context_turns,
        "system_prompt": sys_prompt or config.DEFAULTS["system_prompt"],
        "web_search_backend": c_web_backend.get_active_id() or "openrouter",
        "searxng_url": e_searxng_url.get_text().strip(),
        "web_search_results": web_search_results,
        "feedback_sound": chk_sound.get_active(),
        "feedback_notify": chk_notify.get_active(),
        "auto_paste": chk_paste.get_active(),
        "insert_method": c_insert.get_active_id(),
        "keep_history": chk_history.get_active(),
        "ptt_enabled": chk_ptt.get_active(),
        "ptt_key": c_ptt.get_active_id(),
        "vad_stop": chk_vad.get_active(),
        "vad_silence_s": config._a_float(e_silencio.get_text(), config.DEFAULTS["vad_silence_s"]),
        "vad_initial_wait_s": config._a_float(e_espera.get_text(), config.DEFAULTS["vad_initial_wait_s"]),
        "polish": chk_polish.get_active(),
        "keep_recording": chk_keep.get_active(),
    }

    closed["value"] = True
    if agents_timer["id"]:
        GLib.source_remove(agents_timer["id"])
        agents_timer["id"] = 0
    dialog.destroy()

    if resp != Gtk.ResponseType.OK:
        return False
    if updates:
        try:
            config.save_keys(updates)
            app.keys.update(updates)
        except Exception as e:
            app.status.set_text(i18n.t("settings.keys_save_error", error=e))
            return False

    old_ptt = (bool(app.cfg.get("ptt_enabled", False)), app.cfg.get("ptt_key", "Scroll_Lock"))
    old_ui_lang = app.cfg.get("ui_language", "auto")

    app.cfg.update(new_cfg)
    config.save_config(app.cfg)
    app._sync_modo()
    app._update_stt_indicator()
    app._apply_i18n()
    if (bool(new_cfg["ptt_enabled"]), new_cfg["ptt_key"]) != old_ptt:
        app._restart_ptt()
    if new_cfg["ui_language"] != old_ui_lang:
        i18n.set_language(new_cfg["ui_language"])
        app._apply_i18n()

    app.status.set_text(i18n.t("settings.saved_keys" if updates else "settings.saved"))
    return False
