# Changelog

## 0.5.0

- Move desktop observation and execution into an isolated persistent process with bounded timeouts, asynchronous cleanup, and immediate pause signaling.
- Require fresh observations after worker restarts, reject expired controls, and avoid replaying interrupted actions whose effects are unknown.
- Remove window-text queries from input callbacks, preventing a lock cycle with the GUI idle timer.
- Keep standalone launches on the fixed native path after a pause that provably happened before execution; collect read-only launch evidence after process creation.
- Add a real GUI smoke check for repeated verified Chrome launches, input callbacks, UI heartbeat, and synthetic stalled-worker handling.

## 0.4.3

- Bound planner context to 8,000 JSON characters, summarize recent action results, and prioritize focused and interactive controls without changing execution observations.
- Retry a recognized local context overflow once at 16,384 tokens only when reported input plus a 1,024-token output reserve fits and the model supports it.
- Preserve Ollama's actual HTTP error reason, including nested context errors; suggest a download only for a missing model.
- Keep caller messages intact when omitting images for models without vision.
- Inspect browser UI Automation trees more deeply so page search fields appear alongside toolbar controls, and require the planner to observe field focus before typing.

## 0.4.2

- Recognize standalone Chrome browser requests with “again” and common polite wording, keeping them out of model planning.
- Skip screenshots and UI Automation scans before a recognized app launch; retain native window verification.
- Prefer installed stable Chrome over a registry entry for another channel, with Beta/Dev/Canary fallback when stable is absent.
- Allow up to ten seconds to verify a new Chrome window and include the selected executable in the action result.
- Return the actual failure reason to live voice instead of only a generic Needs attention outcome.
- Add an explicit Chrome launch smoke check through the packaged controller without microphone capture or model calls.

## 0.4.1

- Start recorded and local live spoken commands automatically without a Run task click; retain action permission checks.
- Preserve desktop focus when displaying transcripts and tell Realtime to submit clear commands directly.
- Route standalone polite app-launch requests such as “Can you open Chrome for me please?” through the verified built-in launcher without model planning.
- Keep extra destinations, instructions, and negation outside the standalone launch route.

## 0.4.0

- Resume physical mouse/keyboard takeover automatically after five idle seconds.
- Reset the idle period on physical releases and further input; wait for held keys/buttons and interrupted actions to finish before refreshing the desktop.
- Discard plans created before automatic resume; preserve manual pauses and pending approvals.
- Add saved Live response guidance with a brief-response default and an Apply button.
- Apply presentation guidance to live conversation and local/cloud planner replies while preserving action permissions and factual outcomes.

## 0.3.0

- Store API keys securely in Windows Credential Manager and restore them across upgrades.
- Save key edits automatically and flush pending changes when closing the app.
- Prevent the mouse wheel from changing closed selectors; select values through dropdowns.
- Replace the task step limit spin box with a dropdown.
- Add an Allowed Tasks tab with saved, approval-free basic actions and an Always Ask override.
- Launch installed Chrome directly in a new blank window and verify the resulting window.
- Route literal built-in app launch requests directly to the Windows adapter.
- Prevent model completion claims after a failed action.
- Protect live listening from Buddy's speaker playback and resume capture automatically.
- Keep Live mode running when unrelated settings or task permissions change.

## 0.2.0

- Bundle a private Ollama runtime with the Windows app and installer.
- Show model download progress, failures, and verified Ready states.
- List every installed task model and supported local Whisper variant.
- Add a session-only OpenAI API-key connectivity test.
- Display the program version and include it in release and Windows metadata.

## 0.1.0

- Initial Windows voice and desktop automation MVP.
- Local/cloud/hybrid task planning and local/cloud live voice options.
- Reviewed actions, user takeover, and saved task recipes.
