"""A run folder: one video's artifacts, one JSON file per stage, and a resumable stage ledger.

Every stage writes its output through `RunDir.save(name, data)` and marks itself done, so an
interrupted run (crash, reboot, quota) continues from the first stage that did not finish.
"""

from __future__ import annotations

import datetime as dt
import json
import re
import sys
import time
import traceback
from pathlib import Path
from typing import Any

from explainer import config


def slugify(text: str, max_len: int = 48) -> str:
    text = re.sub(r"[^a-zA-Z0-9]+", "-", text.lower()).strip("-")
    return text[:max_len].rstrip("-") or "video"


def now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat()


class RunDir:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.mkdir(parents=True, exist_ok=True)
        self.state_file = self.path / "state.json"
        self.log_file = self.path / "run.log"
        self.state: dict[str, Any] = (
            json.loads(self.state_file.read_text()) if self.state_file.exists() else {"stages": {}}
        )

    # -- creation -------------------------------------------------------------------------
    @classmethod
    def create(cls, topic: str, style: str | None = None, extra: dict | None = None) -> "RunDir":
        date = dt.date.today().isoformat()
        base = config.RUNS_DIR / f"{date}_{slugify(topic)}"
        path, n = base, 2
        while path.exists():
            path = Path(f"{base}-{n}")
            n += 1
        run = cls(path)
        run.state.update({
            "topic": topic,
            "style": style or config.DEFAULT_STYLE,
            "created": now_iso(),
            "as_of": date,
            **(extra or {}),
        })
        run._write_state()
        return run

    # -- artifacts ------------------------------------------------------------------------
    def file(self, name: str) -> Path:
        return self.path / name

    def save(self, name: str, data: Any) -> Path:
        p = self.file(name if "." in name else f"{name}.json")
        tmp = p.with_suffix(p.suffix + ".tmp")
        tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False))
        tmp.replace(p)
        return p

    def load(self, name: str, default: Any = None) -> Any:
        p = self.file(name if "." in name else f"{name}.json")
        if not p.exists():
            return default
        return json.loads(p.read_text())

    # -- stage ledger ---------------------------------------------------------------------
    def done(self, stage: str) -> bool:
        return self.state["stages"].get(stage, {}).get("status") == "done"

    def mark(self, stage: str, status: str, **info: Any) -> None:
        entry = self.state["stages"].setdefault(stage, {})
        if status == "done":                     # a stage that passes is no longer gate-failed
            entry.pop("error", None)
            entry.pop("gate", None)
        entry.update({"status": status, "at": now_iso(), **info})
        self._write_state()

    def reset_from(self, stage: str, order: list[str]) -> None:
        """Forget `stage` and every later stage so they run again."""
        if stage not in order:
            raise ValueError(f"unknown stage {stage!r}; stages: {', '.join(order)}")
        for s in order[order.index(stage):]:
            self.state["stages"].pop(s, None)
        self._write_state()

    def _write_state(self) -> None:
        tmp = self.state_file.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.state, indent=2, ensure_ascii=False))
        tmp.replace(self.state_file)

    # -- logging --------------------------------------------------------------------------
    def log(self, msg: str) -> None:
        line = f"[{time.strftime('%H:%M:%S')}] {msg}"
        print(line, flush=True)
        with self.log_file.open("a") as fh:
            fh.write(line + "\n")

    def log_exception(self, stage: str, exc: BaseException) -> None:
        self.log(f"stage {stage} failed: {type(exc).__name__}: {exc}")
        with self.log_file.open("a") as fh:
            traceback.print_exception(exc, file=fh)
        traceback.print_exception(exc, file=sys.stderr)


_current: RunDir | None = None


def set_current(run: RunDir | None) -> None:
    global _current
    _current = run


def log(msg: str) -> None:
    """Log to the active run if there is one, else stdout."""
    if _current is not None:
        _current.log(msg)
    else:
        print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)
