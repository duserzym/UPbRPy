"""Reveal completed exports without waiting on the desktop file browser.

Set UPBRPY_NO_REVEAL=1 to disable this. Pytest and Qt's offscreen and minimal
platforms also disable it, so tests never open a desktop application.
"""

import logging
import os
from pathlib import Path
import subprocess
import sys
from threading import Thread


logger = logging.getLogger(__name__)


def reveal_output(path: str | Path) -> None:
    """Reveal a file or folder asynchronously; log and ignore browser failures."""
    if (os.environ.get("UPBRPY_NO_REVEAL", "").lower() in {"1", "true", "yes"}
            or "PYTEST_CURRENT_TEST" in os.environ
            or os.environ.get("QT_QPA_PLATFORM", "").split(":")[0] in {"offscreen", "minimal"}):
        return

    def reveal() -> None:
        try:
            target = Path(path).absolute()
            if sys.platform == "darwin":
                command = ["open", "-R", str(target)]
            elif sys.platform == "win32":
                command = ["explorer", f"/select,{target}"]
            else:
                command = ["xdg-open", str(target if target.is_dir() else target.parent)]
            subprocess.run(command, check=True, timeout=15, stdin=subprocess.DEVNULL,
                           stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        except Exception:
            logger.warning("Could not reveal export %s", path, exc_info=True)

    try:
        Thread(target=reveal, name="reveal-export", daemon=True).start()
    except RuntimeError:
        logger.warning("Could not start export reveal for %s", path, exc_info=True)
