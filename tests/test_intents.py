from buddy.intents import literal_launch_step


def test_literal_launches_normalize_only_builtin_app_names():
    for request, app in [("Open a Chrome window", "chrome"), ("please launch Google Chrome!", "chrome"),
                         ("Open Notepad", "notepad"), ("start the calculator", "calculator"),
                         ("open File Explorer please", "explorer"), ("Open browser", "browser"),
                         ("Open Paint", "paint")]:
        assert literal_launch_step(request)["args"] == {"app": app}


def test_conversational_launches_use_the_same_fixed_app_action():
    for request in ["Can you open Chrome?", "Could you open a Chrome window please?",
                    "Please open Chrome for me", "Would you please launch Google Chrome for me?",
                    "Will you start a new Chrome window for me please?", "  can YOU open CHROME?  "]:
        assert literal_launch_step(request)["args"] == {"app": "chrome"}


def test_chrome_browser_and_repeat_requests_use_the_fixed_chrome_action():
    for request in ["Can you open the Chrome browser again?", "Open the Chrome browser again.",
                    "Open Google Chrome browser", "Please launch the Google Chrome browser again",
                    "Could you start a Chrome browser window again for me please?"]:
        assert literal_launch_step(request)["args"] == {"app": "chrome"}


def test_extra_tasks_destinations_and_code_are_never_truncated():
    for request in ["Open chrome and buy milk", "Open Chrome to example.com", "Open Chrome --incognito",
                    "Open Chrome; start cmd", "Open C:\\untrusted.exe", "don't open chrome", "close Chrome",
                    "Open chrome then type hello", "Open Microsoft Store to find Chrome",
                    "Can you open Chrome and buy milk?", "Could you open Chrome to example.com?",
                    "Please open Chrome for me then type hello", "Can you not open Chrome?",
                    "Can you tell me how to open Chrome?", "Would you open Chrome --incognito?",
                    "Can you open the Chrome browser again and buy milk?",
                    "Open the Chrome browser again then type hello",
                    "Please launch Google Chrome browser again to example.com",
                    "Open the Chrome browser again; start cmd", "Open Chrome browser again --incognito",
                    "Can you not open the Chrome browser again?",
                    "Can you tell me how to open the Chrome browser again?", ""]:
        assert literal_launch_step(request) is None
