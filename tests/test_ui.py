"""UI contracts: typed intents, transcript display, and backend feedback."""

import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import unittest

from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QWheelEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QAbstractSpinBox, QComboBox, QLabel

from buddy.config import Settings
from buddy.ui import BuddyWindow, SelectionComboBox
from buddy.permissions import BASIC_TASKS, DEFAULT_ALLOWED_BASIC_TASKS
from buddy import __version__


class BuddyWindowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.settings = Settings()
        self.window = BuddyWindow(self.settings)

    def tearDown(self):
        self.window.close()
        self.window.deleteLater()
        self.app.processEvents()

    def test_typed_tasks_submit_only_on_run_and_busy_prevents_duplicates(self):
        submitted = []
        self.window.run_requested.connect(submitted.append)
        self.window.task_input.setPlainText("Open Calculator")
        self.assertEqual(submitted, [])
        self.window.run_button.click()
        self.assertEqual(submitted, ["Open Calculator"])
        self.window.set_busy(True)
        self.window.run_button.click()
        self.assertEqual(len(submitted), 1)

    def test_transcript_display_preserves_tab_focus_and_execution_status(self):
        submitted = []
        self.window.run_requested.connect(submitted.append)
        settings_index = next(index for index in range(self.window.tabs.count())
                              if self.window.tabs.tabText(index) == "Settings")
        self.window.tabs.setCurrentIndex(settings_index)
        self.window.show()
        self.window.activateWindow()
        self.window.cloud_model_input.setFocus()
        self.app.processEvents()
        self.assertIs(self.app.focusWidget(), self.window.cloud_model_input)
        self.window.set_status("Opening Chrome…")

        self.window.set_transcript("Open Chrome")
        self.app.processEvents()

        self.assertEqual(self.window.task_input.toPlainText(), "Open Chrome")
        self.assertEqual(self.window.tabs.currentIndex(), settings_index)
        self.assertIs(self.app.focusWidget(), self.window.cloud_model_input)
        self.assertEqual(submitted, [])  # The controller owns spoken task dispatch.
        self.assertEqual(self.window.status_label.text(), "Opening Chrome…")

    def test_backend_audio_state_does_not_repeat_intent(self):
        recording = []
        live = []
        self.window.recording_requested.connect(recording.append)
        self.window.realtime_requested.connect(live.append)
        self.window.record_button.click()
        self.assertEqual(recording, [True])
        self.window.set_recording(True)
        self.window.set_recording(False)
        self.assertEqual(recording, [True])
        self.window.live_button.click()
        self.assertEqual(live, [True])
        self.window.set_realtime(True)
        self.assertFalse(self.window.record_button.isEnabled())
        self.window.set_realtime(False)
        self.assertEqual(live, [True])
        self.assertTrue(self.window.record_button.isEnabled())

    def test_selectors_mirror_and_settings_are_copied(self):
        changed = []
        self.window.settings_changed.connect(changed.append)
        self.window.set_devices([{"id": 3, "name": "Desk mic"}])
        self.window.microphone_combo.setCurrentIndex(1)
        self.assertEqual(self.window.settings_microphone_combo.currentData(), 3)
        self.assertEqual(changed[-1].microphone, 3)
        self.window.settings_voice_provider_combo.setCurrentIndex(1)
        self.assertEqual(self.window.voice_provider_combo.currentData(), "cloud")
        self.assertEqual(changed[-1].voice_provider, "cloud")
        self.assertEqual(self.settings.microphone, -1)
        self.assertEqual(self.settings.voice_provider, "local")

    def test_backend_lists_do_not_emit_setting_changes(self):
        changed = []
        self.window.settings_changed.connect(changed.append)
        self.window.set_model_list(["qwen3.5:9b", "other:latest"])
        self.window.set_devices([{"id": 2, "name": "Mic"}])
        self.assertEqual(changed, [])
        self.assertEqual(self.window.local_model_combo.currentText(), "qwen3.5:9b")

    def test_approval_click_is_single_and_details_are_literal(self):
        approved = []
        self.window.approval_requested.connect(approved.append)
        self.window.show_approval({"action": "type_text", "args": {"text": "<secret>"}, "explanation": "Write text."})
        self.assertIn("<secret>", self.window.approval_details.toPlainText())
        self.window.approve_button.click()
        self.window.approve_button.click()
        self.assertEqual(approved, [True])
        self.window.clear_approval()
        self.assertTrue(self.window.approval_card.isHidden())

    def test_messages_display_literal_untrusted_markup(self):
        self.window.append_message("User", "<img src='https://example.com/private'>")
        self.assertIn("<img src=", self.window.conversation_view.toPlainText())

    def test_workflow_intent_uses_selected_name(self):
        saved = []
        replayed = []
        self.window.workflow_save_requested.connect(saved.append)
        self.window.workflow_run_requested.connect(replayed.append)
        self.window.workflow_name_input.setText("Morning setup")
        self.window.workflow_save_button.click()
        self.window.set_workflows(["Morning setup"])
        self.window.workflow_run_button.click()
        self.assertEqual(saved, ["Morning setup"])
        self.assertEqual(replayed, ["Morning setup"])

    def test_version_is_visible_and_runtime_is_managed(self):
        self.assertEqual(self.window.version_label.text(), f"v{__version__}")
        self.assertIn(__version__, self.window.windowTitle())
        self.assertTrue(self.window.ollama_url_input.isReadOnly())
        self.assertIsNone(self.window.findChild(type(self.window.run_button), "ollama_install_button"))
        self.window.set_runtime_status("Bundled runtime ready")
        self.assertEqual(self.window.runtime_status_label.text(), "Bundled runtime ready")

    def test_api_test_requires_key_and_invalidates_on_edit(self):
        requested = []
        self.window.api_test_requested.connect(requested.append)
        self.assertFalse(self.window.api_test_button.isEnabled())
        self.assertTrue(self.window.api_test_button.isHidden())
        self.window.api_key_input.setText("test-session-key")
        self.assertTrue(self.window.api_test_button.isEnabled())
        self.assertFalse(self.window.api_test_button.isHidden())
        self.window.api_test_button.click()
        self.assertEqual(requested, ["test-session-key"])
        self.assertEqual(self.window._api_test_state, "pending")
        self.assertFalse(self.window.api_test_button.isEnabled())
        self.window.api_test_button.click()
        self.assertEqual(len(requested), 1)
        self.window.set_api_test_state("success", "Credentials accepted; inference not tested.")
        self.assertTrue(self.window.api_test_button.isEnabled())
        self.window.api_key_input.setText("different-session-key")
        self.assertEqual(self.window._api_test_state, "idle")
        self.assertIn("Key changed", self.window.api_test_status_label.text())
        self.window.api_key_input.clear()
        self.assertTrue(self.window.api_test_button.isHidden())
        self.assertEqual(self.settings.api_key, "")

    def test_api_result_is_literal_and_redacts_key(self):
        self.window.api_key_input.setText("test-session-key")
        self.window.set_api_test_state("failure", "<b>test-session-key rejected</b>")
        self.assertEqual(self.window.api_test_status_label.text(), "<b>[API key] rejected</b>")
        self.assertEqual(self.window._api_test_state, "error")

    def test_catalog_labels_do_not_enter_settings_or_downloads(self):
        changed = []
        downloads = []
        self.window.settings_changed.connect(changed.append)
        self.window.model_download_requested.connect(downloads.append)
        self.window.set_model_catalog([
            {"name": "qwen3.5:9b", "installed": True},
            {"name": "qwen3.5:4b", "installed": False, "recommended": True},
        ])
        self.assertEqual(changed, [])
        self.assertIn("Ready", self.window.local_model_combo.itemText(0))
        self.assertIn("Not downloaded", self.window.local_model_combo.itemText(1))
        self.assertEqual(self.window.local_model_combo.itemData(1), "qwen3.5:4b")
        self.window.local_model_combo.setCurrentIndex(1)
        self.assertEqual(changed[-1].local_model, "qwen3.5:4b")
        self.window.model_download_button.click()
        self.assertEqual(downloads, ["qwen3.5:4b"])
        self.window.local_model_combo.setCurrentText("my-custom-model:latest")
        self.assertEqual(changed[-1].local_model, "my-custom-model:latest")
        self.window.set_model_catalog([{"name": "qwen3.5:9b", "installed": True}])
        self.assertEqual(self.window.local_model_combo.currentText(), "my-custom-model:latest")

    def test_speech_catalog_uses_raw_model_names(self):
        requested = []
        self.window.whisper_download_requested.connect(requested.append)
        self.window.set_whisper_models([
            {"name": "small.en", "installed": True},
            {"name": "large-v3-turbo", "installed": False},
        ])
        self.window.whisper_model_combo.setCurrentIndex(1)
        self.window.whisper_download_button.click()
        self.assertEqual(requested, ["large-v3-turbo"])
        self.assertEqual(self.window.settings.whisper_model, "large-v3-turbo")

    def test_numeric_download_progress_and_durable_outcomes(self):
        self.window.set_download_state({"kind": "planner", "model": "qwen3.5:9b", "state": "downloading", "status": "Fetching weights", "completed": 25, "total": 100})
        label, progress = self.window._download_widgets["planner"]
        self.assertEqual(progress.value(), 25)
        self.assertIn("25 B / 100 B", label.text())
        self.assertFalse(self.window.model_download_button.isEnabled())
        self.assertTrue(self.window.whisper_download_button.isEnabled())
        self.assertIn("Downloading", self.window.local_model_combo.currentText())
        self.window.set_model_catalog([{"name": "qwen3.5:9b", "installed": False}])
        self.assertIn("Downloading", self.window.local_model_combo.currentText())
        self.window.set_download_state({"kind": "planner", "model": "qwen3.5:9b", "state": "ready", "status": "Download complete"})
        self.assertEqual(progress.value(), 100)
        self.assertIn("Download complete", label.text())
        self.assertFalse(label.isHidden())
        self.assertIn("Ready", self.window.local_model_combo.currentText())
        self.assertTrue(self.window.model_download_button.isEnabled())
        self.window.set_download_state({"kind": "speech", "model": "small.en", "state": "error", "status": "Connection interrupted"})
        self.assertIn("Connection interrupted", self.window._download_widgets["speech"][0].text())
        self.assertEqual(self.window._download_widgets["speech"][1].format(), "Failed")
        self.assertTrue(self.window.whisper_download_button.isEnabled())
        self.assertIn("Download complete", label.text())

    def test_unknown_size_and_runtime_progress(self):
        self.window.set_download_state({"kind": "runtime", "state": "downloading", "status": "Preparing runtime"})
        self.assertEqual(self.window._download_widgets["runtime"][1].maximum(), 0)
        self.window.set_download_state({"kind": "runtime", "state": "ready", "status": "Runtime ready"})
        self.assertEqual(self.window._download_widgets["runtime"][1].value(), 100)
        self.assertEqual(self.window.runtime_status_label.text(), "Runtime ready")

    @staticmethod
    def wheel(widget, delta=-120):
        position = widget.rect().center()
        event = QWheelEvent(QPointF(position), QPointF(widget.mapToGlobal(position)),
                            QPoint(), QPoint(0, delta), Qt.MouseButton.NoButton,
                            Qt.KeyboardModifier.NoModifier, Qt.ScrollPhase.NoScrollPhase, False)
        QApplication.sendEvent(widget, event)
        return event

    def test_every_closed_selector_ignores_wheel_even_when_focused(self):
        self.window.set_workflows(["One", "Two", "Three"])
        self.window.set_devices([{"id": 1, "name": "One"}, {"id": 2, "name": "Two"}])
        self.window.set_model_catalog([{"name": "qwen3.5:9b", "installed": True},
                                       {"name": "other:latest", "installed": False}])
        self.window.show()
        selectors = self.window.findChildren(QComboBox)
        self.assertGreaterEqual(len(selectors), 10)
        self.assertEqual(self.window.findChildren(QAbstractSpinBox), [])
        changed = []
        self.window.settings_changed.connect(changed.append)
        for selector in selectors:
            with self.subTest(selector=selector.objectName()):
                self.assertIsInstance(selector, SelectionComboBox)
                settings_tab = self.window.tabs.widget(1)
                self.window.tabs.setCurrentIndex(1 if settings_tab.isAncestorOf(selector) else 0)
                selector.setFocus()
                self.app.processEvents()
                initial = (selector.currentIndex(), selector.currentText(), selector.currentData())
                self.wheel(selector, -120)
                self.wheel(selector, 120)
                self.assertEqual((selector.currentIndex(), selector.currentText(), selector.currentData()), initial)
                if selector.isEditable():
                    selector.lineEdit().setFocus()
                    self.wheel(selector.lineEdit(), -120)
                    self.wheel(selector.lineEdit(), 120)
                    self.assertEqual((selector.currentIndex(), selector.currentText(), selector.currentData()), initial)
        self.assertEqual(changed, [])

    def test_open_dropdown_scrolls_and_explicit_item_click_selects(self):
        self.window.show()
        self.window.tabs.setCurrentIndex(1)
        selector = self.window.max_steps_combo
        self.window.tabs.widget(1).ensureWidgetVisible(selector)
        selector.setMaxVisibleItems(6)
        selector.view().setFixedHeight(150)
        selector.showPopup()
        self.app.processEvents()
        view = selector.view()
        self.assertTrue(view.isVisible())
        scrollbar = view.verticalScrollBar()
        self.assertGreater(scrollbar.maximum(), 0)
        scrollbar.setValue(0)
        original = selector.currentData()
        self.wheel(view.viewport(), -120)
        self.app.processEvents()
        self.assertGreater(scrollbar.value(), 0)
        self.assertEqual(selector.currentData(), original)
        target = view.model().index(17, 0)
        view.scrollTo(target)
        self.app.processEvents()
        QTest.mouseClick(view.viewport(), Qt.MouseButton.LeftButton,
                         Qt.KeyboardModifier.NoModifier, view.visualRect(target).center())
        self.app.processEvents()
        self.assertEqual(selector.currentData(), 18)
        self.assertEqual(self.window.settings.max_steps, 18)
        self.assertFalse(view.isVisible())

    def test_closed_and_editable_selectors_let_settings_page_scroll(self):
        self.window.show()
        self.window.tabs.setCurrentIndex(1)
        self.app.processEvents()
        scroll = self.window.tabs.widget(1)
        scrollbar = scroll.verticalScrollBar()
        for target in (self.window.planner_provider_combo, self.window.local_model_combo.lineEdit(),
                       self.window.whisper_model_combo.lineEdit()):
            with self.subTest(field=target.objectName() or target.parentWidget().objectName()):
                scrollbar.setValue(0)
                scroll.ensureWidgetVisible(target)
                target.setFocus()
                self.app.processEvents()
                previous = scrollbar.value()
                settings = self.window.settings
                position = self.window.mapFromGlobal(target.mapToGlobal(target.rect().center()))
                # QTest injects through QWindow, following genuine wheel routing to
                # the child widget and then its enclosing scroll viewport.
                QTest.wheelEvent(self.window.windowHandle(), position, QPoint(0, -120))
                self.app.processEvents()
                self.assertGreater(scrollbar.value(), previous)
                self.assertEqual(self.window.settings, settings)

    def test_steps_dropdown_preserves_existing_custom_positive_value(self):
        window = BuddyWindow(Settings(max_steps=80))
        try:
            self.assertEqual(window.max_steps_combo.currentData(), 80)
            self.assertEqual(window.max_steps_combo.itemData(window.max_steps_combo.findData(80)), 80)
            window.max_steps_combo.setCurrentIndex(window.max_steps_combo.findData(12))
            self.assertEqual(window.settings.max_steps, 12)
        finally:
            window.close()
            window.deleteLater()

    def test_key_edits_apply_immediately_and_clearing_removes_value(self):
        changed = []
        self.window.settings_changed.connect(changed.append)
        self.window.api_key_input.setText("securely-stored-test-key")
        self.assertEqual(changed[-1].api_key, "securely-stored-test-key")
        self.assertEqual(self.window.settings.api_key, "securely-stored-test-key")
        self.window.api_key_input.clear()
        self.assertEqual(changed[-1].api_key, "")
        hint = self.window.findChild(QLabel, "api_key_storage_hint").text()
        self.assertIn("Windows account", hint)
        self.assertIn("kept across upgrades", hint)
        self.assertIn("remove the saved key", hint)
        self.assertNotIn("session", self.window.api_key_input.placeholderText())

    def test_close_applies_field_edit_without_editing_finished(self):
        changed = []
        self.window.settings_changed.connect(changed.append)
        self.window.api_key_input.setText("close-edit-test-key")
        self.window.cloud_model_input.setText("edited-cloud-model")
        self.window.close()
        self.assertEqual(changed[-1].api_key, "close-edit-test-key")
        self.assertEqual(changed[-1].cloud_model, "edited-cloud-model")

    def test_storage_feedback_is_separate_plain_text_and_redacts_key(self):
        self.window.api_key_input.setText("storage-test-secret")
        self.assertEqual(self.window._key_storage_state, "pending")
        self.window.set_api_test_state("success", "API credentials accepted.")
        for state in ("idle", "pending", "saved", "cleared", "error"):
            with self.subTest(state=state):
                self.window.set_key_storage_state(state, "<b>storage-test-secret " + state + "</b>")
                self.assertEqual(self.window._key_storage_state, state)
                self.assertEqual(self.window.api_key_storage_status_label.property("state"), state)
                self.assertEqual(self.window.api_key_storage_status_label.text(), "<b>[API key] " + state + "</b>")
                self.assertEqual(self.window.api_key_storage_status_label.textFormat(), Qt.TextFormat.PlainText)
                self.assertEqual(self.window._api_test_state, "success")
        self.window.set_key_storage_state("error", "Windows secure storage unavailable; key not saved.")
        self.assertIn("not saved", self.window.api_key_storage_status_label.text())
        self.assertFalse(self.window.api_key_storage_status_label.isHidden())

    def test_allowed_tasks_tab_uses_catalog_and_preserves_settings_tab_index(self):
        self.assertEqual([self.window.tabs.tabText(index) for index in range(self.window.tabs.count())],
                         ["Assistant", "Settings", "Allowed Tasks"])
        self.assertEqual(self.window.tabs.widget(1).objectName(), "settings_scroll")
        self.assertEqual(self.window.tabs.widget(2).objectName(), "allowed_tasks_scroll")
        self.assertEqual(set(self.window._allowed_task_checkboxes), {task.id for task in BASIC_TASKS})
        self.assertEqual(self.window._checked_basic_tasks(), list(DEFAULT_ALLOWED_BASIC_TASKS))
        self.assertFalse(self.window.preview_actions_checkbox.isChecked())
        self.assertFalse(self.window.allowed_preview_checkbox.isChecked())
        self.assertEqual(self.window.preview_actions_checkbox.text(), "Always ask before every action")
        for task in BASIC_TASKS:
            checkbox = self.window._allowed_task_checkboxes[task.id]
            self.assertEqual(checkbox.text(), task.label)
            self.assertEqual(checkbox.property("taskId"), task.id)
            self.assertEqual(checkbox.toolTip(), task.description)
        boundary = self.window.findChild(QLabel, "allowed_tasks_boundary").text()
        self.assertIn("sending messages", boundary)
        self.assertIn("unrestricted typing", boundary)

    def test_task_checklist_emits_stable_ids_and_independent_snapshots(self):
        changed = []
        self.window.settings_changed.connect(changed.append)
        task_id = BASIC_TASKS[0].id
        self.window._allowed_task_checkboxes[task_id].setChecked(False)
        self.assertNotIn(task_id, changed[-1].allowed_basic_tasks)
        self.assertNotIn(task_id, self.window.settings.allowed_basic_tasks)
        self.assertIn(task_id, self.settings.allowed_basic_tasks)
        first_snapshot = changed[-1]
        self.window._allowed_task_checkboxes[task_id].setChecked(True)
        self.assertIn(task_id, changed[-1].allowed_basic_tasks)
        self.assertNotIn(task_id, first_snapshot.allowed_basic_tasks)
        changed[-1].allowed_basic_tasks.clear()
        self.assertEqual(self.window.settings.allowed_basic_tasks, list(DEFAULT_ALLOWED_BASIC_TASKS))

    def test_preview_override_mirrors_across_tabs_without_changing_checklist(self):
        changed = []
        self.window.settings_changed.connect(changed.append)
        self.window.allowed_preview_checkbox.setChecked(True)
        self.assertTrue(self.window.preview_actions_checkbox.isChecked())
        self.assertTrue(changed[-1].preview_actions)
        self.assertEqual(len(changed), 1)
        self.assertIn("including checked basic tasks", self.window.allowed_tasks_summary_label.text())
        self.window.preview_actions_checkbox.setChecked(False)
        self.assertFalse(self.window.allowed_preview_checkbox.isChecked())
        self.assertFalse(changed[-1].preview_actions)
        self.assertEqual(len(changed), 2)
        self.assertEqual(changed[-1].allowed_basic_tasks, list(DEFAULT_ALLOWED_BASIC_TASKS))

    def test_clear_and_restore_default_permissions_are_single_changes(self):
        changed = []
        self.window.settings_changed.connect(changed.append)
        self.window.allowed_clear_button.click()
        self.assertEqual(len(changed), 1)
        self.assertEqual(changed[-1].allowed_basic_tasks, [])
        self.assertIn("No basic tasks", self.window.allowed_tasks_summary_label.text())
        self.window.allowed_preview_checkbox.setChecked(True)
        changed.clear()
        self.window.allowed_defaults_button.click()
        self.assertEqual(len(changed), 1)
        self.assertEqual(changed[-1].allowed_basic_tasks, list(DEFAULT_ALLOWED_BASIC_TASKS))
        self.assertFalse(changed[-1].preview_actions)
        self.assertFalse(self.window.preview_actions_checkbox.isChecked())
        self.assertFalse(self.window.allowed_preview_checkbox.isChecked())

    def test_saved_permission_subset_stays_selected_until_user_changes_it(self):
        chosen = BASIC_TASKS[0].id
        settings = Settings(allowed_basic_tasks=[chosen], preview_actions=True)
        window = BuddyWindow(settings)
        try:
            self.assertEqual(window._checked_basic_tasks(), [chosen])
            self.assertEqual(window.settings.allowed_basic_tasks, [chosen])
            self.assertTrue(window.allowed_preview_checkbox.isChecked())
            window.allowed_clear_button.click()
            self.assertEqual(window.settings.allowed_basic_tasks, [])
            self.assertEqual(settings.allowed_basic_tasks, [chosen])
        finally:
            window.close()
            window.deleteLater()

    def test_speaker_echo_protection_is_default_and_emits_setting_changes(self):
        self.assertTrue(self.window.voice_echo_guard_checkbox.isChecked())
        self.assertEqual(self.window.voice_echo_guard_checkbox.text(), "Speaker echo protection")
        changed = []
        self.window.settings_changed.connect(changed.append)
        self.window.voice_echo_guard_checkbox.setChecked(False)
        self.assertFalse(changed[-1].voice_echo_guard)
        self.assertFalse(self.window.settings.voice_echo_guard)
        self.assertTrue(self.settings.voice_echo_guard)
        hint = self.window.findChild(QLabel, "voice_echo_guard_hint").text()
        self.assertIn("while Buddy speaks", hint)
        self.assertIn("short time afterward", hint)
        self.assertIn("headset", hint)
        self.window.voice_echo_guard_checkbox.setChecked(True)
        self.assertTrue(changed[-1].voice_echo_guard)
        self.assertIn("next action", self.window.findChild(QLabel, "allowed_tasks_intro").text())

    def test_remove_saved_key_emits_even_when_field_is_empty_and_unreadable(self):
        cleared = []
        changed = []
        self.window.api_key_clear_requested.connect(lambda: cleared.append(True))
        self.window.settings_changed.connect(changed.append)
        self.window.set_key_storage_state("error", "Windows could not read the stored credential.")
        self.window.set_busy(True)
        self.assertTrue(self.window.api_key_clear_button.isEnabled())
        self.assertFalse(self.window.api_key_clear_button.isHidden())
        self.window.api_key_clear_button.click()
        self.assertEqual(cleared, [True])
        self.assertEqual(changed, [])
        self.assertEqual(self.window.api_key_input.text(), "")
        self.assertEqual(self.window._key_storage_state, "pending")
        self.assertIn("Removing saved key", self.window.api_key_storage_status_label.text())
        self.assertEqual(self.window._api_test_state, "idle")

    def test_remove_saved_key_clears_nonempty_field_and_invalidates_test(self):
        cleared = []
        changed = []
        self.window.api_key_clear_requested.connect(lambda: cleared.append(True))
        self.window.api_key_input.setText("mock-key-for-explicit-removal")
        self.window.set_api_test_state("success", "API key accepted.")
        self.window.settings_changed.connect(changed.append)
        self.window.api_key_clear_button.click()
        self.assertEqual(cleared, [True])
        self.assertEqual(changed[-1].api_key, "")
        self.assertEqual(self.window.settings.api_key, "")
        self.assertTrue(self.window.api_test_button.isHidden())
        self.assertEqual(self.window._api_test_state, "idle")

    def test_live_guidance_restores_and_typing_waits_for_apply(self):
        guidance = "Answer briefly.\nGive examples only when I ask."
        settings = Settings(live_response_instructions=guidance)
        window = BuddyWindow(settings)
        try:
            changed = []
            window.settings_changed.connect(changed.append)
            self.assertEqual(window.live_response_instructions_input.toPlainText(), guidance)
            self.assertFalse(window.live_guidance_apply_button.isEnabled())
            window.set_realtime(True)
            edited = "Keep replies to one sentence.\nAsk one question at a time."
            window.live_response_instructions_input.setPlainText(edited)
            self.assertEqual(changed, [])
            self.assertTrue(window.live_button.isChecked())
            self.assertTrue(window.live_guidance_apply_button.isEnabled())
            window.live_guidance_apply_button.click()
            self.assertEqual(len(changed), 1)
            self.assertEqual(changed[-1].live_response_instructions, edited)
            self.assertEqual(window.settings.live_response_instructions, edited)
            self.assertEqual(settings.live_response_instructions, guidance)
            self.assertFalse(window.live_guidance_apply_button.isEnabled())
            self.assertEqual(changed[-1].allowed_basic_tasks, settings.allowed_basic_tasks)
            self.assertEqual(changed[-1].preview_actions, settings.preview_actions)
        finally:
            window.close()
            window.deleteLater()

    def test_live_guidance_snapshots_on_other_settings_change_and_close(self):
        changed = []
        self.window.settings_changed.connect(changed.append)
        self.window.live_response_instructions_input.setPlainText("Use short replies.")
        self.window.speak_replies_checkbox.setChecked(False)
        self.assertEqual(changed[-1].live_response_instructions, "Use short replies.")
        self.assertFalse(self.window.live_guidance_apply_button.isEnabled())
        self.window.live_response_instructions_input.setPlainText("Speak slowly.\nNo extra commentary.")
        self.window.close()
        self.assertEqual(changed[-1].live_response_instructions, "Speak slowly.\nNo extra commentary.")

    def test_live_guidance_apply_bounds_text_and_allows_blank(self):
        changed = []
        self.window.settings_changed.connect(changed.append)
        self.window.live_response_instructions_input.setPlainText("x" * 4001)
        self.assertEqual(changed, [])
        self.window.live_guidance_apply_button.click()
        self.assertEqual(len(changed[-1].live_response_instructions), 4000)
        self.assertEqual(len(self.window.live_response_instructions_input.toPlainText()), 4000)
        self.window.live_response_instructions_input.setPlainText("  \n ")
        self.window.live_guidance_apply_button.click()
        self.assertEqual(changed[-1].live_response_instructions, "")
        self.assertEqual(self.window.live_response_instructions_input.toPlainText(), "")


if __name__ == "__main__":
    unittest.main()
