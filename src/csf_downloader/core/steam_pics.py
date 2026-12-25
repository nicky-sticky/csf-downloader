import asyncio
import concurrent.futures
import gzip
import logging
import struct
import time
from typing import Any

import aiohttp
import vdf
from steam.core.msg import MsgProto
from steam.enums import EResult
from steam.enums.emsg import EMsg
from steam.steamid import SteamID

logger = logging.getLogger(__name__)

CM_LIST_URL = (
    "https://api.steampowered.com/ISteamDirectory/GetCMListForConnect/v1/?cellid=0&cmtype=websockets&format=json"
)
EMSG_CLIENT_HELLO = 9805
PROTO_MASK = 0x80000000
STEAM_PROTOCOL_VERSION = 65580
STEAM_CLIENT_PACKAGE_VERSION = 1777
DEFAULT_MAX_CM_ATTEMPTS = 5
DEFAULT_BATCH_SIZE = 250
DEFAULT_TIMEOUT = 20.0


def _encode_varint(value: int) -> bytes:
    """Encode an unsigned integer as a protobuf base-128 varint."""
    out = bytearray()
    remaining = value
    while True:
        byte = remaining & 0x7F
        remaining >>= 7
        out.append(byte | 0x80 if remaining else byte)
        if not remaining:
            break
    return bytes(out)


def _build_client_hello(protocol_version: int = STEAM_PROTOCOL_VERSION) -> bytes:
    """Build a raw protobuf ClientHello frame for Steam WebSocket CM handshakes."""
    body = b"\x08" + _encode_varint(protocol_version)
    return struct.pack("<II", EMSG_CLIENT_HELLO | PROTO_MASK, 0) + body


def _parse_emsg(packet: bytes) -> int:
    """Extract the stripped EMsg integer identifier from a Steam CM packet."""
    if len(packet) < 4:
        return 0
    return struct.unpack_from("<I", packet, 0)[0] & ~PROTO_MASK


def _unpack_cm_packets(raw: bytes) -> list[bytes]:
    """Unpack a raw CM message, expanding EMsg.Multi envelopes recursively."""
    if len(raw) < 4:
        return [raw]

    if _parse_emsg(raw) != int(EMsg.Multi):
        return [raw]

    multi = MsgProto(EMsg.Multi, raw)
    payload = gzip.decompress(multi.body.message_body) if multi.body.size_unzipped else multi.body.message_body

    packets: list[bytes] = []
    offset = 0
    total = len(payload)
    while offset + 4 <= total:
        size = struct.unpack_from("<I", payload, offset)[0]
        offset += 4
        if offset + size > total:
            break
        subpacket = payload[offset : offset + size]
        offset += size
        if _parse_emsg(subpacket) == int(EMsg.Multi):
            packets.extend(_unpack_cm_packets(subpacket))
        else:
            packets.append(subpacket)
    return packets


def _parse_app_vdf_buffer(buffer: bytes) -> dict[str, Any]:
    """Decode a PICS text VDF appinfo buffer into a Python dictionary."""
    if not buffer:
        return {}
    text = buffer.rstrip(b"\x00").decode("utf-8", "replace")
    parsed = vdf.loads(text)
    if isinstance(parsed, dict):
        appinfo = parsed.get("appinfo")
        if isinstance(appinfo, dict):
            return appinfo
    return {}


async def _fetch_ws_cm_servers(session: aiohttp.ClientSession, timeout: float = 10.0) -> list[str]:
    """Query Steam's directory WebAPI for available WebSocket CM endpoints."""
    req_timeout = aiohttp.ClientTimeout(total=timeout)
    async with session.get(CM_LIST_URL, timeout=req_timeout) as response:
        response.raise_for_status()
        payload = await response.json()

    serverlist = payload.get("response", {}).get("serverlist", [])
    endpoints: list[str] = []
    for entry in serverlist:
        if not isinstance(entry, dict):
            continue
        endpoint = entry.get("endpoint")
        if endpoint and entry.get("type", "websockets") == "websockets":
            endpoints.append(str(endpoint))
    return endpoints


async def _receive_binary(ws: aiohttp.ClientWebSocketResponse, deadline: float) -> bytes:
    """Receive the next binary WebSocket message before the monotonic deadline."""
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError("Timed out waiting for Steam CM response")

    msg = await ws.receive(timeout=remaining)
    if msg.type == aiohttp.WSMsgType.BINARY:
        return bytes(msg.data)
    if msg.type in (aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSING, aiohttp.WSMsgType.CLOSED):
        raise ConnectionError(f"Steam CM WebSocket closed (code={ws.close_code})")
    if msg.type == aiohttp.WSMsgType.ERROR:
        raise ConnectionError(f"Steam CM WebSocket error: {ws.exception()}")
    raise ConnectionError(f"Unexpected Steam CM WebSocket frame type: {msg.type}")


async def _anonymous_logon_ws(ws: aiohttp.ClientWebSocketResponse, timeout: float = DEFAULT_TIMEOUT) -> tuple[int, int]:
    """Perform ClientHello + anonymous ClientLogon over an open Steam WebSocket CM."""
    await ws.send_bytes(_build_client_hello(STEAM_PROTOCOL_VERSION))

    logon = MsgProto(EMsg.ClientLogon)
    logon.header.steamid = SteamID(type="AnonUser", universe="Public")
    logon.body.protocol_version = STEAM_PROTOCOL_VERSION
    logon.body.client_package_version = STEAM_CLIENT_PACKAGE_VERSION
    logon.body.supports_rate_limit_response = True
    await ws.send_bytes(logon.serialize())

    deadline = time.monotonic() + timeout
    while True:
        raw = await _receive_binary(ws, deadline)
        for packet in _unpack_cm_packets(raw):
            if _parse_emsg(packet) == int(EMsg.ClientLogOnResponse):
                resp = MsgProto(EMsg.ClientLogOnResponse, packet)
                eresult = EResult(resp.body.eresult)
                if eresult != EResult.OK:
                    raise ConnectionError(f"Steam anonymous logon rejected: {eresult!r}")
                return int(resp.header.steamid), int(resp.header.client_sessionid)


async def _fetch_access_tokens_ws(
    ws: aiohttp.ClientWebSocketResponse,
    steam_id: int,
    session_id: int,
    app_ids: list[int],
    timeout: float = 15.0,
) -> dict[int, int]:
    """Request PICS access tokens for a batch of Steam App IDs."""
    if not app_ids:
        return {}

    req = MsgProto(EMsg.ClientPICSAccessTokenRequest)
    req.header.steamid = steam_id
    req.header.client_sessionid = session_id
    req.body.appids.extend(app_ids)
    await ws.send_bytes(req.serialize())

    deadline = time.monotonic() + timeout
    while True:
        raw = await _receive_binary(ws, deadline)
        for packet in _unpack_cm_packets(raw):
            if _parse_emsg(packet) == int(EMsg.ClientPICSAccessTokenResponse):
                resp = MsgProto(EMsg.ClientPICSAccessTokenResponse, packet)
                return {int(entry.appid): int(entry.access_token) for entry in resp.body.app_access_tokens}


async def _fetch_batch_over_ws(
    ws: aiohttp.ClientWebSocketResponse,
    steam_id: int,
    session_id: int,
    app_ids: list[int],
    timeout: float = DEFAULT_TIMEOUT,
) -> dict[int, dict[str, Any]]:
    """Fetch PICS product info for a single batch of App IDs over an authenticated WebSocket."""
    if not app_ids:
        return {}

    tokens: dict[int, int] = {}
    try:
        tokens = await _fetch_access_tokens_ws(ws, steam_id, session_id, app_ids, timeout=min(timeout, 15.0))
    except Exception as e:
        logger.debug(f"Steam PICS access token request failed; continuing without tokens: {e}")

    req = MsgProto(EMsg.ClientPICSProductInfoRequest)
    req.header.steamid = steam_id
    req.header.client_sessionid = session_id
    for aid in app_ids:
        app_entry = req.body.apps.add()
        app_entry.appid = aid
        if aid in tokens:
            app_entry.access_token = tokens[aid]
    req.body.meta_data_only = False
    req.body.num_prev_failed = 0
    req.body.supports_package_tokens = 1
    await ws.send_bytes(req.serialize())

    results: dict[int, dict[str, Any]] = {}
    deadline = time.monotonic() + timeout
    while True:
        raw = await _receive_binary(ws, deadline)
        done = False
        for packet in _unpack_cm_packets(raw):
            if _parse_emsg(packet) != int(EMsg.ClientPICSProductInfoResponse):
                continue
            resp = MsgProto(EMsg.ClientPICSProductInfoResponse, packet)
            for app in resp.body.apps:
                results[int(app.appid)] = _parse_app_vdf_buffer(app.buffer)
            if not resp.body.response_pending:
                done = True
            else:
                deadline = time.monotonic() + timeout
        if done:
            return results


async def _fetch_steam_pics_apps_async(
    app_ids: list[int],
    *,
    max_cm_attempts: int = DEFAULT_MAX_CM_ATTEMPTS,
    batch_size: int = DEFAULT_BATCH_SIZE,
    timeout: float = DEFAULT_TIMEOUT,
) -> dict[int, dict[str, Any]]:
    """Connect anonymously to a Steam WebSocket CM and fetch PICS appinfo records."""
    unique_ids = list(dict.fromkeys(app_ids))
    if not unique_ids:
        return {}

    async with aiohttp.ClientSession() as session:
        endpoints = await _fetch_ws_cm_servers(session, timeout=min(timeout, 10.0))
        if not endpoints:
            logger.warning("Steam directory API returned no WebSocket CM endpoints")
            return {}

        last_error: Exception | None = None
        for endpoint in endpoints[:max_cm_attempts]:
            ws_url = f"wss://{endpoint}/cmsocket/"
            try:
                async with session.ws_connect(ws_url, heartbeat=25.0) as ws:
                    steam_id, session_id = await _anonymous_logon_ws(ws, timeout=timeout)
                    apps_data: dict[int, dict[str, Any]] = {}
                    for start in range(0, len(unique_ids), batch_size):
                        chunk = unique_ids[start : start + batch_size]
                        batch_data = await _fetch_batch_over_ws(ws, steam_id, session_id, chunk, timeout=timeout)
                        apps_data.update(batch_data)
                    return apps_data
            except Exception as e:
                last_error = e
                logger.debug(f"Steam WebSocket CM {endpoint} failed: {e}")

        attempts = min(len(endpoints), max_cm_attempts)
        logger.warning(f"Failed to fetch Steam PICS info after trying {attempts} CM(s): {last_error}")
        return {}


def fetch_steam_pics_apps(
    app_ids: list[int],
    *,
    max_cm_attempts: int = DEFAULT_MAX_CM_ATTEMPTS,
    batch_size: int = DEFAULT_BATCH_SIZE,
    timeout: float = DEFAULT_TIMEOUT,
) -> dict[int, dict[str, Any]]:
    """Synchronously fetch Steam PICS appinfo dicts for one or more App IDs over WebSocket CM."""
    if not app_ids:
        return {}

    async def _runner() -> dict[int, dict[str, Any]]:
        return await _fetch_steam_pics_apps_async(
            app_ids,
            max_cm_attempts=max_cm_attempts,
            batch_size=batch_size,
            timeout=timeout,
        )

    try:
        try:
            asyncio.get_running_loop()
            in_running_loop = True
        except RuntimeError:
            in_running_loop = False

        if in_running_loop:
            with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
                return pool.submit(asyncio.run, _runner()).result()
        return asyncio.run(_runner())
    except Exception as e:
        logger.warning(f"Failed to retrieve Steam PICS product info: {e}")
        return {}
