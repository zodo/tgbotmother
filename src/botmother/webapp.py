"""Thin client for BotFather's Mini App internal API (webappinternal.telegram.org/botfather).

Undocumented and may change. Auth: get the Mini App's initData through the official
messages.requestMainWebView call, then POST method=auth. That sets a cookie session,
which is cached in ~/.config/botmother/webapp-session.json and renewed when it expires.
"""

import json
import os
import re
import urllib.parse as up
from html.parser import HTMLParser
from pathlib import Path

import httpx
from telethon import functions, types

from .botfather import redact
from .config import CONFIG_DIR
from .session import connected_client

BASE = "https://webappinternal.telegram.org"
ROOT = "/botfather"
JS_URL = BASE + "/js/botfather.js"
SESSION_FILE = CONFIG_DIR / "webapp-session.json"
XHR = {"X-Requested-With": "XMLHttpRequest"}
UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) botmother"


class WebAppError(RuntimeError):
    def __init__(self, code: str, message: str, data: dict | None = None):
        super().__init__(message)
        self.code = code
        self.data = data


def redact_deep(value):
    if isinstance(value, str):
        return redact(value)
    if isinstance(value, list):
        return [redact_deep(v) for v in value]
    if isinstance(value, dict):
        return {k: redact_deep(v) for k, v in value.items()}
    return value


def form_params(params: dict) -> list[tuple[str, str]]:
    """Flatten nested params the way jQuery.param does: settings[menu_button][url]=...

    None becomes "", booleans "true"/"false". Lists of plain values use key[];
    lists of objects use key[0][field].
    """
    out: list[tuple[str, str]] = []

    def add(key: str, value) -> None:
        if isinstance(value, dict):
            for k, v in value.items():
                add(f"{key}[{k}]", v)
        elif isinstance(value, list):
            for i, v in enumerate(value):
                add(f"{key}[{i if isinstance(v, (dict, list)) else ''}]", v)
        elif value is None:
            out.append((key, ""))
        elif isinstance(value, bool):
            out.append((key, "true" if value else "false"))
        else:
            out.append((key, str(value)))

    for k, v in params.items():
        add(k, v)
    return out


def _strip_js_strings(code: str) -> str:
    return re.sub(r"`(?:\\.|[^`\\])*`|'(?:\\.|[^'\\])*'|\"(?:\\.|[^\"\\])*\"", "S", code)


def _object_literal(js: str, start: int) -> str | None:
    """The {...} starting at js[start] (brace-matched), or None."""
    if start >= len(js) or js[start] != "{":
        return None
    depth = 0
    for i in range(start, len(js)):
        if js[i] == "{":
            depth += 1
        elif js[i] == "}":
            depth -= 1
            if depth == 0:
                return js[start : i + 1]
    return None


def _param_paths(obj: str) -> set[str]:
    """Key paths in a JS object literal: {bid: x, settings: {menu_button: {url}}} -> bid, settings[menu_button][url]."""
    body = _strip_js_strings(obj[1:-1])  # inside the outer braces
    paths: set[str] = set()
    stack: list[str] = []
    for m in re.finditer(r"(\w+)\s*:\s*(\{)?|(\{)|(\})|\.\.\.(\w+)", body):
        key, opens, bare_open, close, spread = m.groups()
        prefix = "".join(f"[{k}]" if i else k for i, k in enumerate(stack))
        if key:
            path = f"{prefix}[{key}]" if stack else key
            if opens:
                stack.append(key)
            else:
                paths.add(path)
        elif bare_open:
            stack.append("")  # an inner object that isn't a value we track (e.g. a callback)
        elif close and stack:
            stack.pop()
    return {p for p in paths if "[]" not in p and not p.startswith("[")}


def _form_dict(pairs: list[tuple[str, str]]) -> dict[str, str | list[str]]:
    """httpx wants a dict; repeated keys (key[]) become lists."""
    out: dict[str, str | list[str]] = {}
    for k, v in pairs:
        if k in out:
            prev = out[k]
            out[k] = (prev if isinstance(prev, list) else [prev]) + [v]
        else:
            out[k] = v
    return out


class BotFatherWeb:
    def __init__(self):
        self.http = httpx.AsyncClient(
            headers={"User-Agent": UA, "Origin": BASE},
            follow_redirects=True,
            timeout=30,
        )
        self.api_url: str | None = None
        self._load_session()

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        await self.http.aclose()

    # --- session -----------------------------------------------------------

    def _load_session(self) -> None:
        if SESSION_FILE.exists():
            data = json.loads(SESSION_FILE.read_text())
            self.api_url = data.get("api_url")
            for name, value in data.get("cookies", {}).items():
                self.http.cookies.set(name, value, domain="webappinternal.telegram.org")

    def _save_session(self) -> None:
        cookies = {c.name: c.value for c in self.http.cookies.jar}
        SESSION_FILE.write_text(json.dumps({"api_url": self.api_url, "cookies": cookies}))
        os.chmod(SESSION_FILE, 0o600)

    async def _init_data(self) -> str:
        client = await connected_client()
        try:
            bf = await client.get_input_entity("BotFather")
            res = await client(functions.messages.RequestMainWebViewRequest(
                peer=bf, bot=bf, platform="macos",
                theme_params=types.DataJSON(data=json.dumps({"bg_color": "#ffffff"})),
            ))
        finally:
            await client.disconnect()
        return up.parse_qs(up.urlsplit(res.url).fragment)["tgWebAppData"][0]

    async def auth(self) -> None:
        self.http.cookies.clear()
        page = await self.http.get(BASE + ROOT)  # 400 + login page when logged out; that's normal
        m = re.search(r"ajInit\((\{.*?\})\);", page.text)
        if not m:
            raise WebAppError("webapp_changed", "Could not find ajInit on the BotFather Mini App page.")
        hash_ = json.loads(m.group(1))["apiUrl"].split("hash=")[-1]
        api = f"{BASE}{ROOT}/api?hash={hash_}"
        r = await self.http.post(api, data={"_auth": await self._init_data(), "method": "auth"}, headers=XHR)
        data = r.json() if r.headers.get("content-type", "").startswith("application/json") else {}
        if r.status_code != 200 or not data.get("ok"):
            raise WebAppError("webapp_auth_failed", f"Mini App auth failed (HTTP {r.status_code}).", data)
        self.api_url = BASE + data["api_url"] if data.get("api_url") else api
        self._save_session()

    # --- requests ----------------------------------------------------------

    async def call(self, method: str, params: dict | None = None, _retry: bool = True) -> dict:
        """POST an API method. Returns the server's JSON as-is (redacted)."""
        if not self.api_url:
            await self.auth()
        r = await self.http.post(self.api_url, data=_form_dict(form_params({**(params or {}), "method": method})), headers=XHR)
        if r.status_code == 401 or (r.status_code != 200 and _retry):
            if _retry:
                await self.auth()
                return await self.call(method, params, _retry=False)
        if r.status_code != 200:
            raise WebAppError("webapp_http_error", f"{method}: HTTP {r.status_code}")
        return redact_deep(r.json())

    async def upload(self, method: str, file: Path, params: dict | None = None, _retry: bool = True) -> dict:
        if not self.api_url:
            await self.auth()
        with open(file, "rb") as f:
            r = await self.http.post(
                self.api_url,
                data=_form_dict(form_params({**(params or {}), "method": method})),
                files={"file": (file.name, f)},
                headers=XHR,
            )
        if r.status_code == 401 and _retry:
            await self.auth()
            return await self.upload(method, file, params, _retry=False)
        if r.status_code != 200:
            raise WebAppError("webapp_http_error", f"{method}: HTTP {r.status_code}")
        return redact_deep(r.json())

    async def page(self, path: str, _retry: bool = True) -> dict:
        """GET a Mini App page. Returns {path, state, text, links, fields, toggles}."""
        if not path.startswith(ROOT):
            path = ROOT + ("" if path.startswith("/") else "/") + path
        if not self.api_url:
            await self.auth()
        r = await self.http.get(BASE + path, headers={**XHR, "X-Aj-Referer": BASE + ROOT})
        try:
            data = r.json()
        except ValueError:
            raise WebAppError("webapp_http_error", f"{path}: HTTP {r.status_code}, not JSON")
        state = data.get("s") or {}
        if state.get("authPage") or "tm-auth-expired" in data.get("h", ""):
            if not _retry:
                raise WebAppError("webapp_auth_failed", "Mini App session is not accepted.")
            await self.auth()
            return await self.page(path, _retry=False)
        if r.status_code == 404:
            raise WebAppError("not_found", f"No such page: {path}")
        parsed = parse_page(data.get("h", ""))
        return redact_deep({"path": path, "state": state, **parsed})

    async def methods(self) -> dict[str, list[str]]:
        """API methods and the parameter names the Mini App sends with each (read from its JS).

        Nested parameters are shown the way they're sent: settings[menu_button][url].
        """
        js = (await self.http.get(JS_URL)).text
        out: dict[str, set[str]] = {}
        for m in re.finditer(r"(apiRequest|uploadRequest)\('(\w+)',\s*(?:(\w+),\s*)?", js):
            kind, name, upload_file = m.groups()
            entry = out.setdefault(name, set())
            obj = _object_literal(js, m.end())
            if obj:
                entry.update(_param_paths(obj))
            if kind == "uploadRequest":
                entry.add("file")
        return {k: sorted(v) for k, v in sorted(out.items())}

    async def watched(self, screen: str, action) -> dict:
        """Run action() and report how a screen's fields, toggles and state changed."""
        before = await self.page(screen)
        result = await action()
        after = await self.page(screen)
        changes = {}
        for part in ("fields", "toggles", "state"):
            b, a = before.get(part) or {}, after.get(part) or {}
            for k in sorted(set(b) | set(a)):
                if b.get(k) != a.get(k):
                    changes[f"{part}.{k}"] = {"before": b.get(k), "after": a.get(k)}
        return {"result": result, "screen": after["path"], "changed": changes}


# --- HTML → structured data --------------------------------------------------

class _PageParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.text: list[str] = []
        self.links: list[dict] = []
        self.fields: dict[str, str] = {}
        self.toggles: dict[str, bool] = {}
        self._skip = 0
        self._link: dict | None = None
        self._textarea: str | None = None

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        cls = a.get("class") or ""
        if tag in ("script", "style"):
            self._skip += 1
        elif tag == "a" and (a.get("href") or "").startswith(ROOT):
            self._link = {"href": a["href"], "text": ""}
        elif tag == "input" and a.get("name") and a.get("type") not in ("file", "hidden-x"):
            if a.get("type") in ("checkbox", "radio"):
                if a.get("type") == "checkbox" or "checked" in a:
                    self.fields[a["name"]] = a.get("value", "on") if "checked" in a else self.fields.get(a["name"], "")
            else:
                self.fields[a["name"]] = a.get("value", "")
        elif tag == "textarea" and a.get("name"):
            self._textarea = a["name"]
            self.fields[a["name"]] = ""
        if a.get("data-field") and "tm-row-toggle" in cls:
            self._pending_toggle = a["data-field"]
        if "tm-toggle" in cls.split() and getattr(self, "_pending_toggle", None):
            self.toggles[self._pending_toggle] = "tm-toggle-on" in cls.split()
            self._pending_toggle = None

    def handle_endtag(self, tag):
        if tag in ("script", "style"):
            self._skip = max(0, self._skip - 1)
        elif tag == "a" and self._link is not None:
            self._link["text"] = " ".join(self._link["text"].split())
            self.links.append(self._link)
            self._link = None
        elif tag == "textarea":
            self._textarea = None

    def handle_data(self, data):
        if self._skip:
            return
        if self._textarea:
            self.fields[self._textarea] += data
            return
        if self._link is not None:
            self._link["text"] += " " + data
        if data.strip():
            self.text.append(data.strip())


def parse_page(html: str) -> dict:
    p = _PageParser()
    p.feed(html)
    out: dict = {"text": " ".join(" ".join(p.text).split()), "links": p.links}
    if p.fields:
        out["fields"] = p.fields
    if p.toggles:
        out["toggles"] = p.toggles
    return out
