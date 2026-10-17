# Buddy 0.5.0 — Windows MVP

A native Windows prototype for testing a Violoop-style voice-to-desktop workflow. It supports PC microphones, downloadable local models, OpenAI cloud planning and live voice, reviewed Windows actions, and saved task recipes. Muse and ESP32 integration are deferred.

## Start

Run the **`Buddy-<version>-Windows-Setup.exe`** from a full release build to install Buddy for your Windows account. The installer includes Python libraries and a private portable Ollama engine; you do not need to install Python or Ollama separately. It creates a Start menu shortcut and offers an optional desktop shortcut. Model weights are downloaded through Buddy after you select them.

The portable alternative is **`dist\Buddy\Buddy.exe`**. Keep the entire `dist\Buddy` folder together, including `_internal` and `runtime`. The bundled engine accounts for about 1.8 GiB of the extracted app. Installation does not download model weights.

The 0.5.0 development build is at **`dist\Buddy-0.5.0\Buddy\Buddy.exe`**. Close the older app before opening this build; both versions share settings and the private engine port.

For the editable source version, double-click **`Start Buddy.cmd`**. Its first run creates `.venv`, installs dependencies, and downloads the pinned portable engine if absent (about 1.37 GiB, with SHA256 verification and progress). Python 3.11–3.13 is required for this source launcher.

Nothing records audio, downloads models, or calls a paid API automatically on startup. Choose **Settings** to configure the models, then return to **Assistant**.

## First local test

1. Open Settings. **Bundled local engine ready** confirms that Buddy's private engine has started. Use **Refresh** to reload model availability.
2. Select **`qwen3.5:9b`** and click **Download model**. This is the recommended starting task model for this PC. The smaller `qwen3.5:4b` is also offered. Progress shows bytes and percentage for the current Ollama layer, followed by verification and a durable **Ready** state. Every installed local tag is listed; you can enter another valid Ollama tag to download it.
3. Choose **Local Whisper** and select a speech model. **`large-v3`** is the recommended accuracy comparison; **`small.en`** is a faster first English test. All 19 variants supported by the installed Whisper backend are selectable. Click **Download Whisper**; measured byte progress is shown, and Ready appears after file validation. Start with **CPU**, which is supported by the installer. Whisper CUDA mode additionally requires compatible NVIDIA CUDA/cuDNN libraries.
4. Select your microphone. Click **Record**, say “Open Notepad and type Hello from Buddy,” then click **Stop recording**.
5. The spoken command starts automatically after transcription; no **Run task** click is needed. Opening Notepad is allowed by default; inserting text still asks for review. Check the result in Notepad. For a simple launch test, say “Open a Chrome window.” Typed drafts still use **Run task**.

**Local live listening** continuously detects utterances and submits recognized commands automatically. Commands received during a running task are declined rather than queued. It uses Whisper plus the selected task planner and Windows speech output; it is an utterance-based pipeline, not a native local speech-to-speech model. A downloaded `tiny.en` cache may also be present from the synthetic integration check; it is for quick testing, not the accuracy recommendation.

Task model weights are stored under `%LOCALAPPDATA%\BuddyMVP\models\ollama`; Whisper weights are under `%LOCALAPPDATA%\BuddyMVP\models\whisper`. Buddy owns its engine at `127.0.0.1:11435`, starts it in the background, and stops its engine and model workers when the app closes. It uses a separate model folder from any existing Ollama installation. The local planner rejects cloud tags and remote routing. Downloads can fail and be retried; available models and completion/error messages remain visible.

## Compare cloud modes

Enter an **OpenAI API key** in Settings. Key edits save automatically to **Windows Credential Manager** for your Windows account on this PC. The credential name stays the same across program versions, so reopening or upgrading Buddy restores the saved key. Keys are kept out of the ordinary settings file. A separate storage status shows saving, saved, removed, or an error; closing the program flushes pending edits.

Clear the key field to remove its saved credential. An explicit clear also disables environment fallback across restarts. Before a key has been saved or cleared, `OPENAI_API_KEY` can supply the key; a saved credential takes priority. A ChatGPT subscription does not supply API access or API credits. Keys previously entered into 0.2.0 were session-only; enter your key once in 0.3.0 to keep it for future upgrades.

**Test API** appears as soon as you enter a key. It checks credentials with OpenAI's read-only model list and reports whether the selected model names are listed. This does not run paid inference or establish that billing, live audio, or every selected endpoint works. Editing the key resets the result; an older key's pending result cannot replace it.

- **Cloud transcription:** Record/Stop sends one utterance to the selected transcription model, then shows editable text. The default is `gpt-transcribe`.
- **OpenAI Realtime:** Choose this voice provider and click **Live listening** for streaming voice conversation using `gpt-realtime-2.1`. It can queue a Windows task from speech. The task still follows the action review settings. Controller results are returned to the live conversation.
- **Cloud planner:** Uses the selected Responses API model (`gpt-6.1-sol` by default) for each desktop step.
- **Hybrid planner:** Starts locally. If the local model fails or requests help, Buddy asks you to approve sending the task and current desktop context to the cloud model.

Voice and planning choices are independent: for example, local Whisper with a cloud planner, or cloud voice with a local planner. All cloud model fields are editable to accommodate account availability and model comparisons. Authenticated cloud behavior requires a working key and has not been exercised in this build session.

In Settings, edit **Live response guidance** and click **Apply guidance** to save your preferred wording and level of detail. The default is “Keep replies brief. Avoid extra explanation unless I ask.” Guidance applies to OpenAI Realtime conversation and local/cloud task-planner replies; local Live listening still transcribes speech rather than generating conversational replies. Applying a change stops an active live stream so you can restart it with the new guidance; tasks already running keep their existing settings. Guidance is retained across restarts and upgrades. It affects presentation while factual results, action permissions, and approval requirements remain enforced.

Cloud planning sends the task, recent action results, and observed window/control information. Screenshots are sent only when **Allow screenshots to be shared with cloud planning** is enabled. Cloud voice sends microphone audio while that mode is running. Local planning can use screenshots with a vision-capable local model.

## Desktop behavior

Scroll over closed settings selectors to move through the page without changing their values. Open a dropdown and click a choice to change it; scrolling inside an open list still works. The task step limit also uses a dropdown.

Buddy can open applications, focus an observed window, click a current UI Automation control or reviewed screen coordinate, insert Unicode text, send keyboard shortcuts, scroll, wait briefly, and inspect the desktop again. The planner selects one action per observation. Unsupported actions and arbitrary shell/code execution are rejected.

Desktop observation and execution run in a separate, persistent worker process. Observations have a 12-second deadline and actions a 15-second deadline; a stuck worker is stopped without blocking Buddy's UI. Pause and Stop signal that worker directly. Restarted workers require a fresh observation, and interrupted actions with unknown effects are never automatically replayed. Standalone Chrome launches use a fixed native command and verify a new window before reporting completion. Input callbacks identify Buddy through the foreground process ID without reading its window text.

Planner requests summarize windows, prioritize focused and interactive controls, and keep recent action results within an 8,000-character JSON budget. The controller still uses its full fresh observation for permissions and execution. Local planning starts with an 8,192-token context and a 1,024-token output cap. A reported context overflow may retry once at 16,384 tokens when the input and output reserve fit and the model advertises sufficient capacity. Other errors stop with the engine's actual reason; an HTTP 400 does not mean a downloaded model is missing.

Browser observations inspect deeper UI Automation levels to include page search fields as well as toolbar controls. Planner instructions require a current field and a fresh focus observation before typing a page search, and treat an address-bar draft separately from confirmed navigation.

The **Allowed Tasks** tab lists the concrete basic actions Buddy may perform without approval. Defaults include opening built-in applications, switching to an exact observed window, inspecting the screen, and short waits. You can disable individual permissions, clear the list, restore defaults, or enable **Always ask before every action**. Changes apply at the next action. Unlisted actions, typing, uncertain clicks, and consequential shortcuts still ask for review. **Pause**, **Resume**, and **Stop** are always available. Physical mouse or keyboard input outside Buddy pauses active automation; with takeover enabled, it resumes automatically after five seconds without physical input. Further input, including input in Buddy while paused, resets the countdown; held keys or mouse buttons prevent resuming. Buddy waits for an interrupted desktop action to return, discards stale plans, and observes the desktop again before continuing. The Pause button and approval prompts still wait for your input. Buddy's own review buttons allow a deliberate handoff back to the target application.

Standalone requests such as “Open a Chrome window”, “Can you open Chrome for me please?” or “Open the Chrome browser again” use a built-in launch action before model planning. That launch skips screenshots and UI Automation control scans, while keeping native window observation and verification. Additional instructions and destinations still go through the planner. Buddy prefers a standard stable Chrome installation, then installed-app registration, then known Beta/Dev/Canary locations. It opens a fixed new blank window and reports success only after a new window from that exact executable appears. Chrome does not need to be your default browser. Missing Chrome or a failed launch produces a visible error; Buddy does not attempt to find or install it through the Store. Other built-in launches still use the planner to check the result unless the adapter supplies a verified postcondition. Live voice includes the actual failure reason when a controller task needs attention.

The execution pipeline is voice → intent → validated action → fresh observation/result → next step. The model chooses complex steps; the Windows adapter resolves applications and enforces action bounds. A failed action cannot be immediately declared complete. Screenshots and controls already support planning between steps, but general independent verification for arbitrary UI tasks remains future work. Local vision requires a vision-capable task model; cloud screenshots require the explicit sharing option.

**Save workflow** stores the last task instruction by name. Replay plans it again against the current desktop; it does not replay fixed coordinates or learn from a continuous recording.

**Speaker echo protection** is enabled by default. During Buddy's spoken replies, microphone packets are discarded, buffered utterances are cleared, and listening resumes automatically after playback plus a short decay interval. This is half-duplex protection, so voice interruption during playback is unavailable in this mode; the Pause and Stop buttons remain available. With headphones, you can turn protection off to allow live voice interruption. Changing task permissions or planner settings no longer stops Live listening; changing microphone or voice settings stops the old stream so you can restart it with the new selection.

This is a viability prototype. UI Automation support varies by application, screenshots may be needed for custom interfaces, and elevated Windows dialogs cannot be reliably controlled from a normal process. Speaker protection is not acoustic echo cancellation. Recognition accuracy, echo behavior, and latency still need testing with your real microphone, speakers, accent, names, and task vocabulary.

Settings and explicitly saved workflows are stored in `%LOCALAPPDATA%\BuddyMVP`. API keys are stored separately in Windows Credential Manager. Recordings, screenshots, transcripts, and activity history are not written by the app as session logs. Selected cloud services receive the data described above under their own policies.

## Development and verification

```powershell
.\.venv\Scripts\python.exe -m pytest -q --basetemp=.cache\pytest-run
.\.venv\Scripts\python.exe -m buddy.app --diagnostics artifacts\diagnostics.json
.\.venv\Scripts\python.exe -m buddy.app --credential-smoke-report artifacts\credential-smoke.json
.\.venv\Scripts\python.exe -m buddy.app --screenshot artifacts\buddy-ui.png
.\.venv\Scripts\python.exe scripts\smoke_windows.py
.\.venv\Scripts\python.exe scripts\smoke_voice.py
```

The desktop smoke test opens its own disposable text window and verifies focus, clicking, Unicode insertion, keyboard shortcuts, and pause. The voice smoke test synthesizes a single command to a temporary WAV using Windows SAPI and transcribes it with local Whisper; it does not capture a microphone or benchmark real-world accuracy. Diagnostics enumerate devices/windows and validate dependencies without recording, network calls, or desktop actions.

The credential smoke command uses a new UUID target and fixed synthetic value, writes and reads it in separate processes, verifies deletion, and cleans it up. It never loads or tests the user's actual Buddy key. Reports contain status fields only.

`Buddy.exe --launch-smoke-report artifacts\chrome-launch.json` explicitly opens one blank Chrome window through the controller and verifies its native window. It uses the reported “Open the Chrome browser again” wording by default; `--launch-smoke-request` accepts another standalone Chrome wording. It does not capture audio, call a model, or close existing browser windows. Compound tasks are rejected before creating the desktop adapter.

`Buddy.exe --gui-smoke-report artifacts\chrome-gui.json --gui-smoke-repeat 2` checks the real typed Run task path, repeated new Chrome windows, GUI heartbeat, and own-window input callbacks. `--gui-smoke-stall` substitutes synthetic stalled desktop calls to check deadlines and responsive Pause/Stop. Both use synthetic settings, avoid loading or saving the user's credentials, and make no audio or model requests.

The automated suite covers action validation and takeover, cloud boundaries, live voice protocol, model catalogs and download completion, API-test results, and private engine ownership. Native desktop smoke tests operate only on a disposable test window. Synthetic voice transcription and a real `base.en` download with measured progress have passed on this PC. Real microphone accuracy and authenticated cloud requests still need evaluation with your hardware and API account. PyAV is bounded below version 19 because version 19 removed a decoder argument used by faster-whisper 1.2.1.

Run **`Build-Buddy.ps1`** to build the portable folder and versioned installer. The build fetches verified portable Ollama and Inno Setup compiler releases into `.cache`, uses a clean DLL search path for Qt, and does not install the compiler globally. `-SkipInstaller` builds only the portable app; `-SkipDependencyInstall` uses the existing build environment.

`buddy.__version__` is the single version source. It appears in the UI, Windows EXE properties, installer filename and metadata, `--version`, and `version.json`. `CHANGELOG.md` records release changes; full release builds generate `dist\Buddy-<version>-release.json` with artifact sizes and SHA256 hashes. Upgrade retains settings/workflows, downloaded models, and the saved Windows credential. The uninstaller removes the installed app and shortcuts; model caches, settings, and the credential remain available for reinstalling. Clear the key inside Buddy before uninstalling if you also want it removed.

`buddy/ui.py` owns the native PySide6 interface; `controller.py` coordinates asynchronous tasks and review; `models.py` adapts Ollama/OpenAI planning; `runtime.py` owns the private bundled engine; `downloads.py` validates Whisper downloads and progress; `voice.py` owns audio and the live protocol; `automation.py` is the Windows platform adapter. Keeping voice, planning, and desktop operations separate gives future ESP32 and other OS adapters clear integration points.

Official references: [Ollama chat](https://docs.ollama.com/api/chat), [model download API](https://docs.ollama.com/api/pull), [Qwen3.5 9B](https://ollama.com/library/qwen3.5:9b), [OpenAI speech-to-text](https://developers.openai.com/api/docs/guides/speech-to-text), [Realtime conversation protocol](https://developers.openai.com/api/docs/guides/realtime-conversations), and [faster-whisper](https://github.com/SYSTRAN/faster-whisper).
