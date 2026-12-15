"""Unreleased Settings tabs tests.

The layout change is deliberately behavior-preserving: these tests
prove where every major control lives, that the old window-wide
Settings scroll is gone, and that the existing saves, validation
callbacks, refresh, geometry, and routes still work. Validators are
faked at the keycheck seam; no real key, token, or network call is
used.
"""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent

from skullpt import __version__  # noqa: E402
from skullpt import settings as settings_mod  # noqa: E402
from skullpt import tokenfile  # noqa: E402

try:
    from PySide6 import QtCore, QtTest, QtWidgets  # noqa: E402

    from skullpt import qtdesign, qtwindows  # noqa: E402
    from skullpt.jobs import Job  # noqa: E402

    HAS_QT = True
except ImportError:
    HAS_QT = False


class _FakeBench:
    def __init__(self, workspace: Path):
        self.workspace = workspace
        self.refreshed = 0
        self.opened: list[str] = []
        self.actions: list[tuple[str, dict]] = []
        self.logged: list[tuple[str, str]] = []

    def do_action(self, action: str, payload: dict):
        self.actions.append((action, dict(payload)))
        return {"ok": True, "detail": "done"}

    def refresh(self) -> None:
        self.refreshed += 1

    def _open_window(self, name: str) -> None:
        self.opened.append(name)

    def _log(self, who: str, text: str) -> None:
        self.logged.append((who, text))


def _missing_status() -> dict:
    return {
        "blender": False,
        "image_engine": False,
        "image_model": False,
        "gemini_key": False,
        "groq_key": False,
        "ollama": False,
        "ollama_server": False,
        "ollama_model": False,
        "hf_token": False,
        "character_studio": False,
    }


@unittest.skipUnless(HAS_QT, "PySide6 not installed")
class _QtCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._app = (QtWidgets.QApplication.instance()
                    or QtWidgets.QApplication([]))
        qtdesign.apply_theme(cls._app)

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.ws = Path(self.tmp.name) / "workspace"
        (self.ws / "jobs").mkdir(parents=True)
        (self.ws / "library").mkdir()
        self.bench = _FakeBench(self.ws)
        self.status = _missing_status()
        self._windows = []
        self._status_patch = mock.patch.object(
            qtwindows.bench_mod, "engine_status",
            side_effect=lambda _workspace: dict(self.status))
        self._status_patch.start()
        self._toast_patch = mock.patch.object(
            qtwindows.Toast, "show_toast")
        self._toast = self._toast_patch.start()

    def tearDown(self):
        for window in self._windows:
            window.close()
        self._app.processEvents()
        self._toast_patch.stop()
        self._status_patch.stop()
        self.tmp.cleanup()

    def _track(self, window):
        self._windows.append(window)
        return window

    def _settings(self, *, show: bool = False):
        window = self._track(qtwindows.SettingsWindow(self.bench, self.ws))
        if show:
            window.resize(1366, 768)
            window.show()
            self._pump(200)
        return window

    def _pump(self, ms: int = 100) -> None:
        self._app.processEvents()
        QtTest.QTest.qWait(ms)
        self._app.processEvents()

    def _wait_for(self, condition, timeout_ms: int = 5000) -> bool:
        deadline = QtCore.QDeadlineTimer(timeout_ms)
        while not condition():
            if deadline.hasExpired():
                return False
            QtTest.QTest.qWait(25)
            self._app.processEvents()
        return True

    def _button(self, window, text: str):
        matches = [button for button in
                   window.findChildren(QtWidgets.QPushButton)
                   if button.text() == text]
        self.assertEqual(len(matches), 1, text)
        return matches[0]

    def _label(self, window, text: str):
        matches = [label for label in
                   window.findChildren(QtWidgets.QLabel)
                   if label.text() == text]
        self.assertEqual(len(matches), 1, text)
        return matches[0]

    def _assert_only_in_tab(self, tabs, widget, expected: int) -> None:
        homes = [index for index in range(tabs.count())
                 if tabs.widget(index).isAncestorOf(widget)]
        self.assertEqual(homes, [expected], repr(widget))


class SettingsTabLayoutTests(_QtCase):
    def test_tab_names_order_and_first_visible_tab(self):
        window = self._settings()
        tabs = window._tabs
        self.assertEqual(tabs.objectName(), "settingsTabs")
        self.assertEqual(
            [tabs.tabText(i) for i in range(tabs.count())],
            ["Engines", "Keys", "Render", "Workspace"])
        self.assertEqual(tabs.currentIndex(), 0)
        self.assertEqual(
            [tabs.widget(i).objectName() for i in range(tabs.count())],
            ["settingsEnginesTab", "settingsKeysTab",
             "settingsRenderTab", "settingsWorkspaceTab"])

    def test_every_major_control_lives_in_its_tab(self):
        window = self._settings()
        tabs = window._tabs

        engines = [self._label(window, "Engines"), window._setup_btn,
                   *window._engine_labels.values()]
        keys = [
            self._label(window, "Gemini key"),
            self._label(window, "Groq key"),
            self._label(window, "Hugging Face token"),
            window._key_fields["gemini"], window._key_fields["groq"],
            window._key_statuses["gemini"], window._key_statuses["groq"],
            window._key_save_buttons["gemini"],
            window._key_save_buttons["groq"],
            self._button(window, "Clear Gemini key"),
            self._button(window, "Clear Groq key"),
            self._button(window, "Get a Gemini key (opens your browser)"),
            self._button(window, "Get a Groq key (opens your browser)"),
            window._token_field, window._token_save_btn,
            window._token_clear_btn, window._token_status,
        ]
        render = [
            self._label(window, "Render settings"),
            self._label(window, "Build check"),
            window._engine_combo, window._res_spin,
            window._samples_spin, window._denoise_check,
            window._tier_combo, window._last_engine_label,
            window._critic_check,
        ]
        workspace = [
            self._label(window, "Workspace"), self._label(window, "Backup"),
            window._workspace_label, window._folder_btn, window._backup_btn,
        ]
        for expected, widgets in enumerate(
                (engines, keys, render, workspace)):
            for widget in widgets:
                self._assert_only_in_tab(tabs, widget, expected)

    def test_old_single_all_settings_scroll_is_gone(self):
        window = self._settings()
        self.assertNotIsInstance(
            window.centralWidget(), QtWidgets.QScrollArea)
        scrolls = window.findChildren(QtWidgets.QScrollArea)
        self.assertEqual(len(scrolls), 4)
        self.assertEqual(
            {scroll.objectName() for scroll in scrolls},
            {"settingsEnginesTab", "settingsKeysTab",
             "settingsRenderTab", "settingsWorkspaceTab"})
        representatives = (
            window._setup_btn, window._key_fields["gemini"],
            window._engine_combo, window._backup_btn)
        for scroll in scrolls:
            self.assertEqual(
                sum(scroll.isAncestorOf(widget)
                    for widget in representatives), 1,
                scroll.objectName())
            self.assertEqual(
                scroll.horizontalScrollBarPolicy(),
                QtCore.Qt.ScrollBarAlwaysOff)

    def test_each_tab_fits_1366_by_768_without_scrolling(self):
        window = self._settings(show=True)
        representatives = (
            window._setup_btn, window._token_status,
            window._critic_check, window._backup_btn)
        for index in range(window._tabs.count()):
            window._tabs.setCurrentIndex(index)
            self._pump(100)
            scroll = window._tabs.widget(index)
            self.assertEqual(scroll.verticalScrollBar().maximum(), 0,
                             window._tabs.tabText(index))
            self.assertEqual(scroll.horizontalScrollBar().maximum(), 0,
                             window._tabs.tabText(index))
            self.assertTrue(representatives[index].isVisible(),
                            window._tabs.tabText(index))

    def test_keyboard_moves_tabs_and_focus_reaches_key_field(self):
        window = self._settings(show=True)
        window.activateWindow()
        tab_bar = window._tabs.tabBar()
        self.assertNotEqual(tab_bar.focusPolicy(), QtCore.Qt.NoFocus)
        tab_bar.setFocus(QtCore.Qt.OtherFocusReason)
        self._pump(50)
        self.assertTrue(tab_bar.hasFocus())
        QtTest.QTest.keyClick(tab_bar, QtCore.Qt.Key_Right)
        self._pump(50)
        self.assertEqual(window._tabs.currentIndex(), 1)

        field = window._key_fields["gemini"]
        field.setFocus(QtCore.Qt.OtherFocusReason)
        self._pump(50)
        self.assertTrue(field.hasFocus())

    def test_refresh_updates_hidden_and_visible_tabs_without_moving(self):
        window = self._settings()
        window._tabs.setCurrentIndex(1)
        self.status["blender"] = True
        self.status["gemini_key"] = True
        window.refresh()
        self.assertEqual(window._tabs.currentIndex(), 1)
        self.assertEqual(window._engine_labels["blender"].text(), "Ready")
        self.assertEqual(
            window._key_statuses["gemini"].text(),
            "Gemini key set in the environment.")
        self.assertIn("Keys tab",
                      window._engine_labels["groq_key"].text())
        self.assertNotIn("below",
                         window._engine_labels["hf_token"].text())

    def test_geometry_memory_still_uses_settings_window_key(self):
        settings = QtCore.QSettings("BrokeNBored", "SKULLPT")
        key = "SettingsWindow/geometry"
        old = settings.value(key)
        probe = QtWidgets.QWidget()
        probe.resize(1000, 600)
        settings.setValue(key, probe.saveGeometry())
        try:
            window = qtwindows.SettingsWindow(self.bench, self.ws)
            try:
                self.assertGreaterEqual(window.width(), 990)
                self.assertGreaterEqual(window.height(), 590)
                self.assertEqual(window._geometry_key, "SettingsWindow")
            finally:
                window.close()
        finally:
            probe.close()
            if old is None:
                settings.remove(key)
            else:
                settings.setValue(key, old)


class SettingsTabBehaviorTests(_QtCase):
    def test_render_settings_and_build_switch_load_and_save(self):
        settings_mod.save_settings(self.ws, {
            **settings_mod.DEFAULTS,
            "render_engine": "cycles",
            "render_resolution_px": 1024,
            "render_samples": 64,
            "render_denoise": True,
            "material_tier": "final",
            "critic_reference_check": False,
        })
        window = self._settings()
        self.assertEqual(window._engine_combo.currentData(), "cycles")
        self.assertEqual(window._res_spin.value(), 1024)
        self.assertEqual(window._samples_spin.value(), 64)
        self.assertTrue(window._denoise_check.isChecked())
        self.assertEqual(window._tier_combo.currentData(), "final")
        self.assertFalse(window._critic_check.isChecked())

        window._tabs.setCurrentIndex(2)
        window._engine_combo.setCurrentIndex(
            window._engine_combo.findData("eevee"))
        window._res_spin.setValue(768)
        window._samples_spin.setValue(32)
        window._denoise_check.setChecked(False)
        window._tier_combo.setCurrentIndex(
            window._tier_combo.findData("draft"))
        window._critic_check.setChecked(True)

        saved = settings_mod.load_settings(self.ws)
        self.assertEqual(saved["render_engine"], "eevee")
        self.assertEqual(saved["render_resolution_px"], 768)
        self.assertEqual(saved["render_samples"], 32)
        self.assertFalse(saved["render_denoise"])
        self.assertEqual(saved["material_tier"], "draft")
        self.assertTrue(saved["critic_reference_check"])

    def test_keys_are_masked_stripped_validated_saved_and_cleared(self):
        window = self._settings()
        window._tabs.setCurrentIndex(1)
        cases = (
            ("gemini", "validate_gemini_key", "not-a-real-gemini-value",
             "Clear Gemini key"),
            ("groq", "validate_groq_key", "not-a-real-groq-value",
             "Clear Groq key"),
        )
        for kind, validator_name, value, clear_text in cases:
            field = window._key_fields[kind]
            self.assertEqual(field.echoMode(), QtWidgets.QLineEdit.Password)
            field.setText(f"  {value}  ")
            with mock.patch.object(
                    qtwindows.keycheck, validator_name,
                    return_value=(True, "ok")) as validate:
                window._key_save_buttons[kind].click()
                self.assertTrue(
                    self._wait_for(lambda: tokenfile.has_key(kind, self.ws)),
                    kind)
                self.assertTrue(
                    self._wait_for(
                        lambda: window._key_save_buttons[kind].isEnabled()),
                    kind)
            validate.assert_called_once_with(value)
            self.assertEqual(tokenfile.load_key(kind, self.ws), value)
            self.assertEqual(field.text(), "")
            self.assertIn("saved", window._key_statuses[kind].text().lower())

            self._button(window, clear_text).click()
            self.assertFalse(tokenfile.has_key(kind, self.ws))
            self.assertIn("No ", window._key_statuses[kind].text())

    def test_invalid_key_callback_reports_and_saves_nothing(self):
        window = self._settings()
        window._tabs.setCurrentIndex(1)
        window._key_fields["groq"].setText("  not-a-real-value  ")
        with mock.patch.object(
                qtwindows.keycheck, "validate_groq_key",
                return_value=(False, "That key did not work.")) as validate:
            window._key_save_buttons["groq"].click()
            self.assertTrue(self._wait_for(
                lambda: window._key_statuses["groq"].text()
                == "That key did not work."))
        validate.assert_called_once_with("not-a-real-value")
        self.assertFalse(tokenfile.has_key("groq", self.ws))
        self.assertTrue(window._key_save_buttons["groq"].isEnabled())

    def test_token_is_masked_stripped_validated_saved_and_cleared(self):
        window = self._settings()
        window._tabs.setCurrentIndex(1)
        self.assertEqual(window._token_field.echoMode(),
                         QtWidgets.QLineEdit.Password)
        window._token_field.setText("  not-a-real-token  ")
        with mock.patch.object(
                qtwindows.keycheck, "validate_hf_token",
                return_value=(True, "ok")) as validate:
            window._token_save_btn.click()
            self.assertTrue(self._wait_for(
                lambda: tokenfile.has_token(self.ws)))
            self.assertTrue(self._wait_for(
                lambda: window._token_save_btn.isEnabled()))
        validate.assert_called_once_with("not-a-real-token")
        self.assertEqual(tokenfile.load_token(self.ws), "not-a-real-token")
        self.assertEqual(window._token_field.text(), "")
        self.assertEqual(window._token_status.text(), "Token saved.")

        window._token_clear_btn.click()
        self.assertFalse(tokenfile.has_token(self.ws))
        self.assertEqual(window._token_status.text(), "No token saved.")

    def test_invalid_token_callback_reports_and_saves_nothing(self):
        window = self._settings()
        window._token_field.setText("not-a-real-token")
        with mock.patch.object(
                qtwindows.keycheck, "validate_hf_token",
                return_value=(False, "That token did not work.")):
            window._token_save_btn.click()
            self.assertTrue(self._wait_for(
                lambda: window._token_status.text()
                == "That token did not work."))
        self.assertFalse(tokenfile.has_token(self.ws))
        self.assertTrue(window._token_save_btn.isEnabled())

    def test_setup_and_workspace_routes_are_unchanged(self):
        window = self._settings()
        window._setup_btn.click()
        self.assertEqual(self.bench.opened, ["setup"])

        chosen = Path(self.tmp.name) / "chosen-workspace"
        chosen.mkdir()
        fake_settings = mock.Mock()
        with mock.patch.object(
                QtWidgets.QFileDialog, "getExistingDirectory",
                return_value=str(chosen)) as dialog, \
                mock.patch.object(
                    qtwindows, "_settings", return_value=fake_settings):
            window._tabs.setCurrentIndex(3)
            window._folder_btn.click()
        dialog.assert_called_once()
        fake_settings.setValue.assert_called_once_with(
            "workspace", str(chosen))

    def test_backup_route_still_runs_in_worker_and_reenables(self):
        (self.ws / "settings.json").write_text("{}\n")
        window = self._settings()
        window._tabs.setCurrentIndex(3)
        dest = Path(self.tmp.name) / "workspace-backup.zip"
        with mock.patch.object(
                QtWidgets.QFileDialog, "getSaveFileName",
                return_value=(str(dest), "")):
            window._backup_btn.click()
            self.assertTrue(self._wait_for(dest.exists))
            self.assertTrue(self._wait_for(window._backup_btn.isEnabled))
        self.assertTrue(self.bench.logged)
        self.assertIn("Backed up", self.bench.logged[-1][1])


class RenderPanelTabTests(_QtCase):
    def _render_with_job(self):
        desc = json.loads(
            (ROOT / "examples" / "craft-stall.description.json").read_text())
        job = Job.create(self.ws / "jobs", desc)
        window = self._track(qtwindows.RenderWindow(self.bench, self.ws))
        window.resize(1366, 768)
        window.show()
        self._pump(200)
        window.set_job(job.dir.name)
        self._pump(200)
        return window, job

    def test_render_panel_tabs_controls_and_fit(self):
        window, _job = self._render_with_job()
        tabs = window._panel_tabs
        self.assertEqual(
            [tabs.tabText(i) for i in range(tabs.count())],
            ["Parts", "Renders", "Settings"])
        for widget in (
                window._parts_list, window._editor_note,
                *window._pos_spins, *window._size_spins,
                window._material_combo, window._dial_btn,
                window._bevel_spin, window._radius_spin,
                window._save_part_btn, window._preview_label):
            self._assert_only_in_tab(tabs, widget, 0)
        self._assert_only_in_tab(tabs, window._renders_empty, 1)
        for widget in (
                window._engine_combo, window._res_spin,
                window._samples_spin, window._denoise_check,
                window._tier_combo, window._save_render_btn,
                window._settings_note, window._bake_btn):
            self._assert_only_in_tab(tabs, widget, 2)

        for index in range(tabs.count()):
            tabs.setCurrentIndex(index)
            self._pump(100)
            scroll = tabs.widget(index)
            self.assertEqual(scroll.verticalScrollBar().maximum(), 0,
                             tabs.tabText(index))
            self.assertEqual(scroll.horizontalScrollBar().maximum(), 0,
                             tabs.tabText(index))
        tabs.setCurrentIndex(1)
        self._pump(50)
        self.assertTrue(window._renders_empty.isVisible())

    def test_viewport_part_pick_brings_editor_forward(self):
        window, _job = self._render_with_job()
        window._panel_tabs.setCurrentIndex(2)
        part_id = window._parts_list.item(0).text()
        window._on_part_selected(part_id)
        self.assertEqual(window._panel_tabs.currentIndex(), 0)
        self.assertEqual(window._selected_part, part_id)
        self.assertTrue(window._save_part_btn.isEnabled())

    def test_job_render_settings_save_route_is_unchanged(self):
        window, job = self._render_with_job()
        window._panel_tabs.setCurrentIndex(2)
        window._res_spin.setValue(768)
        window._save_render_btn.click()
        self.assertEqual(len(self.bench.actions), 1)
        action, payload = self.bench.actions[0]
        self.assertEqual(action, "render-settings")
        self.assertEqual(payload["job"], job.dir.name)
        self.assertEqual(payload["resolution_px"], 768)
        self.assertEqual(payload["engine"], "auto")
        self.assertEqual(payload["tier"], "balanced")


class SettingsTabsPaperworkTests(unittest.TestCase):
    def test_settings_tabs_ship_in_v120(self):
        changelog = (ROOT / "CHANGELOG.md").read_text()
        self.assertEqual(__version__, "1.20")
        self.assertIn("### Settings tabs", changelog)
        self.assertIn("### P2-14 parts physics", changelog)
        self.assertLess(changelog.index("## v1.20"),
                        changelog.index("### Settings tabs"))
        self.assertLess(changelog.index("### Settings tabs"),
                        changelog.index("## v1.19"))

    def test_help_and_docs_name_the_tabs(self):
        readme = (ROOT / "README.md").read_text()
        design = (ROOT / "DESIGN.md").read_text()
        for text in (readme, design):
            self.assertIn("Engines", text)
            self.assertIn("Keys", text)
            self.assertIn("Workspace", text)
        if HAS_QT:
            self.assertIn("Settings</b> has four", qtwindows._HELP_HTML)
            self.assertIn("Settings Keys tab", qtwindows._HELP_HTML)
            self.assertIn("Settings Render tab", qtwindows._HELP_HTML)
            self.assertIn("Settings\nWorkspace tab", qtwindows._HELP_HTML)


if __name__ == "__main__":
    unittest.main()
