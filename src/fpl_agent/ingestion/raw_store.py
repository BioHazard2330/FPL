import gzip
import json
import time
from datetime import datetime, timezone
from pathlib import Path

from fpl_agent.config import RAW_DIR


def save_raw(source_name: str, data) -> Path:
    """Keep the payload as fetched, gzipped: 72 hours of match-day polling as plain JSON came to 927MB (2026-12-02),
    nearly four times the app's whole storage target."""
    RAW_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    path = RAW_DIR / f"{source_name}_{stamp}.json.gz"
    with gzip.open(path, "wt", encoding="utf-8", compresslevel=6) as f:
        json.dump(data, f)
    return path


def prune_raw(retention_hours: float) -> int:
    if not RAW_DIR.exists():
        return 0
    cutoff = time.time() - retention_hours * 3600
    deleted = 0
    for pattern in ("*.json", "*.json.gz"):
        for path in RAW_DIR.glob(pattern):
            if path.stat().st_mtime < cutoff:
                path.unlink()
                deleted += 1
    return deleted


def load_raw(path: str | Path):
    """Read a stored payload back, plain or gzipped."""
    p = Path(path)
    if p.suffix == ".gz":
        with gzip.open(p, "rt", encoding="utf-8") as f:
            return json.load(f)
    return json.loads(p.read_text(encoding="utf-8"))
