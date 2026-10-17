"""Literal launch requests use fixed adapter actions before model planning."""

import re


_APPS = {
    "chrome": "chrome", "google chrome": "chrome",
    "chrome browser": "chrome", "google chrome browser": "chrome",
    "browser": "browser", "default browser": "browser",
    "notepad": "notepad", "calculator": "calculator",
    "file explorer": "explorer", "explorer": "explorer", "paint": "paint",
}
_LAUNCH = re.compile(
    r"(?:please\s+)?(?:(?:can|could|would|will)\s+you\s+)?(?:please\s+)?"
    r"(?:open|launch|start)\s+(?:(?:a new|a|the|new)\s+)?"
    r"(?P<app>google chrome browser|chrome browser|google chrome|default browser|file explorer|chrome|browser|notepad|calculator|explorer|paint)"
    r"(?:\s+(?:window|app|application))?(?:\s+again)?(?:\s+for\s+me)?"
    r"(?:\s+please|,\s*please)?[.!?]*",
    re.IGNORECASE)


def literal_launch_step(task: str) -> dict | None:
    """Standalone requests, including polite wording; never truncate extra instructions."""
    if not isinstance(task, str):
        return None
    match = _LAUNCH.fullmatch(task.strip())
    if not match:
        return None
    app = _APPS[match["app"].casefold()]
    return {"action": "open_app", "args": {"app": app},
            "explanation": f"Open {match['app']} with Buddy's built-in launcher.",
            "done": False, "reply": "", "needs_cloud": False}
