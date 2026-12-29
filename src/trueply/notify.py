"""Mac notifications. Never the only signal: the same text is always in the terminal and the web app."""

from __future__ import annotations

import subprocess
import sys


def notify(title: str, text: str) -> None:
    if sys.platform != "darwin":
        return
    script = ["-e", "on run argv", "-e", "display notification (item 2 of argv) with title (item 1 of argv)", "-e", "end run"]
    try:  # the text goes in as an argument, so nothing on a job page can become part of the script
        subprocess.run(["/usr/bin/osascript", *script, title, text[:200]], timeout=10, capture_output=True, check=False)
    except (OSError, subprocess.TimeoutExpired):
        pass
