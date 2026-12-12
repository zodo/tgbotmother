"""botmother's own Telegram session: a separate device, logged in by QR code."""

import asyncio
import json
import os
import platform
import time
from datetime import datetime, timezone

import segno
from telethon import TelegramClient
from telethon.errors import (
    PasswordHashInvalidError,
    PhoneCodeExpiredError,
    PhoneCodeInvalidError,
    SessionPasswordNeededError,
)

from . import __version__
from .config import CONFIG_DIR, SESSION_PATH, api_credentials


class NotLoggedIn(RuntimeError):
    pass


def make_client() -> TelegramClient:
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    os.chmod(CONFIG_DIR, 0o700)
    api_id, api_hash = api_credentials()
    # Telethon appends ".session" itself.
    client = TelegramClient(
        str(SESSION_PATH.with_suffix("")),
        api_id,
        api_hash,
        device_model="botmother",
        system_version=f"{platform.system()} {platform.release()}",
        app_version=__version__,
    )
    return client


def _protect_session_file() -> None:
    if SESSION_PATH.exists():
        os.chmod(SESSION_PATH, 0o600)


async def connected_client() -> TelegramClient:
    """A connected, authorized client, or NotLoggedIn."""
    client = make_client()
    await client.connect()
    if not await client.is_user_authorized():
        await client.disconnect()
        raise NotLoggedIn("Not logged in. Run: botmother login qr (or login phone)")
    return client


PENDING_LOGIN = CONFIG_DIR / "pending-login.json"
QR_PNG = CONFIG_DIR / "login-qr.png"


class LoginError(RuntimeError):
    """A login step failed; .code is a stable machine-readable reason."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


async def _logged_in_result(client: TelegramClient, status: str = "logged_in") -> dict:
    _protect_session_file()
    PENDING_LOGIN.unlink(missing_ok=True)
    QR_PNG.unlink(missing_ok=True)
    return {"status": status, "user": _user_info(await client.get_me())}


async def login_status() -> dict:
    client = make_client()
    await client.connect()
    try:
        if await client.is_user_authorized():
            return await _logged_in_result(client)
        out: dict = {"status": "logged_out", "next": "botmother login qr (or: login phone <number>)"}
        if PENDING_LOGIN.exists():
            out["pending"] = json.loads(PENDING_LOGIN.read_text()).get("step")
        return out
    finally:
        await client.disconnect()


def qr_text(data: str) -> str:
    """The QR code as Unicode half-blocks, two module rows per line.

    Light modules are drawn as blocks, dark ones as spaces, so it reads correctly on a
    dark background (most terminals and chat apps). Paste it inside a code block.
    """
    matrix = [list(row) for row in segno.make(data, error="l").matrix]
    border = 2
    size = len(matrix[0]) + 2 * border
    light_row = [0] * size
    rows = [light_row] * border + [[0] * border + r + [0] * border for r in matrix] + [light_row] * border
    if len(rows) % 2:
        rows.append(light_row)
    chars = {(0, 0): "█", (0, 1): "▀", (1, 0): "▄", (1, 1): " "}
    return "\n".join("".join(chars[(top[x], bottom[x])] for x in range(size))
                     for top, bottom in zip(rows[::2], rows[1::2]))


async def login_qr(timeout: float, emit) -> dict:
    """Show a QR code (as a PNG file and a tg:// link) until it is approved.

    emit() gets one event per new QR code so an agent can show it to the user.
    """
    client = make_client()
    await client.connect()
    try:
        if await client.is_user_authorized():
            return await _logged_in_result(client, "already_logged_in")
        qr = await client.qr_login()
        deadline = time.monotonic() + timeout
        while True:
            segno.make(qr.url, error="l").save(str(QR_PNG), scale=8, border=2)
            os.chmod(QR_PNG, 0o600)
            emit({
                "status": "scan_qr",
                "qr_png": str(QR_PNG),
                "qr_text": qr_text(qr.url),
                "url": qr.url,
                "expires": qr.expires.isoformat(),
                "instructions": (
                    "Show the user qr_text inside a code block (or open qr_png if there's a screen). "
                    "They scan it with Telegram on their phone: Settings > Devices > Link Desktop Device. "
                    "A new code is printed about every 30s; show the newest one."
                ),
            })
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise LoginError("qr_timeout", "Nobody scanned the QR code in time. Run login qr again.")
            wait = min(remaining, max(5.0, (qr.expires - datetime.now(timezone.utc)).total_seconds()))
            try:
                await qr.wait(timeout=wait)
                return await _logged_in_result(client)
            except asyncio.TimeoutError:
                if time.monotonic() >= deadline:
                    raise LoginError("qr_timeout", "Nobody scanned the QR code in time. Run login qr again.")
                await qr.recreate()
            except SessionPasswordNeededError:
                _save_pending({"step": "password"})
                return {"status": "password_needed", "next": "botmother login password (password on stdin or in BOTMOTHER_2FA_PASSWORD)"}
    finally:
        QR_PNG.unlink(missing_ok=True)
        await client.disconnect()
        _protect_session_file()


async def login_phone(phone: str) -> dict:
    """Step 1 of phone login: Telegram sends a code to the user's Telegram app."""
    client = make_client()
    await client.connect()
    try:
        if await client.is_user_authorized():
            return await _logged_in_result(client, "already_logged_in")
        sent = await client.send_code_request(phone)
        _save_pending({"step": "code", "phone": phone, "phone_code_hash": sent.phone_code_hash})
        return {"status": "code_sent", "next": "Ask the user for the login code Telegram sent them, then: botmother login code <code>"}
    finally:
        await client.disconnect()
        _protect_session_file()


async def login_code(code: str) -> dict:
    pending = _load_pending("code")
    client = make_client()
    await client.connect()
    try:
        try:
            await client.sign_in(pending["phone"], code, phone_code_hash=pending["phone_code_hash"])
        except SessionPasswordNeededError:
            _save_pending({"step": "password"})
            return {"status": "password_needed", "next": "botmother login password (password on stdin or in BOTMOTHER_2FA_PASSWORD)"}
        except (PhoneCodeInvalidError, PhoneCodeExpiredError) as e:
            raise LoginError("bad_code", f"{type(e).__name__}: {e}") from e
        return await _logged_in_result(client)
    finally:
        await client.disconnect()
        _protect_session_file()


async def login_password(password: str) -> dict:
    _load_pending("password")
    client = make_client()
    await client.connect()
    try:
        try:
            await client.sign_in(password=password)
        except PasswordHashInvalidError as e:
            raise LoginError("bad_password", "Wrong two-step verification password.") from e
        return await _logged_in_result(client)
    finally:
        await client.disconnect()
        _protect_session_file()


def _save_pending(data: dict) -> None:
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    PENDING_LOGIN.write_text(json.dumps(data))
    os.chmod(PENDING_LOGIN, 0o600)


def _load_pending(step: str) -> dict:
    if not PENDING_LOGIN.exists():
        raise LoginError("no_pending_login", "No login in progress. Start with: botmother login qr, or botmother login phone <number>")
    data = json.loads(PENDING_LOGIN.read_text())
    if data.get("step") != step:
        raise LoginError("wrong_step", f"The login is waiting for step '{data.get('step')}', not '{step}'.")
    return data


async def logout() -> dict:
    client = make_client()
    await client.connect()
    try:
        if await client.is_user_authorized():
            await client.log_out()  # ends the session on Telegram's side too
    finally:
        await client.disconnect()
    for path in (SESSION_PATH, SESSION_PATH.with_name(SESSION_PATH.name + "-journal"), PENDING_LOGIN, QR_PNG,
                 CONFIG_DIR / "webapp-session.json"):
        path.unlink(missing_ok=True)
    return {"status": "logged_out"}


def _user_info(user) -> dict:
    return {
        "id": user.id,
        "username": user.username,
        "name": " ".join(p for p in (user.first_name, user.last_name) if p),
    }
