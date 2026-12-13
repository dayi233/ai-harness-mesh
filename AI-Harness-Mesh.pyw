"""Zero-console Windows Desktop Launcher for AI Harness Mesh.

Double-clicking `AI-Harness-Mesh.pyw` launches `pythonw.exe` without any black CMD window
and opens the standalone Desktop App window (`http://127.0.0.1:8765`).
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app_launcher import main

if __name__ == "__main__":
    raise SystemExit(main())
