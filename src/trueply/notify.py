"""Desktop notifications. Never the only signal: the same text is always in the terminal and the web app."""

from __future__ import annotations

import shutil
import subprocess
import sys
from html import escape


def notify(title: str, text: str) -> None:
    text = text[:200]
    if sys.platform == "darwin":
        # the text goes in as an argument, so nothing on a job page can become part of the script
        command = ["/usr/bin/osascript", "-e", "on run argv", "-e", "display notification (item 2 of argv) with title (item 1 of argv)",
                   "-e", "end run", title, text]
    elif found := shutil.which("notify-send"):
        command = [found, "--app-name=Trueply", "--", title, escape(text)]  # some Linux desktops would read HTML in it
    else:
        return
    try:
        subprocess.run(command, timeout=10, capture_output=True, check=False)
    except (OSError, subprocess.TimeoutExpired):
        pass
