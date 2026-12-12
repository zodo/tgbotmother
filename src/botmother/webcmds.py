"""CLI commands on top of BotFather's Mini App API: a raw layer (web ...) and helpers (bots, app ...)."""

import re
import tempfile
from pathlib import Path
from typing import Annotated, Optional

import typer

from .webapp import ROOT, BotFatherWeb, WebAppError

web_app = typer.Typer(
    help=(
        "Raw access to BotFather's Mini App internal API (undocumented; may change). "
        "web methods lists API methods with their parameters; web page reads any screen as JSON "
        "(text, links, form fields, toggles, state); web call runs a method."
    ),
    no_args_is_help=True,
)
app_app = typer.Typer(
    help="Named Mini Apps (direct links like t.me/<bot>/<short_name>): list, get, create, edit, delete.",
    no_args_is_help=True,
)

# Same sizes the Mini App crops to before uploading (processImage in botfather.js).
UPLOAD_SIZES = {"game_pic": (640, 360), "welcome_msg_pic": (640, 360)}
DEFAULT_UPLOAD_SIZE = (800, 800)


def fail(code: str, message: str):
    import json
    print(json.dumps({"error": code, "message": message}, ensure_ascii=False), flush=True)
    raise typer.Exit(1)


def _parse_kv(pairs: list[str]) -> dict:
    out = {}
    for pair in pairs:
        if "=" not in pair:
            fail("bad_arguments", f"Expected key=value, got: {pair}")
        k, _, v = pair.partition("=")
        out[k] = v
    return out


def prepare_image(path: Path, target: str) -> Path:
    """Center-crop and resize like the Mini App does; returns a temporary JPEG."""
    from PIL import Image

    w, h = UPLOAD_SIZES.get(target, DEFAULT_UPLOAD_SIZE)
    img = Image.open(path).convert("RGB")
    src, dst = img.width / img.height, w / h
    if src > dst:
        nw = int(img.height * dst)
        box = ((img.width - nw) // 2, 0, (img.width - nw) // 2 + nw, img.height)
    else:
        nh = int(img.width / dst)
        box = (0, (img.height - nh) // 2, img.width, (img.height - nh) // 2 + nh)
    out = Path(tempfile.mkstemp(prefix="botmother-", suffix=".jpg")[1])
    img.crop(box).resize((w, h), Image.LANCZOS).save(out, "JPEG", quality=92)
    return out


async def upload_media(web: BotFatherWeb, file: Path, target: str) -> dict:
    """uploadMedia → the server's media object ({photo_id, src, ...})."""
    if not file.exists():
        raise WebAppError("file_not_found", f"No such file: {file}")
    if file.suffix.lower() in (".gif", ".mp4"):
        prepared, cleanup = file, False
    else:
        prepared, cleanup = prepare_image(file, target), True
    try:
        res = await web.upload("uploadMedia", prepared, {"target": target})
    finally:
        if cleanup:
            prepared.unlink(missing_ok=True)
    if not res.get("ok") or not res.get("media"):
        raise WebAppError("upload_failed", res.get("error") or "Upload failed.", res)
    return res["media"]


def _check(res: dict, what: str) -> dict:
    if res.get("error") or not res.get("ok"):
        raise WebAppError("botfather_error", res.get("error") or f"{what} failed.", res)
    return res


# --- bots ------------------------------------------------------------------------

async def list_bots(web: BotFatherWeb) -> list[dict]:
    page = await web.page(ROOT)
    bots = []
    for link in page["links"]:
        m = re.fullmatch(ROOT + r"/bot/(\d+)", link["href"])
        if m:
            text = link["text"]
            um = re.search(r"@(\w+)\s*$", text)
            bots.append({
                "id": m.group(1),
                "username": um.group(1) if um else None,
                "name": text[: um.start()].strip() if um else text,
            })
    return bots


async def resolve_bot(web: BotFatherWeb, bot: str) -> str:
    """@username, username or numeric id → bot id."""
    if bot.isdigit():
        return bot
    wanted = bot.lstrip("@").casefold()
    for b in await list_bots(web):
        if (b["username"] or "").casefold() == wanted:
            return b["id"]
    raise WebAppError("bot_not_found", f"No bot @{wanted} among your bots.")


# --- named apps ------------------------------------------------------------------

async def list_apps(web: BotFatherWeb, bid: str) -> list[dict]:
    page = await web.page(f"{ROOT}/bot/{bid}/apps")
    ids = [m.group(1) for link in page["links"] if (m := re.fullmatch(rf"{ROOT}/bot/{bid}/editapp/(\d+)", link["href"]))]
    names = re.findall(r"t\.me/\w+/(\w+)", page["text"])
    apps = []
    for i, app_id in enumerate(ids):
        app = await get_app(web, bid, app_id)
        app["short_name"] = names[i] if i < len(names) else None
        apps.append(app)
    return apps


async def get_app(web: BotFatherWeb, bid: str, app_id: str) -> dict:
    page = await web.page(f"{ROOT}/bot/{bid}/editapp/{app_id}")
    fields = page.get("fields", {})
    pic = (page["state"].get("files") or {}).get("game_pic") or {}
    return {
        "id": app_id,
        "title": fields.get("title"),
        "description": fields.get("description"),
        "url": fields.get("url"),
        "photo_id": pic.get("photo_id"),
    }


async def find_app(web: BotFatherWeb, bid: str, app: str) -> dict:
    """App by short_name or numeric id."""
    apps = await list_apps(web, bid)
    for a in apps:
        if a["id"] == app or (a["short_name"] or "").casefold() == app.lstrip("/").casefold():
            return a
    raise WebAppError("app_not_found", f"No app '{app}'. Apps: {[a['short_name'] for a in apps]}")


async def save_app(web: BotFatherWeb, bid: str, *, app_id: str = "", short_name: str | None = None,
                   title: str, description: str, url: str, photo_id: str) -> dict:
    params = {
        "bid": bid, "type": "app", "game_id": app_id,
        "title": title, "desc": description, "webview_url": url, "app_pic": photo_id,
    }
    if short_name is not None:
        params["short_name"] = short_name
    return _check(await web.call("setApp", params), "setApp")


# --- main app & menu button ------------------------------------------------------

mainapp_app = typer.Typer(help="The Main Mini App ('Open App' on the bot's profile): get, set, disable.", no_args_is_help=True)
menu_app = typer.Typer(help="The chat menu button that opens a Mini App: get, set, disable.", no_args_is_help=True)
urls_app = typer.Typer(
    help="Every Mini App URL of a bot in one place (main app, menu button, named apps), and moving them to a new domain.",
    no_args_is_help=True,
)


async def get_mainapp(web: BotFatherWeb, bid: str) -> dict:
    page = await web.page(f"{ROOT}/bot/{bid}/mainapp")
    url = (page.get("fields") or {}).get("url") or ""
    return {"enabled": bool(url), "url": url or None, "mode": page["state"].get("mode")}


async def set_mainapp(web: BotFatherWeb, bid: str, url: str, mode: str | None = None) -> dict:
    before = await get_mainapp(web, bid)
    mode = mode or before["mode"] or "fullsize"
    res = _check(await web.call("updateMainApp", {"bid": bid, "mode": mode, "webview_url": url}), "updateMainApp")
    return {"result": res, "before": before, "after": await get_mainapp(web, bid)}


async def disable_mainapp(web: BotFatherWeb, bid: str) -> dict:
    before = await get_mainapp(web, bid)
    res = _check(await web.call("updateMainApp", {"bid": bid, "webview_url": ""}), "updateMainApp")
    return {"result": res, "before": before, "after": await get_mainapp(web, bid)}


async def get_menu(web: BotFatherWeb, bid: str) -> dict:
    fields = (await web.page(f"{ROOT}/bot/{bid}/menuapp")).get("fields") or {}
    url = fields.get("url") or ""
    return {"enabled": bool(url), "title": fields.get("title") or None, "url": url or None}


async def set_menu(web: BotFatherWeb, bid: str, url: str | None = None, title: str | None = None) -> dict:
    before = await get_menu(web, bid)
    url = url or before["url"]
    title = title or before["title"]
    if not url or not title:
        raise WebAppError("missing_value", "The menu button is off: give both --url and --title to turn it on.")
    res = _check(await web.call("changeSettings", {"bid": bid, "settings": {"menu_button": {"title": title, "url": url}}}), "changeSettings")
    return {"result": res, "before": before, "after": await get_menu(web, bid)}


async def disable_menu(web: BotFatherWeb, bid: str) -> dict:
    before = await get_menu(web, bid)
    res = _check(await web.call("changeSettings", {"bid": bid, "settings": {"menu_button": None}}), "changeSettings")
    return {"result": res, "before": before, "after": await get_menu(web, bid)}


# --- all urls --------------------------------------------------------------------

async def all_urls(web: BotFatherWeb, bid: str) -> dict:
    return {
        "main_app": await get_mainapp(web, bid),
        "menu_button": await get_menu(web, bid),
        "apps": await list_apps(web, bid),
    }


def _swap(url: str | None, old: str, new: str) -> str | None:
    """Replace the old prefix (e.g. https://old.example.com) with the new one.

    The prefix must end at a boundary: https://a.com matches https://a.com/x and
    https://a.com?q, but not https://a.com.evil.net or https://a.company.
    """
    if not url or not url.startswith(old):
        return None
    rest = url[len(old):]
    if rest and not old.endswith("/") and rest[0] not in "/?#:":
        return None
    return new + rest


async def replace_urls(web: BotFatherWeb, bid: str, old: str, new: str, dry_run: bool) -> dict:
    cur = await all_urls(web, bid)
    plan = []
    if (u := _swap(cur["main_app"]["url"], old, new)):
        plan.append({"where": "main_app", "before": cur["main_app"]["url"], "after": u})
    if (u := _swap(cur["menu_button"]["url"], old, new)):
        plan.append({"where": "menu_button", "before": cur["menu_button"]["url"], "after": u})
    for a in cur["apps"]:
        if (u := _swap(a["url"], old, new)):
            plan.append({"where": f"app:{a['short_name']}", "before": a["url"], "after": u, "_app": a})

    if dry_run:
        return {"dry_run": True, "changes": [{k: v for k, v in p.items() if k != "_app"} for p in plan]}

    for p in plan:
        try:
            if p["where"] == "main_app":
                await set_mainapp(web, bid, p["after"])
            elif p["where"] == "menu_button":
                await set_menu(web, bid, url=p["after"])
            else:
                a = p["_app"]
                await save_app(web, bid, app_id=a["id"], title=a["title"], description=a["description"],
                               url=p["after"], photo_id=a["photo_id"])
            p["ok"] = True
        except WebAppError as e:
            p["ok"] = False
            p["error"] = str(e)

    # Check the result by reading every screen again.
    now = await all_urls(web, bid)
    actual = {"main_app": now["main_app"]["url"], "menu_button": now["menu_button"]["url"]}
    actual |= {f"app:{a['short_name']}": a["url"] for a in now["apps"]}
    for p in plan:
        p.pop("_app", None)
        p["verified"] = actual.get(p["where"]) == p["after"]
    leftover = [w for w, u in actual.items() if _swap(u, old, new)]
    return {"changes": plan, "still_on_old": leftover, "ok": all(p.get("ok") and p["verified"] for p in plan) and not leftover}
