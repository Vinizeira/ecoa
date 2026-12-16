"""Platform-specific locations used by infrastructure adapters."""
from __future__ import annotations

import os
from pathlib import Path

APP_NAME = "Ecoa"
APP_DIR = Path(os.environ.get("ECOA_HOME", os.environ.get("WF_HOME", Path.home() / ".ecoa")))
