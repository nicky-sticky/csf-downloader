import contextlib
import errno
import json
import logging
import os
import re
import sys
import unicodedata
from pathlib import Path
from typing import Any

from filelock import FileLock, Timeout

logger = logging.getLogger(__name__)

_locks: dict[str, FileLock] = {}


# --- Platform Setup ---


def enable_ansi_utf8() -> None:
    """Enable ANSI escape sequences and UTF-8 output on Windows consoles."""
    if sys.platform != "win32":
        return
    os.system("")
    for stream in (sys.stdout, sys.stderr):
        with contextlib.suppress(Exception):
            stream.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]


# --- Formatting ---


def sanitize_filename(filename: str, replacement_char: str = "") -> str:
    """Sanitize a string for use as a cross-platform valid filename."""
    if not filename:
        return "unnamed"

    # 1. Normalize Unicode (NFC)
    filename = unicodedata.normalize("NFC", filename)

    # 2. Define illegal characters for Windows/Linux/macOS
    filename = re.sub(r'[<>:"/\\|?*\x00]', replacement_char, filename)

    # 3. Handle Unicode Categories (C=Control/Format, S=Symbols/Emojis)
    ignore_prefixes = ("C", "S")
    filename = "".join(c for c in filename if not any(unicodedata.category(c).startswith(p) for p in ignore_prefixes))

    # 4. Collapse multiple whitespaces into a single space
    filename = re.sub(r"\s+", " ", filename)

    # 5. Remove leading/trailing dots and spaces
    filename = filename.strip().rstrip(". ")

    # 6. Prevent Windows Reserved Names (CON, NUL, LPT1, etc.)
    reserved_pattern = r"^(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(\..*)?$"
    if re.match(reserved_pattern, filename, re.IGNORECASE):
        filename = f"{replacement_char}{filename}"

    if not filename:
        return "unnamed"

    return filename[:250]


# --- Data ---


def normalize_entry(entry: Any, field: str) -> str:
    """Safely extract a value from a metadata dictionary or fallback to string."""
    if isinstance(entry, dict):
        val = entry.get(field)
        if val is not None:
            return str(val)

    return str(entry)


# --- File I/O ---


def get_file_lock(path: str | Path, timeout: float = 30.0) -> FileLock:
    """Get a shared re-entrant FileLock for a given file path."""
    p = Path(path)
    lock_path = str(p.with_suffix(p.suffix + ".lock"))
    if lock_path not in _locks:
        _locks[lock_path] = FileLock(lock_path, timeout=timeout)
    lock = _locks[lock_path]
    lock.timeout = timeout
    return lock


def read_json(path: str | Path | None, default: Any = None) -> Any:
    """Load data from a JSON file with specified fallback."""
    fallback = {} if default is None else default
    if not path:
        return fallback

    p = Path(path)
    if not p.exists():
        return fallback

    try:
        with p.open("r", encoding="utf-8-sig") as f:
            return json.load(f)
    except Exception as e:
        logger.error(f"Failed to read JSON from {path}: {e}")

    return fallback


def _atomic_write_text(p: Path, text: str, lock: FileLock) -> None:
    """Write text atomically via temp file + replace, falling back to in-place on mountpoints."""
    tmp_path = p.with_suffix(p.suffix + ".tmp")
    replaced = False

    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        with lock:
            with tmp_path.open("w", encoding="utf-8") as f:
                f.write(text)
                f.flush()
                os.fsync(f.fileno())
            try:
                os.replace(tmp_path, p)
                replaced = True
            except OSError as e:
                if e.errno not in (errno.EBUSY, errno.EXDEV):
                    raise
                with p.open("w", encoding="utf-8") as f:
                    f.write(text)
                    f.flush()
                    os.fsync(f.fileno())
    finally:
        if not replaced:
            with contextlib.suppress(OSError):
                tmp_path.unlink(missing_ok=True)


def write_json(path: str | Path | None, data: Any, indent: int = 4, timeout: float = 30.0) -> bool:
    """Atomically write JSON data to a file, using a cross-process file lock."""
    if not path:
        return False

    p = Path(path)
    lock = get_file_lock(p, timeout=timeout)

    try:
        serialized = json.dumps(data, indent=indent)
        _atomic_write_text(p, serialized, lock)
        return True
    except Timeout:
        logger.error(f"Timed out waiting for lock on {path}")
    except Exception as e:
        logger.error(f"Failed to write JSON to {path}: {e}")

    return False


def save_text(path: str | Path | None, content: str | list[str], timeout: float = 30.0) -> bool:
    """Atomically write text content to a file, using a cross-process file lock."""
    if not path:
        return False

    p = Path(path)
    lock = get_file_lock(p, timeout=timeout)

    try:
        text = "\n".join(content) if isinstance(content, list) else content
        _atomic_write_text(p, text, lock)
        return True
    except Timeout:
        logger.error(f"Timed out waiting for lock on {path}")
    except Exception as e:
        logger.error(f"Failed to write text to {path}: {e}")

    return False
