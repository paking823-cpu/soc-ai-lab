"""The spool folder: where alerts wait to be processed.

Layout under the spool dir:
  tmp/         the integration script writes here first
  incoming/    complete alert files, waiting
  processing/  the worker is busy with these
  done/        finished (kept a few days, then pruned)
  failed/      could not be read (kept for a human to look at)

Every move is os.replace inside one filesystem, so it is atomic: a file is
always in exactly one folder.
"""

from __future__ import annotations

import os
import time
from pathlib import Path

FOLDERS = ("tmp", "incoming", "processing", "done", "failed")


class Spool:
    """Small helper around the spool folders."""

    def __init__(self, root: str | Path):
        self.root = Path(root)

    def folder(self, name: str) -> Path:
        """Path of one spool sub-folder."""
        return self.root / name

    def ensure(self) -> None:
        """Create any missing folders (used in tests and local runs)."""
        for name in FOLDERS:
            self.folder(name).mkdir(parents=True, exist_ok=True)

    def list_incoming(self) -> list[Path]:
        """Waiting alert files, oldest first (names start with a UTC time)."""
        return sorted(p for p in self.folder("incoming").glob("*.json") if p.is_file())

    def claim(self, path: Path) -> Path | None:
        """Move a file from incoming/ to processing/. None if it vanished."""
        target = self.folder("processing") / path.name
        try:
            os.replace(path, target)
        except FileNotFoundError:
            return None
        return target

    def finish(self, path: Path, ok: bool) -> Path:
        """Move a processing/ file to done/ (ok) or failed/ (not ok)."""
        target = self.folder("done" if ok else "failed") / path.name
        os.replace(path, target)
        return target

    def recover(self) -> int:
        """Put files left in processing/ (after a crash) back into incoming/."""
        moved = 0
        for path in sorted(self.folder("processing").glob("*.json")):
            os.replace(path, self.folder("incoming") / path.name)
            moved += 1
        return moved

    def prune_done(self, days: int, now: float | None = None) -> int:
        """Delete files in done/ older than `days` days. Returns how many."""
        now = time.time() if now is None else now
        cutoff = now - days * 86400
        removed = 0
        for path in self.folder("done").glob("*.json"):
            try:
                if path.stat().st_mtime < cutoff:
                    path.unlink()
                    removed += 1
            except FileNotFoundError:
                pass
        return removed
