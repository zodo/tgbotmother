"""Low-level BotFather driver: send messages, press buttons, read what changed.

BotFather answers in two ways: it sends new messages, or it edits the message
whose inline button was pressed. After every action we poll the chat until
something new or edited has appeared and then stopped changing.
"""

import asyncio
import re
import time
from dataclasses import dataclass, field

from telethon import TelegramClient
from telethon.tl.custom.message import Message
from telethon.tl.types import ReplyInlineMarkup, ReplyKeyboardMarkup

BOTFATHER = "BotFather"
POLL_INTERVAL = 0.5
SETTLE_TIME = 1.2  # wait this long with no further change before returning


class BotFatherTimeout(TimeoutError):
    pass


class ButtonNotFound(LookupError):
    pass


@dataclass
class Reply:
    messages: list[dict] = field(default_factory=list)
    alert: str | None = None  # popup text from an inline button press

    def to_dict(self) -> dict:
        out: dict = {"messages": self.messages}
        if self.alert:
            out["alert"] = self.alert
        return out


def serialize(msg: Message) -> dict:
    markup = msg.reply_markup
    kind = None
    if isinstance(markup, ReplyInlineMarkup):
        kind = "inline"
    elif isinstance(markup, ReplyKeyboardMarkup):
        kind = "reply"
    rows = []
    for row in msg.buttons or []:
        cells = []
        for b in row:
            cell: dict = {"text": b.text}
            if b.url:
                cell["url"] = b.url
            cells.append(cell)
        rows.append(cells)
    out: dict = {"id": msg.id, "text": redact(msg.message or "")}
    if msg.edit_date:
        out["edited"] = True
    if kind:
        out["keyboard"] = kind
        out["buttons"] = rows
    if msg.media:
        out["media"] = type(msg.media).__name__
    return out


def _state(msg: Message):
    markup = msg.reply_markup.to_dict() if msg.reply_markup else None
    return (msg.edit_date, msg.message, markup)


TOKEN_RE = re.compile(r"\b\d{6,12}:[A-Za-z0-9_-]{30,}\b")


def redact(text: str) -> str:
    """Hide bot tokens; commands that need a token ask for it explicitly."""
    return TOKEN_RE.sub("<bot token hidden>", text)


class BotFather:
    def __init__(self, client: TelegramClient, timeout: float = 20.0):
        self.client = client
        self.timeout = timeout
        self._peer = None

    async def peer(self):
        if self._peer is None:
            self._peer = await self.client.get_input_entity(BOTFATHER)
        return self._peer

    async def _recent(self, limit: int = 15) -> list[Message]:
        return await self.client.get_messages(await self.peer(), limit=limit)

    async def _snapshot(self) -> dict[int, tuple]:
        return {m.id: _state(m) for m in await self._recent()}

    async def _wait_for_change(self, before: dict[int, tuple]) -> list[Message]:
        deadline = time.monotonic() + self.timeout
        changed: dict[int, Message] = {}
        last_change = None
        while time.monotonic() < deadline:
            await asyncio.sleep(POLL_INTERVAL)
            for m in await self._recent():
                if m.out:
                    continue
                if before.get(m.id) != _state(m):
                    prev = changed.get(m.id)
                    if prev is None or _state(prev) != _state(m):
                        changed[m.id] = m
                        last_change = time.monotonic()
            if last_change and time.monotonic() - last_change >= SETTLE_TIME:
                return [changed[i] for i in sorted(changed)]
        if changed:
            return [changed[i] for i in sorted(changed)]
        raise BotFatherTimeout(f"BotFather did not answer within {self.timeout:.0f}s")

    async def send(self, text: str | None = None, file: str | None = None) -> Reply:
        before = await self._snapshot()
        if file:
            await self.client.send_file(await self.peer(), file, caption=text or "", force_document=False)
        else:
            await self.client.send_message(await self.peer(), text or "")
        msgs = await self._wait_for_change(before)
        return Reply([serialize(m) for m in msgs])

    async def last(self, limit: int = 1) -> list[dict]:
        msgs = [m for m in await self._recent(limit=max(limit, 1) * 3) if not m.out][:limit]
        return [serialize(m) for m in reversed(msgs)]

    async def click(self, button: str, message_id: int | None = None) -> Reply:
        msg, target = await self._find_button(button, message_id)
        before = await self._snapshot()
        answer = await target.click()
        alert = getattr(answer, "message", None) if answer is not None else None
        if target.url:  # URL buttons open a link; nothing happens in the chat
            return Reply([], alert=f"url: {target.url}")
        try:
            msgs = await self._wait_for_change(before)
        except BotFatherTimeout:
            if alert:
                return Reply([], alert=alert)
            raise
        return Reply([serialize(m) for m in msgs], alert=alert)

    async def _find_button(self, wanted: str, message_id: int | None):
        if message_id is not None:
            candidates = [await self.client.get_messages(await self.peer(), ids=message_id)]
        else:
            candidates = [m for m in await self._recent() if not m.out and m.buttons]
        wanted_norm = wanted.strip().casefold()
        for msg in candidates:
            if msg is None or not msg.buttons:
                continue
            flat = [b for row in msg.buttons for b in row]
            for match in (
                lambda t: t == wanted,
                lambda t: t.strip().casefold() == wanted_norm,
                lambda t: wanted_norm in t.casefold(),
            ):
                hits = [b for b in flat if match(b.text)]
                if len(hits) == 1:
                    return msg, hits[0]
                if len(hits) > 1:
                    raise ButtonNotFound(
                        f"'{wanted}' matches several buttons: " + ", ".join(b.text for b in hits)
                    )
            if message_id is None:
                break  # only the newest message with buttons is considered
        available = [b.text for m in candidates[:1] if m and m.buttons for row in m.buttons for b in row]
        raise ButtonNotFound(f"No button '{wanted}'. Available: {available}")
