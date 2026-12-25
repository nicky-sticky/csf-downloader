import base64
import hashlib
import logging
import os
import re
import struct
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from cryptography.hazmat.backends import default_backend
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

logger = logging.getLogger(__name__)

# Steam3 binary manifest section magic numbers (little-endian uint32)
MAGIC_PAYLOAD = 0x71F617D0
MAGIC_METADATA = 0x1F4812BE
MAGIC_SIGNATURE = 0x1B81B817
MAGIC_END = 0x32C415AB

_KNOWN_SECTIONS = frozenset({MAGIC_PAYLOAD, MAGIC_METADATA, MAGIC_SIGNATURE})
_DIRECTORY_FLAG = 0x40
_MAX_CHUNK_READ_BYTES = 134217728
_LUA_KEY_PATTERN = re.compile(r'addappid\((\d+),\s*1,\s*"([a-fA-F0-9]+)"\)')
_WINDOWS_DRIVE_PREFIX = re.compile(r"^[A-Za-z]:")


@dataclass
class ManifestRegistryResult:
    """Consolidated manifest parsing and collision resolution output."""

    registry: dict[str, dict[str, Any]]
    parsed_models: list[tuple[str, dict[str, Any]]]
    invalid_manifests: list[str]
    collisions: dict[str, list[dict[str, Any]]]


def is_valid_manifest_data(data: bytes) -> bool:
    """Return True if raw bytes form a structurally valid Steam3 binary manifest."""
    if not isinstance(data, bytes | bytearray) or len(data) < 12:
        return False

    offset = 0
    saw_payload = False
    saw_end = False

    while offset <= len(data) - 4:
        (magic,) = struct.unpack_from("<I", data, offset)
        offset += 4
        if magic == MAGIC_END:
            saw_end = True
            break

        if magic not in _KNOWN_SECTIONS or offset + 4 > len(data):
            return False

        (length,) = struct.unpack_from("<I", data, offset)
        offset += 4
        if offset + length > len(data):
            return False

        if magic == MAGIC_PAYLOAD:
            saw_payload = True
        offset += length

    return saw_payload and saw_end


def is_valid_manifest_file(path: str | Path) -> bool:
    """Return True if a file on disk is a structurally valid Steam3 binary manifest."""
    try:
        return is_valid_manifest_data(Path(path).read_bytes())
    except OSError:
        return False


def read_varint(data: bytes, off: int) -> tuple[int, int]:
    """Decode an unsigned base-128 protobuf varint starting at offset."""
    val, shift = 0, 0
    while off < len(data):
        byte = data[off]
        off += 1
        val |= (byte & 0x7F) << shift
        if not (byte & 0x80):
            break
        shift += 7
    return val, off


def read_proto(data: bytes, off: int) -> tuple[int, int | bytes | None, int]:
    """Decode a single protobuf tag-value field starting at offset."""
    tag, off = read_varint(data, off)
    wt = tag & 0x07
    if wt == 0:
        val, off = read_varint(data, off)
    elif wt == 1:
        if off + 8 > len(data):
            raise ValueError("Truncated 64-bit field in protobuf stream")
        (val,) = struct.unpack_from("<Q", data, off)
        off += 8
    elif wt == 2:
        msg_len, off = read_varint(data, off)
        if msg_len < 0 or off + msg_len > len(data):
            raise ValueError("Truncated length-delimited field in protobuf stream")
        val = data[off : off + msg_len]
        off += msg_len
    elif wt == 5:
        if off + 4 > len(data):
            raise ValueError("Truncated 32-bit field in protobuf stream")
        (val,) = struct.unpack_from("<I", data, off)
        off += 4
    else:
        val = None
        if wt == 3:
            while off < len(data):
                nested_tag, off = read_varint(data, off)
                if (nested_tag & 7) == 4:
                    break
    return tag >> 3, val, off


def _parse_chunk(data: bytes) -> dict[str, Any]:
    """Parse a single protobuf ChunkData message."""
    chunk: dict[str, Any] = {"sha": "", "offset": 0, "size": 0}
    cs = 0
    while cs < len(data):
        kn, kv, cs = read_proto(data, cs)
        if kn == 1 and isinstance(kv, bytes):
            chunk["sha"] = kv.hex()
        elif kn == 3 and isinstance(kv, int):
            chunk["offset"] = kv
        elif kn == 4 and isinstance(kv, int):
            chunk["size"] = kv
    return chunk


def _parse_file_mapping(data: bytes) -> dict[str, Any]:
    """Parse a single protobuf FileMapping message."""
    entry: dict[str, Any] = {"name": "", "size": 0, "flags": 0, "sha": "", "chunks": []}
    sub = 0
    while sub < len(data):
        sn, sv, sub = read_proto(data, sub)
        if sn == 1 and isinstance(sv, bytes):
            entry["name"] = sv.decode("utf-8", "ignore")
        elif sn == 2 and isinstance(sv, int):
            entry["size"] = sv
        elif sn == 3 and isinstance(sv, int):
            entry["flags"] = sv
        elif sn == 4:
            entry["sha_filename"] = sv.hex() if isinstance(sv, bytes) else sv
        elif sn == 5:
            entry["sha"] = sv.hex() if isinstance(sv, bytes) else sv
        elif sn == 6 and isinstance(sv, bytes):
            entry["chunks"].append(_parse_chunk(sv))
    return entry


def parse_manifest(source: str | Path | bytes) -> dict[str, Any] | None:
    """Parse a binary Steam3 manifest file or raw payload into a dictionary model."""
    try:
        data = bytes(source) if isinstance(source, bytes | bytearray) else Path(source).read_bytes()
        if not is_valid_manifest_data(data):
            return None

        manifest: dict[str, Any] = {"files": [], "metadata": {}}
        offset = 0
        while offset <= len(data) - 4:
            (magic,) = struct.unpack_from("<I", data, offset)
            offset += 4
            if magic == MAGIC_END:
                break
            (length,) = struct.unpack_from("<I", data, offset)
            section = data[offset + 4 : offset + 4 + length]
            offset += 4 + length

            if magic == MAGIC_PAYLOAD:
                pos = 0
                while pos < len(section):
                    fn, fv, pos = read_proto(section, pos)
                    if fn == 1 and isinstance(fv, bytes):
                        entry = _parse_file_mapping(fv)
                        if entry["name"]:
                            manifest["files"].append(entry)
            elif magic == MAGIC_METADATA:
                pos = 0
                while pos < len(section):
                    fn, fv, pos = read_proto(section, pos)
                    manifest["metadata"][fn] = fv

        return manifest
    except Exception as e:
        logger.error(f"Parse error {source if not isinstance(source, bytes | bytearray) else '<bytes>'}: {e}")
        return None


def decrypt_manifest_filename(base64_str: str, key: bytes) -> str:
    """Decrypt a base64-encoded manifest filename using Steam's AES ECB+CBC scheme."""
    try:
        ciphertext = base64.b64decode(base64_str.replace("\n", "").replace("\r", ""))
        iv_cipher = ciphertext[:16]
        actual_cipher = ciphertext[16:]

        cipher_ecb = Cipher(algorithms.AES(key), modes.ECB(), backend=default_backend())
        decryptor_ecb = cipher_ecb.decryptor()
        iv = decryptor_ecb.update(iv_cipher) + decryptor_ecb.finalize()

        cipher_cbc = Cipher(algorithms.AES(key), modes.CBC(iv), backend=default_backend())
        decryptor_cbc = cipher_cbc.decryptor()
        plaintext = decryptor_cbc.update(actual_cipher) + decryptor_cbc.finalize()

        pad_len = plaintext[-1]
        if 0 < pad_len <= 16 and plaintext[-pad_len:] == bytes([pad_len]) * pad_len:
            plaintext = plaintext[:-pad_len]

        if len(plaintext) > 0 and plaintext[-1] == 0:
            plaintext = plaintext[:-1]

        return plaintext.decode("utf-8", "ignore")
    except Exception as e:
        logger.error(f"Filename decryption failed: {e}")
        return base64_str


def hash_file_sha1(path: str | Path) -> str | None:
    """Calculate the hex SHA1 digest of a file on disk, or None on error."""
    h = hashlib.sha1()
    try:
        with open(path, "rb") as f:
            while chunk := f.read(1048576):
                h.update(chunk)
        return h.hexdigest()
    except OSError:
        return None


def verify_file_against_entry(
    path: Path,
    entry: dict[str, Any],
    *,
    prefix: str = "  ",
    log_progress: bool = False,
) -> bool:
    """Return True if a physical file on disk matches the manifest entry's size and SHA1 digests."""
    name = entry.get("name", path.name)
    expected_size = entry.get("size")
    try:
        actual_size = path.stat().st_size
    except OSError:
        return False

    if expected_size is not None and actual_size != expected_size:
        if log_progress:
            logger.warning(f"{prefix} SIZE MISMATCH {name}: expected {expected_size} bytes, got {actual_size} bytes")
        return False

    size_mb = actual_size / (1024 * 1024)
    chunks = sorted(entry.get("chunks", []), key=lambda x: x.get("offset", 0))
    if chunks:
        if log_progress:
            logger.info(f"{prefix} Auditing  {name} ({size_mb:.1f} MB, {len(chunks)} chunks)")
        try:
            with open(path, "rb") as f:
                for chunk in chunks:
                    sz, off = chunk.get("size", 0), chunk.get("offset", 0)
                    if sz < 0 or off < 0 or sz > _MAX_CHUNK_READ_BYTES or (off + sz) > actual_size:
                        return False
                    f.seek(off)
                    if hashlib.sha1(f.read(sz)).hexdigest() != chunk["sha"]:
                        return False
            return True
        except OSError:
            return False

    sha = entry.get("sha")
    if sha and sha != "0" * 40:
        if log_progress:
            logger.info(f"{prefix} Hashing   {name} ({size_mb:.1f} MB) [Full]")
        return hash_file_sha1(path) == sha

    return True


def is_empty_file_entry(entry: dict[str, Any]) -> bool:
    """Return True if a non-directory entry is a zero-byte whiteout without chunks or content hash."""
    if entry.get("flags", 0) & _DIRECTORY_FLAG:
        return False
    sha = entry.get("sha") or ""
    return entry.get("size", 0) == 0 and not entry.get("chunks") and (not sha or sha == "0" * 40)


def _entry_content_signature(entry: dict[str, Any]) -> tuple[Any, ...]:
    """Build a comparable content signature for a non-directory manifest entry."""
    sha = entry.get("sha") or ""
    if sha == "0" * 40:
        sha = ""
    if sha:
        return (entry.get("size", 0), sha)
    chunks = tuple((c.get("offset", 0), c.get("size", 0), c.get("sha", "")) for c in entry.get("chunks", []))
    return (entry.get("size", 0), "", chunks)


def extract_depot_id(manifest_filename: str) -> int:
    """Extract numeric depot ID prefix from a manifest filename, defaulting to 0."""
    try:
        return int(manifest_filename.split("_")[0])
    except (ValueError, IndexError):
        return 0


def load_depot_keys(
    manifest_build_dir: str | Path,
    extra_keys: dict[str, str | bytes] | None = None,
) -> dict[str, bytes]:
    """Load depot decryption keys from .lua files, .depotkey binaries, and explicit overrides."""
    manifest_build_path = Path(manifest_build_dir)
    keys: dict[str, bytes] = {}

    if manifest_build_path.is_dir():
        for lf in sorted(manifest_build_path.iterdir(), key=lambda p: p.name):
            if lf.is_file() and lf.suffix.lower() == ".lua":
                try:
                    content = lf.read_text(encoding="utf-8")
                    for match in _LUA_KEY_PATTERN.finditer(content):
                        keys[match.group(1)] = bytes.fromhex(match.group(2))
                except Exception as e:
                    logger.warning(f"Failed to read keys from {lf.name}: {e}")
            elif lf.is_file() and lf.suffix.lower() == ".depotkey":
                depotid = lf.stem
                if depotid.isdigit():
                    try:
                        keys[depotid] = lf.read_bytes()
                    except OSError as e:
                        logger.warning(f"Failed to read key from {lf.name}: {e}")

    for depotid, raw_key in (extra_keys or {}).items():
        if isinstance(raw_key, bytes | bytearray):
            keys[str(depotid)] = bytes(raw_key)
        elif isinstance(raw_key, str) and raw_key:
            try:
                keys[str(depotid)] = bytes.fromhex(raw_key)
            except ValueError:
                logger.warning(f"Invalid hex key ignored for depot {depotid}")

    return keys


def sanitize_manifest_path(raw_name: str) -> str | None:
    """Validate and normalize a manifest relative path, returning None if unsafe."""
    normalized = raw_name.replace("\\", "/")
    if not normalized or normalized.startswith("/") or _WINDOWS_DRIVE_PREFIX.match(normalized):
        return None
    parts = [part for part in normalized.split("/") if part and part != "."]
    if not parts or any(part == ".." for part in parts):
        return None
    return os.sep.join(parts)


def build_master_registry(
    manifest_build_dir: str | Path,
    manifests: list[str],
    extra_keys: dict[str, str | bytes] | None = None,
) -> ManifestRegistryResult:
    """Parse manifests, resolve multi-depot collisions deterministically, and track conflicts."""
    manifest_build_path = Path(manifest_build_dir)
    parsed_models: list[tuple[str, dict[str, Any]]] = []
    invalid_manifests: list[str] = []

    for name in sorted(manifests, key=lambda m: (extract_depot_id(m), m)):
        model = parse_manifest(manifest_build_path / name)
        if model is None:
            logger.warning(f"Empty or unparseable manifest: {name}")
            invalid_manifests.append(name)
        elif not model.get("files"):
            logger.warning(f"Empty manifest (no file entries): {name}")
        else:
            parsed_models.append((name, model))

    if not parsed_models:
        return ManifestRegistryResult(
            registry={},
            parsed_models=[],
            invalid_manifests=invalid_manifests,
            collisions={},
        )

    keys = load_depot_keys(manifest_build_path, extra_keys=extra_keys)
    registry: dict[str, dict[str, Any]] = {}
    candidates_by_path: dict[str, list[dict[str, Any]]] = {}

    for m_name, m_model in parsed_models:
        is_encrypted = m_model.get("metadata", {}).get(4) == 1
        depot_id = extract_depot_id(m_name)
        key = keys.get(str(depot_id))

        for entry in m_model["files"]:
            if is_encrypted and key:
                entry["name"] = decrypt_manifest_filename(entry["name"], key)

            name = sanitize_manifest_path(entry["name"])
            if name is None:
                logger.warning(f"Skipping unsafe manifest entry path in {m_name}: {entry['name']!r}")
                continue
            entry["name"] = name
            candidate = {"entry": entry, "manifest": m_name, "depot_id": depot_id}

            if not (entry.get("flags", 0) & _DIRECTORY_FLAG):
                candidates_by_path.setdefault(name, []).append(candidate)

            # Highest Depot ID wins, except a 0-byte whiteout stub must not shadow a non-empty file.
            existing = registry.get(name)
            if existing is None or (
                depot_id >= existing["depot_id"]
                and not (
                    is_empty_file_entry(entry)
                    and not (existing["entry"].get("flags", 0) & _DIRECTORY_FLAG)
                    and not is_empty_file_entry(existing["entry"])
                )
            ):
                registry[name] = candidate

    collisions: dict[str, list[dict[str, Any]]] = {}
    for name, candidates in candidates_by_path.items():
        if len(candidates) > 1:
            sigs = {_entry_content_signature(c["entry"]) for c in candidates}
            if len(sigs) > 1:
                collisions[name] = candidates

    return ManifestRegistryResult(
        registry=registry,
        parsed_models=parsed_models,
        invalid_manifests=invalid_manifests,
        collisions=collisions,
    )
