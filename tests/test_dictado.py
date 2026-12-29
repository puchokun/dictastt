import json
import os
import socket
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import dictado  # noqa: E402
import dictado_app  # noqa: E402
from dictado_app import audio as app_audio  # noqa: E402
from dictado_app import backends as app_backends  # noqa: E402
from dictado_app import config as app_config  # noqa: E402
from dictado_app import desktop as app_desktop  # noqa: E402
from dictado_app import gui as app_gui  # noqa: E402
from dictado_app import history as app_history  # noqa: E402
from dictado_app import hud as app_hud  # noqa: E402
from dictado_app import i18n as app_i18n  # noqa: E402


class ConfigTests(unittest.TestCase):
    def test_openrouter_stt_needs_key_even_without_llm(self):
        cfg = dict(dictado.DEFAULTS, action="transcribe", polish=False,
                   stt_backend="openrouter", tts_backend="off")
        self.assertIsNone(dictado.needed_key(cfg))
        self.assertEqual(dictado.missing_secrets(cfg, {}), ["OPENROUTER_API_KEY"])

    def test_local_transcribe_needs_no_keys(self):
        cfg = dict(dictado.DEFAULTS, action="transcribe", polish=False,
                   stt_backend="local", tts_backend="off")
        self.assertEqual(dictado.missing_secrets(cfg, {}), [])

    def test_homeassistant_needs_url_and_token(self):
        cfg = dict(dictado.DEFAULTS, action="homeassistant", ha_url="")
        self.assertEqual(set(dictado.missing_secrets(cfg, {})), {"HA_TOKEN", "ha_url"})

    def test_disabled_tts_does_not_need_openrouter_key(self):
        cfg = dict(dictado.DEFAULTS, action="transcribe", polish=False,
                   stt_backend="local", tts_backend="openrouter", speak_replies=False)
        self.assertEqual(dictado.missing_secrets(cfg, {}), [])
        cfg["speak_replies"] = True
        self.assertEqual(dictado.missing_secrets(cfg, {}), ["OPENROUTER_API_KEY"])

    def test_load_config_migrates_legacy_system_prompt_only_when_unchanged(self):
        with tempfile.TemporaryDirectory() as td:
            directory = Path(td) / "config"
            filename = directory / "config.json"
            directory.mkdir(parents=True)
            with patch.object(app_config, "CONFIG_DIR", directory), \
                    patch.object(app_config, "CONFIG_FILE", filename):
                filename.write_text(
                    json.dumps({"system_prompt": app_config._LEGACY_SYSTEM_PROMPT}),
                    encoding="utf-8",
                )
                loaded = app_config.load_config()
                self.assertEqual(loaded["system_prompt"], app_config.DEFAULTS["system_prompt"])
                filename.write_text(
                    json.dumps({"system_prompt": "Mi prompt personalizado"}),
                    encoding="utf-8",
                )
                loaded_custom = app_config.load_config()
                self.assertEqual(loaded_custom["system_prompt"], "Mi prompt personalizado")

    def test_ha_enabled_default_and_available_modes(self):
        self.assertFalse(dictado.DEFAULTS["ha_enabled"])
        self.assertEqual(app_config.available_modes(dictado.DEFAULTS), ("answer", "transcribe"))
        self.assertEqual(
            app_config.available_modes(dict(dictado.DEFAULTS, ha_enabled=True)),
            ("answer", "transcribe", "homeassistant"),
        )

    def test_load_config_migrates_ha_enabled_and_respects_explicit_false(self):
        with tempfile.TemporaryDirectory() as td:
            directory = Path(td) / "config"
            filename = directory / "config.json"
            directory.mkdir(parents=True)
            with patch.object(app_config, "CONFIG_DIR", directory), \
                    patch.object(app_config, "CONFIG_FILE", filename):
                # Config antigua con ha_url -> habilitada automáticamente
                filename.write_text(json.dumps({"ha_url": "http://ha.local:8123"}), encoding="utf-8")
                self.assertTrue(app_config.load_config()["ha_enabled"])
                # Config antigua sin ha_url ni modo HA -> deshabilitada
                filename.write_text(json.dumps({"action": "answer"}), encoding="utf-8")
                self.assertFalse(app_config.load_config()["ha_enabled"])
                # Deshabilitada explícitamente -> se respeta aunque exista ha_url
                filename.write_text(
                    json.dumps({"ha_enabled": False, "ha_url": "http://ha.local:8123"}),
                    encoding="utf-8",
                )
                self.assertFalse(app_config.load_config()["ha_enabled"])


class StorageTests(unittest.TestCase):
    def test_config_is_private(self):
        with tempfile.TemporaryDirectory() as td:
            directory = Path(td) / "config"
            filename = directory / "config.json"
            with patch.object(app_config, "CONFIG_DIR", directory), \
                    patch.object(app_config, "CONFIG_FILE", filename):
                dictado.save_config({"action": "transcribe"})
            self.assertEqual(stat.S_IMODE(directory.stat().st_mode), 0o700)
            self.assertEqual(stat.S_IMODE(filename.stat().st_mode), 0o600)

    def test_cleanup_audio_removes_wav_and_respects_keep(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "audio.wav"
            path.write_bytes(b"audio")
            self.assertTrue(dictado.cleanup_audio(path, {"keep_recording": False}))
            self.assertFalse(path.exists())
            path.write_bytes(b"audio")
            self.assertFalse(dictado.cleanup_audio(path, {"keep_recording": True}))
            self.assertTrue(path.exists())

    def test_recorder_creates_private_wav_before_starting_process(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "state" / "ultima-grabacion.wav"
            rec = dictado.Recorder(path)
            with patch.object(app_audio.shutil, "which",
                              side_effect=lambda name: "/usr/bin/parecord" if name == "parecord" else None), \
                    patch.object(app_audio.subprocess, "Popen", return_value=object()) as popen:
                rec.start()
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            self.assertEqual(stat.S_IMODE(path.parent.stat().st_mode), 0o700)
            popen.assert_called_once()

    def test_preserve_recording_promotes_capture_atomically(self):
        with tempfile.TemporaryDirectory() as td:
            state = Path(td)
            previous = state / "ultima-grabacion.wav"
            previous.write_bytes(b"previous")
            capture = state / ".grabacion-new.wav"
            capture.write_bytes(b"new")
            with patch.object(app_config, "STATE_DIR", state):
                result = dictado.preserve_recording(capture, {"keep_recording": True})
            self.assertEqual(result, previous)
            self.assertEqual(previous.read_bytes(), b"new")
            self.assertFalse(capture.exists())
            self.assertEqual(stat.S_IMODE(previous.stat().st_mode), 0o600)


class BackendTests(unittest.TestCase):
    def test_classify_openrouter_models_filters_by_modality(self):
        sample = [
            {
                "id": "vendor/text-model",
                "architecture": {"input_modalities": ["text"], "output_modalities": ["text"]},
            },
            {
                "id": "vendor/audio-in",
                "architecture": {"input_modalities": ["audio", "text"], "output_modalities": ["text"]},
            },
            {
                "id": "vendor/audio-out",
                "architecture": {"input_modalities": ["text"], "output_modalities": ["audio"]},
            },
        ]
        result = app_backends.classify_openrouter_models(sample)
        self.assertIn("vendor/text-model", result["llm"])
        self.assertIn("vendor/audio-in", result["stt"])
        self.assertNotIn("vendor/audio-out", result["stt"])
        self.assertIn("vendor/audio-out", result["tts"])
        self.assertNotIn("vendor/audio-in", result["tts"])
        self.assertIn(app_backends.RECOMMENDED_LLM_MODELS[0], result["llm"])

    def test_classify_openrouter_models_merges_dedicated_stt_and_tts_lists(self):
        result = app_backends.classify_openrouter_models(
            [{"id": "vendor/text", "architecture": {"input_modalities": ["text"], "output_modalities": ["text"]}}],
            stt_models=[{"id": "deepgram/nova-3"}, {"id": "elevenlabs/scribe-v1"}],
            tts_models=[{"id": "elevenlabs/eleven-v3"}, {"id": "mistralai/voxtral-mini-tts-2603"}],
        )
        self.assertIn("deepgram/nova-3", result["stt"])
        self.assertIn("elevenlabs/scribe-v1", result["stt"])
        self.assertIn("elevenlabs/eleven-v3", result["tts"])
        self.assertIn("mistralai/voxtral-mini-tts-2603", result["tts"])

    def test_extract_tts_voices_and_provider_fallbacks(self):
        tts_catalog = [
            {
                "id": "custom/tts-top",
                "output_modalities": [
                    {
                        "type": "speech",
                        "supported_parameters": {"voice": {"type": "enum", "values": ["v1", "v2"]}},
                    }
                ],
                "endpoints": [
                    {
                        "output_modalities": [
                            {
                                "type": "speech",
                                "supported_parameters": {"voice": {"type": "enum", "values": ["v2", "v3"]}},
                            }
                        ]
                    }
                ],
            }
        ]
        voices_map = app_backends.extract_tts_voices(tts_catalog)
        self.assertEqual(voices_map, {"custom/tts-top": ["v1", "v2", "v3"]})
        self.assertEqual(app_backends.voices_for_tts_model("custom/tts-top", voices_map), ["v1", "v2", "v3"])
        self.assertIn("george", app_backends.voices_for_tts_model("elevenlabs/eleven-v3", {}))
        self.assertIn("alloy", app_backends.voices_for_tts_model("openai/gpt-4o-mini-tts", {}))
        self.assertIn("Kore", app_backends.voices_for_tts_model("google/gemini-2.5-flash-tts", {}))

    def test_trim_history_keeps_last_n_turns_starting_with_user(self):
        history = []
        for i in range(1, 6):
            history.append({"role": "user", "content": f"q{i}"})
            if i < 5:
                history.append({"role": "assistant", "content": f"a{i}"})
        self.assertEqual(app_backends.trim_history(history, 0), [{"role": "user", "content": "q5"}])
        self.assertEqual(
            [m["content"] for m in app_backends.trim_history(history, 2)],
            ["q3", "a3", "q4", "a4", "q5"],
        )
        self.assertEqual(
            [m["content"] for m in app_backends.trim_history(history, 3)],
            ["q2", "a2", "q3", "a3", "q4", "a4", "q5"],
        )
        self.assertEqual(app_backends.trim_history([], 3), [])

    def test_format_web_context_includes_titles_and_urls(self):
        ctx = app_backends.format_web_context("python", [
            {"title": "Python.org", "url": "https://python.org", "content": "Official site"}
        ])
        self.assertIn("python", ctx)
        self.assertIn("Python.org", ctx)
        self.assertIn("https://python.org", ctx)
        self.assertIn("Official site", ctx)
        self.assertEqual(app_backends.format_web_context("python", []), "")

    def test_searxng_search_parses_json_results(self):
        payload = json.dumps({
            "results": [
                {"title": "A", "url": "https://a.example", "content": "Snippet A"},
                {"title": "B", "url": "https://b.example", "content": "Snippet B"},
            ]
        }).encode()

        class FakeResp:
            def read(self):
                return payload

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

        cfg = dict(dictado.DEFAULTS, searxng_url="http://searx.local:8080", web_search_results=1)
        with patch.object(app_backends.urllib.request, "urlopen", return_value=FakeResp()) as mock_open:
            results = app_backends.searxng_search("clima hoy", cfg)
        req = mock_open.call_args[0][0]
        self.assertIn("format=json", req.full_url)
        self.assertEqual(results, [{"title": "A", "url": "https://a.example", "content": "Snippet A"}])

    def test_ask_openrouter_web_search_openrouter_and_searxng(self):
        captured = []

        def fake_stream(_url, payload, _headers, _label, _on_delta=None):
            captured.append(payload)
            return "ok", {}

        history = [{"role": "user", "content": "noticias hoy"}]
        keys = {"OPENROUTER_API_KEY": "k"}
        with patch.object(app_backends, "_stream_chat", side_effect=fake_stream), \
                patch.object(app_backends, "searxng_search", return_value=[
                    {"title": "T", "url": "https://t.example", "content": "C"}
                ]) as mock_search:
            app_backends.ask_openrouter(history, dict(dictado.DEFAULTS), keys, use_web=False)
            app_backends.ask_openrouter(
                history,
                dict(dictado.DEFAULTS, web_search_backend="openrouter", web_search_results=4),
                keys,
                use_web=True,
            )
            app_backends.ask_openrouter(
                history,
                dict(dictado.DEFAULTS, web_search_backend="searxng", searxng_url="http://searx.local:8080"),
                keys,
                use_web=True,
            )
        self.assertNotIn("plugins", captured[0])
        self.assertEqual(captured[1]["plugins"], [{"id": "web", "max_results": 4}])
        self.assertNotIn("plugins", captured[2])
        self.assertIn("https://t.example", captured[2]["messages"][0]["content"])
        mock_search.assert_called_once()

    def test_current_datetime_context_injected_in_chat_only(self):
        from datetime import datetime, timezone

        fixed = datetime(2026, 12, 29, 11, 15, tzinfo=timezone.utc)
        es_ctx = app_backends.current_datetime_context(now=fixed, lang="es")
        en_ctx = app_backends.current_datetime_context(now=fixed, lang="en")
        self.assertIn("martes 2026-12-29 11:15", es_ctx)
        self.assertIn("Tuesday 2026-12-29 11:15", en_ctx)

        captured = []

        def fake_stream(_url, payload, _headers, _label, _on_delta=None):
            captured.append(payload)
            return "ok", {}

        history = [{"role": "user", "content": "qué día es hoy"}]
        keys = {"OPENROUTER_API_KEY": "k"}
        with patch.object(app_backends, "_stream_chat", side_effect=fake_stream):
            app_backends.ask_openrouter(history, dict(dictado.DEFAULTS), keys)
            app_backends.ask_openrouter(
                history, dict(dictado.DEFAULTS), keys, system=app_backends.POLISH_PROMPT
            )
        self.assertIn("Fecha y hora local actual:", captured[0]["messages"][0]["content"])
        self.assertNotIn("Fecha y hora local actual:", captured[1]["messages"][0]["content"])

    def test_answer_clipboard_priority_is_deterministic(self):
        self.assertEqual(dictado.answer_clipboard_text(
            {"copy_transcript": True, "copy_reply": True}, "respuesta", "dictado"), "dictado")
        self.assertEqual(dictado.answer_clipboard_text(
            {"copy_transcript": False, "copy_reply": True}, "respuesta", "dictado"), "respuesta")
        self.assertEqual(dictado.answer_clipboard_text(
            {"copy_transcript": False, "copy_reply": False}, "respuesta", "dictado"), "")
        self.assertEqual(dictado.answer_clipboard_text(
            {"copy_transcript": True, "copy_reply": False}, "respuesta", "dictado"), "")

    def test_whisper_cache_modes_and_model_eviction(self):
        import types

        self.assertEqual(dictado.DEFAULTS["whisper_cache_mode"], "keep")
        self.assertEqual(dictado.DEFAULTS["whisper_idle_minutes"], 5)

        created = []

        class FakeSeg:
            text = "hola"

        class FakeWhisperModel:
            def __init__(self, name, **_kwargs):
                self.name = name
                created.append(name)

            def transcribe(self, *_args, **_kwargs):
                return [FakeSeg()], None

        fake_fw = types.SimpleNamespace(WhisperModel=FakeWhisperModel)
        timers = []

        class FakeTimer:
            def __init__(self, interval, fn):
                self.interval = interval
                self.fn = fn
                self.daemon = False
                self.cancelled = False
                self.started = False
                timers.append(self)

            def start(self):
                self.started = True

            def cancel(self):
                self.cancelled = True

        try:
            with patch.dict(sys.modules, {"faster_whisper": fake_fw}), \
                    patch.object(app_backends.threading, "Timer", FakeTimer):
                # Modo keep: reutiliza el mismo modelo y expulsa el anterior al cambiar tamaño
                app_backends.transcribe_local("a.wav", {"whisper_model": "small", "whisper_cache_mode": "keep"})
                app_backends.transcribe_local("b.wav", {"whisper_model": "small", "whisper_cache_mode": "keep"})
                self.assertEqual(created, ["small"])
                self.assertEqual(list(app_backends._whisper_models.keys()), ["small"])

                app_backends.transcribe_local("c.wav", {"whisper_model": "tiny", "whisper_cache_mode": "keep"})
                self.assertEqual(created, ["small", "tiny"])
                self.assertEqual(list(app_backends._whisper_models.keys()), ["tiny"])

                # Modo unload: no retiene el modelo en RAM tras transcribir
                app_backends.transcribe_local("d.wav", {"whisper_model": "tiny", "whisper_cache_mode": "unload"})
                self.assertEqual(app_backends._whisper_models, {})
                self.assertEqual(created, ["small", "tiny", "tiny"])

                # Modo idle: programa temporizador y unload_whisper_models libera una vez
                app_backends.transcribe_local(
                    "e.wav",
                    {"whisper_model": "base", "whisper_cache_mode": "idle", "whisper_idle_minutes": 3},
                )
                self.assertEqual(list(app_backends._whisper_models.keys()), ["base"])
                self.assertTrue(timers and timers[-1].started and timers[-1].daemon)
                self.assertAlmostEqual(timers[-1].interval, 180.0)
                self.assertTrue(app_backends.unload_whisper_models())
                self.assertTrue(timers[-1].cancelled)
                self.assertEqual(app_backends._whisper_models, {})
                self.assertFalse(app_backends.unload_whisper_models())
        finally:
            app_backends.unload_whisper_models(force=True)


class ProcessTests(unittest.TestCase):
    def test_gui_detection_includes_normal_start_and_excludes_one_shot_cli(self):
        self.assertTrue(dictado._is_gui_cmdline(["python", "dictado.py"]))
        self.assertTrue(dictado._is_gui_cmdline(["python", "/tmp/dictado.py", "--gui"]))
        self.assertTrue(dictado._is_gui_cmdline(["python", "-u", "dictado.py"]))
        self.assertTrue(dictado._is_gui_cmdline(["python", "dictado.py", "--backend", "openrouter"]))
        self.assertTrue(dictado._is_gui_cmdline(["python", "dictado.py", "--minimized"]))
        self.assertFalse(dictado._is_gui_cmdline(["python", "dictado.py", "--toggle"]))
        self.assertFalse(dictado._is_gui_cmdline(["python", "dictado.py", "--cancel"]))
        self.assertFalse(dictado._is_gui_cmdline(["python", "dictado.py", "--stop-tts"]))
        self.assertFalse(dictado._is_gui_cmdline(["python", "dictado.py", "--version"]))
        self.assertFalse(dictado._is_gui_cmdline(["python", "dictado.py", "--file=a.wav"]))
        self.assertFalse(dictado._is_gui_cmdline(["python", "otro.py"]))
        self.assertFalse(dictado._is_gui_cmdline(["vim", "/tmp/dictado.py"]))
        self.assertFalse(dictado._is_gui_cmdline(["less", "dictado.py"]))
        self.assertFalse(dictado._is_gui_cmdline(["python", "otro.py", "dictado.py"]))

    def test_entry_script_points_to_root_dictado_py(self):
        self.assertEqual(app_config.ENTRY_SCRIPT.name, "dictado.py")
        self.assertTrue(app_config.ENTRY_SCRIPT.exists())

    def test_version_is_0_2_0(self):
        self.assertEqual(dictado_app.__version__, "0.2.0")


class SocketTests(unittest.TestCase):
    def test_socket_command_is_read_and_connection_closed(self):
        client, server = socket.socketpair()
        client.sendall(b"toggle\n")
        client.close()
        self.assertEqual(dictado._read_socket_command(server), "toggle")
        self.assertEqual(server.fileno(), -1)

    def test_socket_reset_becomes_empty_command(self):
        class BrokenConnection:
            closed = False

            def settimeout(self, _seconds):
                pass

            def recv(self, _size):
                raise ConnectionResetError("reset")

            def close(self):
                self.closed = True

        conn = BrokenConnection()
        self.assertEqual(dictado._read_socket_command(conn), "")
        self.assertTrue(conn.closed)


class I18nTests(unittest.TestCase):
    def test_available_languages_contains_es_and_en(self):
        langs = app_i18n.available_languages()
        self.assertIn("es", langs)
        self.assertIn("en", langs)

    def test_switch_language_and_fallback(self):
        prev = app_i18n.get_language()
        try:
            self.assertEqual(app_i18n.set_language("es"), "es")
            self.assertEqual(app_i18n.t("btn.speak"), "🎤 Hablar")
            self.assertEqual(app_i18n.set_language("en"), "en")
            self.assertEqual(app_i18n.t("btn.speak"), "🎤 Speak")
            self.assertEqual(app_i18n.set_language("xx"), "es")
            self.assertEqual(app_i18n.t("btn.speak"), "🎤 Hablar")
        finally:
            app_i18n.set_language(prev)

    def test_format_and_unknown_key(self):
        self.assertEqual(app_i18n.t("clave.inexistente"), "clave.inexistente")
        self.assertEqual(app_i18n.t("clave.inexistente", default="Hola {nombre}", nombre="Mundo"),
                         "Hola Mundo")

    def test_locales_have_matching_keys_and_non_empty_values(self):
        es = json.loads((ROOT / "locales" / "es.json").read_text(encoding="utf-8"))
        en = json.loads((ROOT / "locales" / "en.json").read_text(encoding="utf-8"))
        self.assertEqual(set(es.keys()), set(en.keys()))
        for lang_name, catalog in (("es", es), ("en", en)):
            for key, value in catalog.items():
                self.assertIsInstance(value, str, f"{lang_name}.{key} no es str")
                self.assertTrue(value.strip(), f"{lang_name}.{key} está vacío")

    def test_defaults_include_ui_language(self):
        self.assertIn("ui_language", dictado.DEFAULTS)

    def test_format_stt_indicator_shows_local_and_openrouter(self):
        prev = app_i18n.get_language()
        try:
            app_i18n.set_language("es")
            local_cfg = dict(dictado.DEFAULTS, stt_backend="local", whisper_model="small")
            or_cfg = dict(dictado.DEFAULTS, stt_backend="openrouter", openrouter_stt_model="openai/whisper-large-v3-turbo")
            self.assertEqual(app_gui.format_stt_indicator(local_cfg), "💻 STT local · small")
            self.assertEqual(app_gui.format_stt_indicator(or_cfg), "☁️ STT OpenRouter · openai/whisper-large-v3-turbo")
            app_i18n.set_language("en")
            self.assertEqual(app_gui.format_stt_indicator(local_cfg), "💻 Local STT · small")
            self.assertEqual(app_gui.format_stt_indicator(or_cfg), "☁️ OpenRouter STT · openai/whisper-large-v3-turbo")
        finally:
            app_i18n.set_language(prev)


class HistoryTests(unittest.TestCase):
    def test_apply_replacements_handles_backslashes_symbols_and_word_boundaries(self):
        cfg = {
            "replacements": [
                ["garcia", "García"],
                ["c++", "C++"],
                ["ruta", r"C:\test"],
                ["ref", r"\1"],
            ]
        }
        self.assertEqual(app_history.apply_replacements("garcia y garcias", cfg), "García y garcias")
        self.assertEqual(app_history.apply_replacements("programo en c++", cfg), "programo en C++")
        self.assertEqual(app_history.apply_replacements("abre ruta", cfg), r"abre C:\test")
        self.assertEqual(app_history.apply_replacements("ver ref", cfg), r"ver \1")

    def test_historial_add_trims_atomically_with_private_permissions(self):
        with tempfile.TemporaryDirectory() as td:
            state = Path(td)
            cfg = {"keep_history": True, "history_limit": 20}
            with patch.object(app_config, "STATE_DIR", state):
                for i in range(41):
                    self.assertTrue(app_history.historial_add(cfg, f"nota {i}", "transcribe"))
                history_file = state / "historial.jsonl"
                self.assertEqual(stat.S_IMODE(history_file.stat().st_mode), 0o600)
                self.assertFalse(history_file.with_suffix(".tmp").exists())
                lines = history_file.read_text(encoding="utf-8").splitlines()
                self.assertEqual(len(lines), 20)
                self.assertIn("nota 40", lines[-1])


class DesktopTests(unittest.TestCase):
    def test_send_toggle_sends_mode_command(self):
        with patch.object(app_desktop, "_deliver", return_value=True) as mock_deliver:
            self.assertEqual(app_desktop.send_toggle(), 0)
            self.assertEqual(app_desktop.send_toggle("transcribe"), 0)
        self.assertEqual(mock_deliver.call_args_list[0][0][0], b"toggle\n")
        self.assertEqual(mock_deliver.call_args_list[1][0][0], b"toggle:transcribe\n")

    def test_ventana_ajena_uses_pid_over_title(self):
        with patch.object(app_desktop, "active_window_pid", return_value=os.getpid()), \
                patch.object(app_desktop, "active_window_title", return_value="Editor"):
            self.assertFalse(app_desktop._ventana_ajena())
        with patch.object(app_desktop, "active_window_pid", return_value=os.getpid() + 9999), \
                patch.object(app_desktop, "active_window_title", return_value="Dictado - VS Code"):
            self.assertTrue(app_desktop._ventana_ajena())

    def test_activate_window_xid_invokes_xdotool(self):
        with patch.object(app_desktop.shutil, "which", return_value="/usr/bin/xdotool"), \
                patch.object(app_desktop.subprocess, "Popen") as mock_popen:
            self.assertTrue(app_desktop.activate_window_xid(12345))
            self.assertFalse(app_desktop.activate_window_xid(0))
            self.assertFalse(app_desktop.activate_window_xid(-1))
            self.assertFalse(app_desktop.activate_window_xid("bad"))
        mock_popen.assert_called_once()
        self.assertEqual(mock_popen.call_args[0][0], ["xdotool", "windowactivate", "12345"])
        with patch.object(app_desktop.shutil, "which", return_value=None), \
                patch.object(app_desktop.subprocess, "Popen") as mock_popen:
            self.assertFalse(app_desktop.activate_window_xid(12345))
            mock_popen.assert_not_called()

    def test_instance_lock_prevents_second_instance(self):
        with tempfile.TemporaryDirectory() as td:
            lock_path = Path(td) / "dictado.lock"
            with patch.object(app_config, "RUNTIME_DIR", Path(td)), \
                    patch.object(app_config, "LOCK_FILE", lock_path):
                fd1 = app_desktop.acquire_instance_lock()
                self.assertIsNotNone(fd1)
                try:
                    fd2 = app_desktop.acquire_instance_lock()
                    self.assertIsNone(fd2)
                finally:
                    app_desktop.release_instance_lock(fd1)
                fd3 = app_desktop.acquire_instance_lock()
                self.assertIsNotNone(fd3)
                app_desktop.release_instance_lock(fd3)


class AudioTests(unittest.TestCase):
    def test_list_audio_sources_filters_monitors(self):
        fake_out = (
            "1\talsa_output.pci-0000.analog-stereo.monitor\tPipeWire\ts32le\tSUSPENDED\n"
            "2\talsa_input.usb-mic\tPipeWire\ts16le\tRUNNING\n"
            "3\talsa_input.pci-0000.analog-stereo\tPipeWire\ts32le\tIDLE\n"
        )

        class FakeProc:
            returncode = 0
            stdout = fake_out

        with patch.object(app_audio.shutil, "which", return_value="/usr/bin/pactl"), \
                patch.object(app_audio.subprocess, "run", return_value=FakeProc()):
            sources = app_audio.list_audio_sources()
        self.assertEqual(
            sources,
            [
                ("alsa_input.pci-0000.analog-stereo", "alsa_input.pci-0000.analog-stereo"),
                ("alsa_input.usb-mic", "alsa_input.usb-mic"),
            ],
        )

    def test_recorder_uses_custom_audio_source(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "state" / "capture.wav"
            rec = dictado.Recorder(path, source="alsa_input.usb-mic")
            with patch.object(app_audio.shutil, "which",
                              side_effect=lambda name: "/usr/bin/parecord" if name == "parecord" else None), \
                    patch.object(app_audio.subprocess, "Popen", return_value=object()) as popen:
                rec.start()
            cmd = popen.call_args[0][0]
            self.assertIn("--device=alsa_input.usb-mic", cmd)

    def test_speak_openrouter_cleans_up_temp_wav(self):
        created = []

        class FakeResponse:
            def read(self):
                return b"RIFFfakewav"

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

        def fake_play(path, **_kwargs):
            created.append(path)
            self.assertTrue(path.exists())
            return True

        cfg = dict(dictado.DEFAULTS, tts_backend="openrouter")
        with patch.object(app_audio.shutil, "which", return_value=None), \
                patch.object(app_audio.urllib.request, "urlopen", return_value=FakeResponse()), \
                patch.object(app_audio, "_play_file", side_effect=fake_play):
            self.assertTrue(app_audio.speak("hola", cfg, {"OPENROUTER_API_KEY": "k"}))
        self.assertEqual(len(created), 1)
        self.assertFalse(created[0].exists())

    def test_speak_openrouter_streams_mp3_to_ffplay(self):
        chunks = iter([b"ID3", b"audio-bytes", b""])
        written = bytearray()

        class FakeResponse:
            def read(self, _n=-1):
                return next(chunks)

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

        class FakeStdin:
            def write(self, data):
                written.extend(data)

            def close(self):
                pass

        class FakeProc:
            stdin = FakeStdin()

            def wait(self, timeout=None):
                return 0

        cfg = dict(dictado.DEFAULTS, tts_backend="openrouter")
        with patch.object(app_audio.shutil, "which", side_effect=lambda name: "/usr/bin/ffplay" if name == "ffplay" else None), \
                patch.object(app_audio.urllib.request, "urlopen", return_value=FakeResponse()) as mock_open, \
                patch.object(app_audio.subprocess, "Popen", return_value=FakeProc()) as mock_popen:
            self.assertTrue(app_audio.speak("hola", cfg, {"OPENROUTER_API_KEY": "k"}))
        req = mock_open.call_args[0][0]
        body = json.loads(req.data.decode())
        self.assertEqual(body["response_format"], "mp3")
        self.assertEqual(bytes(written), b"ID3audio-bytes")
        self.assertEqual(mock_popen.call_args[0][0][0], "/usr/bin/ffplay")

    def test_speak_openrouter_falls_back_from_mp3_to_wav_on_http_400(self):
        import io
        import urllib.error

        formats_seen = []
        wav_chunks = iter([b"RIFFdata", b""])

        class FakeWavResponse:
            def read(self, _n=-1):
                return next(wav_chunks)

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

        class FakeStdin:
            def write(self, _data):
                pass

            def close(self):
                pass

        class FakeProc:
            stdin = FakeStdin()

            def wait(self, timeout=None):
                return 0

        def fake_urlopen(req, timeout=None):
            fmt = json.loads(req.data.decode())["response_format"]
            formats_seen.append(fmt)
            if fmt == "mp3":
                raise urllib.error.HTTPError(
                    req.full_url, 400, "Bad Request", {}, io.BytesIO(b"mp3 not supported")
                )
            return FakeWavResponse()

        cfg = dict(dictado.DEFAULTS, tts_backend="openrouter")
        with patch.object(app_audio.shutil, "which", side_effect=lambda name: "/usr/bin/ffplay" if name == "ffplay" else None), \
                patch.object(app_audio.urllib.request, "urlopen", side_effect=fake_urlopen), \
                patch.object(app_audio.subprocess, "Popen", return_value=FakeProc()):
            self.assertTrue(app_audio.speak("hola", cfg, {"OPENROUTER_API_KEY": "k"}))
        self.assertEqual(formats_seen, ["mp3", "wav"])

    def test_speak_openrouter_uses_ffmpeg_paplay_when_no_ffplay(self):
        chunks = iter([b"ID3mp3data", b""])
        written = bytearray()
        cmds = []

        class FakeResponse:
            def read(self, _n=-1):
                return next(chunks)

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

        class FakeStream:
            def write(self, data):
                written.extend(data)

            def close(self):
                pass

        class FakeProc:
            def __init__(self):
                self.stdin = FakeStream()
                self.stdout = FakeStream()

            def wait(self, timeout=None):
                return 0

        def fake_which(name):
            if name == "ffmpeg":
                return "/usr/bin/ffmpeg"
            if name == "paplay":
                return "/usr/bin/paplay"
            return None

        def fake_popen(cmd, **_kwargs):
            cmds.append(cmd)
            return FakeProc()

        cfg = dict(dictado.DEFAULTS, tts_backend="openrouter")
        with patch.object(app_audio.shutil, "which", side_effect=fake_which), \
                patch.object(app_audio.urllib.request, "urlopen", return_value=FakeResponse()) as mock_open, \
                patch.object(app_audio.subprocess, "Popen", side_effect=fake_popen):
            self.assertTrue(app_audio.speak("hola", cfg, {"OPENROUTER_API_KEY": "k"}))
        body = json.loads(mock_open.call_args[0][0].data.decode())
        self.assertEqual(body["response_format"], "mp3")
        self.assertEqual(bytes(written), b"ID3mp3data")
        self.assertEqual(cmds[0][0], "/usr/bin/ffmpeg")
        self.assertEqual(cmds[1][0], "/usr/bin/paplay")

    def test_speak_openrouter_retries_without_voice_on_voice_error(self):
        import io
        import urllib.error

        payloads = []
        chunks = iter([b"ID3ok", b""])

        class FakeResponse:
            def read(self, _n=-1):
                return next(chunks)

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

        class FakeStream:
            def write(self, _data):
                pass

            def close(self):
                pass

        class FakeProc:
            stdin = FakeStream()

            def wait(self, timeout=None):
                return 0

        def fake_urlopen(req, timeout=None):
            body = json.loads(req.data.decode())
            payloads.append(body)
            if "voice" in body:
                raise urllib.error.HTTPError(
                    req.full_url, 400, "Bad Request", {}, io.BytesIO(b"invalid voice")
                )
            return FakeResponse()

        cfg = dict(dictado.DEFAULTS, tts_backend="openrouter", tts_voice_openrouter="Kore")
        with patch.object(app_audio.shutil, "which", side_effect=lambda name: "/usr/bin/ffplay" if name == "ffplay" else None), \
                patch.object(app_audio.urllib.request, "urlopen", side_effect=fake_urlopen), \
                patch.object(app_audio.subprocess, "Popen", return_value=FakeProc()):
            self.assertTrue(app_audio.speak("hola", cfg, {"OPENROUTER_API_KEY": "k"}))
        self.assertIn("voice", payloads[0])
        self.assertNotIn("voice", payloads[1])

    def test_speak_openrouter_does_not_mask_non_format_400_with_wav_retry(self):
        import io
        import urllib.error

        formats_seen = []
        reported = []

        def fake_urlopen(req, timeout=None):
            body = json.loads(req.data.decode())
            formats_seen.append(body["response_format"])
            raise urllib.error.HTTPError(
                req.full_url, 400, "Bad Request", {}, io.BytesIO(b"voice is required for this model")
            )

        cfg = dict(dictado.DEFAULTS, tts_backend="openrouter", tts_voice_openrouter="")
        with patch.object(app_audio.shutil, "which", side_effect=lambda name: "/usr/bin/ffplay" if name == "ffplay" else None), \
                patch.object(app_audio.urllib.request, "urlopen", side_effect=fake_urlopen):
            ok = app_audio.speak("hola", cfg, {"OPENROUTER_API_KEY": "k"}, on_error=reported.append)
        self.assertFalse(ok)
        self.assertEqual(formats_seen, ["mp3"])
        self.assertEqual(len(reported), 1)
        self.assertIn("voice is required", reported[0])

    def test_stop_speaking_terminates_active_tts_processes(self):
        class FakeProc:
            def __init__(self):
                self.terminated = False
                self.killed = False

            def terminate(self):
                self.terminated = True

            def kill(self):
                self.killed = True

        proc = FakeProc()
        app_audio._tts_stop_event.clear()
        app_audio._register_tts_proc(proc)
        try:
            self.assertTrue(app_audio.is_speaking())
            self.assertTrue(app_audio.stop_speaking())
            self.assertTrue(proc.terminated)
            self.assertTrue(proc.killed)
            self.assertFalse(app_audio.is_speaking())
        finally:
            app_audio._tts_stop_event.clear()


class FakeVAD:
    def __init__(self, probabilities):
        self.probabilities = iter(probabilities)

    def run(self, _outputs, inputs):
        probability = next(self.probabilities)
        return (np.array([[probability]], dtype=np.float32), inputs["h"], inputs["c"])


class VADTests(unittest.TestCase):
    def test_vad_stops_after_configured_silence_without_losing_prebuffer(self):
        blocks = [np.zeros(512, dtype=np.float32) for _ in range(20)]
        model = FakeVAD([0.9, 0.9, 0.9] + [0.0] * 17)
        cfg = dict(dictado.DEFAULTS, vad_threshold=0.5, vad_silence_s=0.064,
                   vad_initial_wait_s=10.0, max_record_seconds=120)
        audio, reason = dictado.vad_segmentar(blocks, cfg, modelo=model)
        self.assertEqual(reason, "silencio")
        self.assertIsNotNone(audio)
        self.assertEqual(len(audio), 5 * 512)


class HudTests(unittest.TestCase):
    def test_defaults_include_hud_options(self):
        self.assertTrue(dictado.DEFAULTS["hud_enabled"])
        self.assertEqual(dictado.DEFAULTS["hud_position"], "bottom-center")
        self.assertFalse(dictado.DEFAULTS["hud_always_visible"])
        self.assertIsNone(dictado.DEFAULTS["hud_x"])
        self.assertIsNone(dictado.DEFAULTS["hud_y"])
        self.assertEqual(dictado.DEFAULTS["hud_anchor"], "left")
        self.assertIsNone(dictado.DEFAULTS["hud_right_x"])
        self.assertFalse(dictado.DEFAULTS["start_minimized"])
        self.assertIn("custom", app_hud.HUD_POSITIONS)

    def test_format_elapsed(self):
        self.assertEqual(app_hud.format_elapsed(0), "0:00")
        self.assertEqual(app_hud.format_elapsed(5), "0:05")
        self.assertEqual(app_hud.format_elapsed(65.9), "1:05")
        self.assertEqual(app_hud.format_elapsed(-2), "0:00")

    def test_normalize_rms_level(self):
        self.assertEqual(app_hud.normalize_rms_level(0.0), 0.0)
        self.assertEqual(app_hud.normalize_rms_level(-0.1), 0.0)
        low = app_hud.normalize_rms_level(0.01)
        mid = app_hud.normalize_rms_level(0.09)
        self.assertGreater(low, 0.0)
        self.assertGreater(mid, low)
        self.assertEqual(app_hud.normalize_rms_level(0.5), 1.0)
        self.assertEqual(app_hud.normalize_rms_level(10.0), 1.0)

    def test_compute_hud_geometry_positions_offsets_and_clamping(self):
        wa = (1920, 30, 1000, 600)
        self.assertEqual(app_hud.compute_hud_geometry(wa, 200, 40, "bottom-center", margin=28), (2320, 562))
        self.assertEqual(app_hud.compute_hud_geometry(wa, 200, 40, "top-center", margin=28), (2320, 58))
        self.assertEqual(app_hud.compute_hud_geometry(wa, 200, 40, "top-right", margin=28), (2692, 58))
        self.assertEqual(app_hud.compute_hud_geometry(wa, 200, 40, "bottom-right", margin=28), (2692, 562))
        # Invalid position falls back to bottom-center
        self.assertEqual(app_hud.compute_hud_geometry(wa, 200, 40, "invalid", margin=28), (2320, 562))
        # Clamping when HUD exceeds workarea
        self.assertEqual(app_hud.compute_hud_geometry((100, 50, 150, 30), 200, 40, "bottom-right", margin=28), (100, 50))

    def test_compute_hud_geometry_custom_position_and_expansion_clamp(self):
        wa = (0, 0, 1920, 1080)
        self.assertEqual(app_hud.HUD_ACTIVE_WIDTH, 360)
        self.assertEqual(app_hud.HUD_ACTIVE_HEIGHT, 42)
        # Valid dragged position
        self.assertEqual(
            app_hud.compute_hud_geometry(wa, 80, 32, "custom", custom_pos=(500, 200)),
            (500, 200),
        )
        # Expanding from compact idle pill near right/bottom edge clamps within workarea
        self.assertEqual(
            app_hud.compute_hud_geometry(
                wa, app_hud.HUD_ACTIVE_WIDTH, app_hud.HUD_ACTIVE_HEIGHT,
                "custom", custom_pos=(1820, 1060),
            ),
            (1560, 1038),
        )
        # Missing custom coordinates fall back to bottom-center
        self.assertEqual(
            app_hud.compute_hud_geometry(
                wa, app_hud.HUD_ACTIVE_WIDTH, app_hud.HUD_ACTIVE_HEIGHT,
                "custom", margin=28, custom_pos=(None, None),
            ),
            (780, 1010),
        )

    def test_compute_hud_geometry_right_anchor_preserves_right_edge(self):
        wa = (0, 0, 1920, 1080)
        # Expand to active size (360x42) anchored on right edge 1892
        self.assertEqual(
            app_hud.compute_hud_geometry(
                wa, app_hud.HUD_ACTIVE_WIDTH, app_hud.HUD_ACTIVE_HEIGHT,
                "custom", custom_pos=(1892, 500), anchor="right",
            ),
            (1532, 500),
        )
        # Shrink back to compact idle (84x32) keeping right edge at 1892
        self.assertEqual(
            app_hud.compute_hud_geometry(
                wa, 84, 32,
                "custom", custom_pos=(1892, 500), anchor="right",
            ),
            (1808, 500),
        )
        # Clamp cleanly to left edge when right anchor is too close to left side
        self.assertEqual(
            app_hud.compute_hud_geometry(
                wa, app_hud.HUD_ACTIVE_WIDTH, app_hud.HUD_ACTIVE_HEIGHT,
                "custom", custom_pos=(100, 500), anchor="right",
            ),
            (0, 500),
        )

    def test_recorder_vad_emits_on_level(self):
        levels = []
        raw_tone = (np.full(512, 16384, dtype="<i2")).tobytes()
        chunks = iter([raw_tone, None])
        rec = app_audio.RecorderVAD(dict(dictado.DEFAULTS), on_level=levels.append)
        with patch.object(rec, "_leer_bloque", side_effect=lambda: next(chunks)):
            blocks = list(rec._bloques_del_mic())
        self.assertEqual(len(blocks), 1)
        self.assertEqual(len(levels), 1)
        self.assertAlmostEqual(levels[0], 0.5, places=2)

    def test_recorder_vad_ignores_on_level_errors(self):
        raw_tone = (np.full(512, 8192, dtype="<i2")).tobytes()
        chunks = iter([raw_tone, None])

        def boom(_lvl):
            raise RuntimeError("ui gone")

        rec = app_audio.RecorderVAD(dict(dictado.DEFAULTS), on_level=boom)
        with patch.object(rec, "_leer_bloque", side_effect=lambda: next(chunks)):
            blocks = list(rec._bloques_del_mic())
        self.assertEqual(len(blocks), 1)


if __name__ == "__main__":
    unittest.main()
