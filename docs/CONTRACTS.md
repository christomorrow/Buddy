# Implementation contracts

Native PySide6 app. Root owns config.py, models.py, controller.py, app.py, launch/setup and integration. Agents own ui.py, voice.py, automation.py and their tests respectively. Never commit API keys, audio recordings, screenshots or machine-specific configuration.

## Isolated desktop execution (0.5.0)

Controller uses buddy.desktop_worker.DesktopWorker, a lazy persistent spawned process owning WindowsAutomation with the GUI's PID. observe and execute serialize through bounded IPC on task threads; GUI foreground checks, pause and close never wait on that IPC lock. Observation/action deadlines are 12/15 seconds. Raw shared pause/key flags cannot retain a lock when a child is killed. Cleanup targets only the owned child and injected held keys; an unkillable child disables further execution. Workers establish DPI awareness before native observation.

Restarted workers require fresh observation and prefix control identifiers with their process generation. A timeout, crash, or interrupted action reports executed=None when effects cannot be determined; Controller stops before further planning or execution. A provable pre-dispatch pause reports executed=False and may resume a fixed literal launch after a fresh observation. Post-launch window verification only reads desktop evidence, while Stop still prevents reporting task completion. Physical hooks identify Buddy using GetForegroundWindow/GetWindowThreadProcessId, without reading its window text or waiting on Qt.

The production worker inserts Unicode text with paired SendInput events without temporarily replacing the clipboard, because process termination cannot guarantee clipboard restoration. Existing action validation, target identity checks and permissions remain in force.

--gui-smoke-report runs the real BuddyWindow/Controller/Run button/timers with synthetic settings and a model guard. Normal mode opens repeated blank Chrome windows and verifies distinct HWNDs while stressing own-window input callbacks and measuring heartbeat gaps. Stall mode uses spawned synthetic desktop drivers to check bounded failure and Pause/Stop responsiveness without desktop input. The standalone watchdog writes a report before exiting a deadlocked smoke process. Neither mode loads/saves user credentials or uses audio/models.

## Settings (buddy.config.Settings)

planner_provider local/cloud/hybrid; ollama_url; local_model; cloud_model; api_key (Windows Credential Manager); use_environment_api_key; voice_provider local/cloud/realtime; whisper_model; whisper_device cpu/cuda; transcription_model; realtime_model; realtime_voice; live_response_instructions; microphone (-1 means default); language; speak_replies; preview_actions; pause_on_input; share_screenshots; max_steps. api_key_source and credential_error are runtime metadata excluded from JSON.

## UI (buddy.ui.BuddyWindow)

Construct with Settings. PySide6 signals: run_requested(str), recording_requested(bool), settings_changed(object Settings), models_refresh_requested(), model_download_requested(str), whisper_download_requested(str), workflow_save_requested(str), workflow_run_requested(str), pause_requested(), resume_requested(), stop_requested(), approval_requested(bool), realtime_requested(bool). Main methods: append_message(role, text), append_event(text), set_status(text), set_busy(bool), set_recording(bool), set_model_list(list[str]), set_workflows(list[str]), set_devices(list[dict] with id/name), show_approval(dict action), clear_approval(), set_level(float 0..1), set_download_progress(str), set_realtime(bool). Use objectNames for meaningful GUI controls. UI must be usable with no backend/network and screenshot-testable. No imports of controller or voice required.

## Voice (buddy.voice.VoiceService)

Construct VoiceService(settings, on_event: callable(kind:str,payload:any)). Methods devices()->list[dict id/name], start_recording(), stop_recording()->None (background transcribes and emits transcript), transcribe_file(path)->str, download_model(name, progress callable(dict)), local_models()->list[dict name/installed], speak(text), stop(), start_local_live()->bool, stop_local_live(), start_realtime()->bool, stop_realtime(). Events transcript(str), status(str), error(str), level(float), assistant(str), realtime(bool). Realtime function tool submit_task(task:str) emits task(str) and delegates to controller; report that execution is queued and requests approval when required, never claim completion. A separate transcript event in realtime must NOT duplicate task submission. Use utterance-final events only. Local model downloads kept in appdata. Voice code owns device audio streams; no loop may automatically begin on launch. Support cancellation/cleanup.

## Desktop (buddy.automation.WindowsAutomation)

observe(include_screenshot:bool=False,include_controls:bool=True)->dict with windows, foreground, controls, screen; optional screenshot_base64 (PNG). Skipping controls still refreshes native windows/foreground and expires prior control IDs. execute(action:dict)->dict. Action format {action:str,args:dict,explanation:str}; supported action names open_app, focus_window, type_text, press_key, click, scroll, wait, read_screen, done, ask_user. Raw shell/PowerShell/code execution is deliberately absent. open_app accepts app name or executable path, never shell syntax; built-in aliases notepad/calculator/explorer/paint/browser. focus_window args title; type_text args text; press_key args keys array; click args control_id OR x/y (observation bounds); scroll args amount; wait args seconds capped. Track controls per fresh observation.

InputMonitor(on_input callback) methods start(), stop(), set_suppressed(bool). Low-level Windows hooks ignore injected events and detect physical mouse/keyboard. Pause mechanics owned by controller. Driver observe must initialize COM on worker threads. Exclude Buddy windows from target observation. Tests should mock dangerous desktop side effects and cover action validation. Support fallback unavailable UIA without crashing app. Do not touch user data in tests.

## Planner (buddy.models.Planner)

next_step(task:str, observation:dict, history:list[dict], provider_override:str|None=None)->dict action,args,explanation,done,reply,needs_cloud. JSON validated before executing. OllamaClient.list_models(), pull_model(name,progress,cancel), ensure_running(). Only loopback Ollama URLs allowed for local classification.

## Setup and release contracts (0.2)

UI adds api_test_requested(str), set_api_test_state(state,message), set_model_catalog(rows), set_whisper_models(rows), set_download_state(payload), set_runtime_status(text). Model rows retain raw tags in itemData while labels show Ready/Not downloaded/Downloading. Rows contain name, installed, optional downloading/recommended/size_bytes/description. Custom editable tags remain selectable.

Download payloads contain kind planner/speech/runtime, model, state downloading/ready/error, status, and optional completed/total/percent. Unknown byte totals are indeterminate. Planner percentages describe the current layer. Ready follows explicit completion plus backend verification. Speech downloads validate a pinned snapshot and persist expected file sizes for offline readiness checks. Completion/error states remain visible independently per kind.

API tests perform only GET /v1/models; no microphone, desktop context, or paid inference. Results report available model IDs and missing selected models without claiming paid/realtime endpoint access. Controller checks the credential and request generation before displaying asynchronous results.

buddy.runtime owns one pinned portable Ollama engine on 127.0.0.1:11435. It never adopts an unrelated listener or global Ollama installation. A Windows Job Object stops its server and model workers on shutdown. Local HTTP calls bypass inherited proxies. No weights download at launch. buddy.__version__ drives package, UI, Windows version resource, installer, and release manifest metadata.

## Key storage and selectors (0.3.0)

API keys use the version-independent generic Windows credential BuddyMVP/OpenAI, scoped to this user's computer. Settings.save(persist_api_key=False) saves ordinary preferences; only explicit edits/clears opt into secure writes. Controller debounces edits for 400ms and flushes on shutdown. Saved credentials win over OPENAI_API_KEY; clearing deletes the credential and disables environment fallback until a new key is entered. Credential errors are visible and have no plaintext fallback. UI settings copies retain the stored environment-fallback policy. set_key_storage_state(state,message) reports idle/pending/saved/cleared/error separately from authentication testing.

Closed SelectionComboBox controls ignore wheel events, including focused editable selectors; parent page scrolling remains available. Open list scrolling and explicit selections are supported. max_steps_combo carries integer itemData with choices 1–50 and retains an existing positive custom value.

## Basic permissions and launch verification (0.3)

buddy.permissions owns the frozen BasicTask catalog, stable IDs, DEFAULT_ALLOWED_BASIC_TASKS, normalization, and requires_approval(step, preview_actions, observation, allowed_basic_tasks). Settings.allowed_basic_tasks saves selected IDs; preview_actions is the Always Ask override and defaults off. Schema 3 migrates earlier all-action review defaults once; subsequent explicit choices persist. Each action uses current permissions, while planner/voice choices use the task's settings snapshot. Unknown task IDs confer no authority. Typing, uncertain clicks, custom executable paths, and consequential shortcuts require review. Allowed shortcuts depend on trusted native application metadata and are rechecked against the execution target.

Allowed Tasks is tab index 2; Settings stays index 1. UI api_key_clear_requested() permits an explicit secure delete when the visible key is already empty or unreadable. Root flushes the delete immediately.

buddy.intents.literal_launch_step fully matches standalone app launch requests, including can/could/would/will you, please, and for me wording, and emits only fixed built-in aliases. Additional instructions/destinations go through the planner. Chrome is located from installed-app registration/standard paths, launched with fixed --new-window about:blank arguments, and verified by a new HWND from that executable, allowing existing Chrome process reuse. A verified literal launch can finish without a model. A failed literal launch stops without speculative repair. Model done after a failed substantive action is rejected.

## Live speaker protection (0.3)

Settings.voice_echo_guard defaults true. Voice suppresses mic audio during actual output playback plus 450ms decay, discards stale input/pre-roll, and resumes automatically. Realtime queued input is generation-tagged and stale echo events are filtered. Disabling permits headset barge-in. This is half-duplex suppression, not acoustic echo cancellation. Changing task permissions or planner settings preserves a running live stream; actual voice/microphone/key changes stop it for restart. Voice status events cannot hide a real desktop takeover pause.

--credential-smoke-report performs write/read/delete/read through separate processes against a newly generated BuddyCredentialSmoke/UUID target with a fixed synthetic value. The CLI handles it before Settings.load or Qt. It never reads BuddyMVP/OpenAI; all reports are status-only and cleanup always runs. --screenshot likewise uses default synthetic Settings and never loads credentials.

## Idle takeover resume and response guidance (0.4)

Physical takeover pauses the desktop driver and task gate, increments input_generation, and records a monotonic timestamp. Every further physical event while paused resets that timestamp, including key/button release and input in Buddy. InputMonitor.input_held() queries current key/button state without retaining key values and fails closed when hooks are unavailable, suppressed, or unhealthy. Injected events do not count as physical activity. A GUI-thread QTimer checks idle every 250ms; only a physical pause may auto-resume after at least five seconds, with no held input, pending approval, cancellation, shutdown, or native action in flight. Manual Pause stays manual. Automatic resume increments input_generation again so pre-resume planning is discarded and a fresh observation precedes execution.

Native execution admission sets executing_action under the state lock. The worker acknowledges a returned paused result before clearing the flag in finally. The idle timer cannot clear the driver's pause while an interrupted native call is still in flight; cancellation clears the flag as well. Hook callbacks only update shared state and never touch Qt timers.

Settings.live_response_instructions defaults to “Keep replies brief. Avoid extra explanation unless I ask.” normalize_live_response_instructions strips surrounding whitespace, removes control/surrogate characters, preserves Unicode/newlines/tabs, limits to 4,000 characters, and substitutes the default for non-string values. A blank string disables added guidance. The UI editor snapshots it on Apply, another explicit settings change, or close; typing alone emits no settings event. Changes stop an active live stream for restart and affect new tasks. Ordinary settings JSON retains guidance across upgrades without touching credentials.

Realtime session and controller-outcome instructions, plus local/cloud planner instructions, quote the guidance as presentation preferences before core task/JSON/factual-result rules. It guides reply length and wording without authorizing actions. Outcome announcements disable tools. Local Live listening transcribes commands and submits them through the controller; task replies generated by its selected planner receive the same guidance.

## Automatic spoken task submission (0.4.1)

Recorded commands and local Live transcripts start through Controller.run_task without a Run button click. Typed drafts still require Run. Realtime Live submits through submit_task only; its transcripts remain display-only regardless of later mode changes. VoiceService transcript/task events carry text, source (recording/local_live/realtime), and epoch. Controller validates their provenance and current VoiceService.event_epoch at queued event consumption, rejecting stale events after Stop, a mode change, or shutdown. Transcript display preserves focus, the selected tab, and execution status. Busy commands are declined rather than queued. Existing Allowed Tasks and Always Ask action checks remain in force.

## Chrome browser wording and launch check (0.4.2)

Standalone chrome browser/google chrome browser aliases and “again” requests use the fixed Chrome action. The first literal action skips screenshots and UIA control scans while retaining native observation, generation/takeover checks, and action permissions. Subsequent model steps use full observations. Negation, extra instructions, flags, and destinations remain outside this full-string route. Chrome discovery prefers standard stable paths, then App Paths registration, then known Beta/Dev/Canary locations. Chrome verification waits up to ten seconds for a new native window from that exact executable; process creation alone is not success. Controller failure reports sent to Realtime include the actual reason with the configured API key redacted. --launch-smoke-report runs only a standalone Chrome launch through the controller with a model-call guard, no audio, no screenshots, and no keyboard/mouse input; it writes the native result and verified outcome as JSON.

## Bounded planner context and local errors (0.4.3)

buddy.planner_context.build_planner_context creates a compact copy of task/desktop/history bounded to 8,000 JSON characters. The user task, foreground identity, exact included window titles and current control IDs remain intact. Focused and interactive controls have priority; repeated native/control fields and nested history observations/images are omitted. Up to six recent actions are summarized; the latest three are retained while optional windows/controls are pruned, and the latest result is never silently discarded. Oversized mandatory context raises ContextTooLarge before any model request. Controller permissions and execution retain the complete fresh observation; images and original screen coordinates are unchanged.

OllamaClient.chat starts with num_ctx 8192 and num_predict 1024. It preserves nested HTTP error details and suggests downloading only for an actual missing-model 404. A context overflow 400 with valid positive n_ctx/n_prompt_tokens and input plus a 1,024-token reserve fitting 16384 may retry once using the same messages/images at num_ctx 16384, only when the declared text model context capacity permits it. Unrelated failures and the second failure return without another retry or provider change. Models without vision receive copied messages with images removed; callers are never mutated. The character budget bounds text, while server token counts govern the retry; it does not claim a fixed total token count for arbitrary images.

Browser-class UIA trees (Chrome_WidgetWin_1/MozillaWindowClass) use native descendant enumeration without parent-depth filtering, with the 200-element cap applied before creating wrappers. This exposes native page search fields beyond the prior traversal depth and avoids a parent-detachment race in the UIA library's depth filter. Other apps retain depth 8. Planner instructions distinguish URL drafts from navigation and require an observed field plus a fresh focused state before entering a page search; these instructions do not change action permissions.
