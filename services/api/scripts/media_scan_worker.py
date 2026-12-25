"""媒体扫描 worker 命令行入口：实际实现在 app.modules.media.worker。

用法::

    python scripts/media_scan_worker.py --once
    python scripts/media_scan_worker.py --interval 2 --limit 20
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.modules.media.worker import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
