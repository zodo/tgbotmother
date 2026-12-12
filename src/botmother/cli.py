"""botmother: manage Telegram bots through BotFather, from the command line."""

import asyncio
import json
import os
import sys
from pathlib import Path
from typing import Annotated, Optional

import typer

from .botfather import BotFather, BotFatherTimeout, ButtonNotFound
from .config import ConfigError
from .webapp import BotFatherWeb, WebAppError
from . import webcmds as wc
from .session import (
    LoginError,
    NotLoggedIn,
    connected_client,
    login_code,
    login_password,
    login_phone,
    login_qr,
    login_status,
    logout,
)

app = typer.Typer(
    help=(
        "Manage Telegram bots through BotFather. Built for AI agents: every command prints JSON on stdout, "
        'errors are {"error": <code>, "message": ...} with exit code 1, and nothing ever prompts. '
        "Agents: run `botmother guide` first."
    ),
    no_args_is_help=True,
)
login_app = typer.Typer(
    help=(
        "Log botmother in as its own Telegram device (needs the user once). "
        "Either: login qr (user scans the PNG), or: login phone <number> -> login code <code>. "
        "If the result says password_needed: login password."
    ),
    no_args_is_help=True,
)
app.add_typer(login_app, name="login")
app.add_typer(wc.web_app, name="web")
app.add_typer(wc.app_app, name="app")
app.add_typer(wc.mainapp_app, name="mainapp")
app.add_typer(wc.menu_app, name="menu")
app.add_typer(wc.urls_app, name="urls")
bf_app = typer.Typer(
    help="Talk to BotFather directly: send a message, press a button, read the last reply.",
    no_args_is_help=True,
)
app.add_typer(bf_app, name="bf")

state = {"pretty": False}


@app.callback()
def main(pretty: Annotated[bool, typer.Option("--pretty", help="Human-readable output instead of JSON.")] = False):
    state["pretty"] = pretty


def fail(code: str, message: str):
    print(json.dumps({"error": code, "message": message}, ensure_ascii=False), flush=True)
    raise typer.Exit(1)


def emit(data) -> None:
    if not state["pretty"]:
        print(json.dumps(data, ensure_ascii=False), flush=True)
        return
    if isinstance(data, dict) and "messages" in data:
        for m in data["messages"]:
            label = f"#{m['id']}" + (" (edited)" if m.get("edited") else "")
            typer.secho(label, fg="cyan", err=False)
            if m.get("text"):
                print(m["text"])
            if m.get("media"):
                print(f"[{m['media']}]")
            for row in m.get("buttons", []):
                print("  " + "  ".join(f"[ {b['text']} ]" for b in row))
            print()
        if data.get("alert"):
            typer.secho(f"alert: {data['alert']}", fg="yellow")
        return
    print(json.dumps(data, ensure_ascii=False, indent=2))


def run(coro):
    try:
        return asyncio.run(coro)
    except (ConfigError, NotLoggedIn, LoginError, ButtonNotFound, BotFatherTimeout, WebAppError) as e:
        code = getattr(e, "code", None) or ERROR_CODES.get(type(e), "error")
        print(json.dumps({"error": code, "message": str(e)}, ensure_ascii=False), flush=True)
        raise typer.Exit(1)
    except (typer.Exit, KeyboardInterrupt):
        raise
    except Exception as e:  # never hand an agent a traceback
        print(json.dumps({"error": "internal_error", "message": f"{type(e).__name__}: {e}"}, ensure_ascii=False), flush=True)
        raise typer.Exit(2)


ERROR_CODES = {
    ConfigError: "missing_api_credentials",
    NotLoggedIn: "not_logged_in",
    ButtonNotFound: "button_not_found",
    BotFatherTimeout: "botfather_timeout",
}


async def _with_botfather(fn):
    client = await connected_client()
    try:
        return await fn(BotFather(client))
    finally:
        await client.disconnect()


@login_app.command("status")
def login_status_cmd():
    """Whether botmother is logged in, and which login step is pending."""
    emit(run(login_status()))


@login_app.command("qr")
def login_qr_cmd(
    timeout: Annotated[float, typer.Option(help="Seconds to keep waiting for the scan.")] = 300,
):
    """Wait for the user to scan a QR code. Prints one JSON line per QR code
    ({"status": "scan_qr", "qr_png": <path>, "url": ...}); show qr_png to the user.
    Codes refresh about every 30s, so run this in the background and re-show the PNG.
    Ends with a logged_in or password_needed line."""
    def show(event: dict) -> None:
        emit(event)
        if sys.stderr.isatty() and event.get("qr_text"):  # a person at a terminal: draw it
            # White on black regardless of the terminal theme, so the code scans either way.
            art = "\n".join(f"\x1b[97;40m{line}\x1b[0m" for line in event["qr_text"].split("\n"))
            print(f"\n{art}\n\nScan with Telegram on your phone: Settings > Devices > Link Desktop Device.\n"
                  "Waiting... (a new code appears every ~30s)\n", file=sys.stderr, flush=True)

    emit(run(login_qr(timeout, show)))


@login_app.command("phone")
def login_phone_cmd(phone: Annotated[str, typer.Argument(help="International format, e.g. +34600000000")]):
    """Start phone login: Telegram sends a code to the user's Telegram app."""
    emit(run(login_phone(phone)))


@login_app.command("code")
def login_code_cmd(code: Annotated[str, typer.Argument(help="The code the user received.")]):
    """Finish phone login with the code the user received."""
    emit(run(login_code(code)))


@login_app.command("password")
def login_password_cmd():
    """Two-step verification password: BOTMOTHER_2FA_PASSWORD, else stdin. When a person runs it
    in a terminal, it asks with hidden input. Never an argument, so it stays out of shell history."""
    password = os.environ.get("BOTMOTHER_2FA_PASSWORD")
    if not password:
        if sys.stdin.isatty():
            import getpass
            password = getpass.getpass("Telegram 2FA password: ")
        else:
            password = sys.stdin.readline().rstrip("\n")
    if not password:
        emit({"error": "missing_password", "message": "Set BOTMOTHER_2FA_PASSWORD or pipe the password on stdin."})
        raise typer.Exit(1)
    emit(run(login_password(password)))


@app.command("guide")
def guide_cmd():
    """Print the agent guide (Markdown, not JSON): login, recipes, rules, error codes."""
    from importlib.resources import files

    typer.echo(files("botmother").joinpath("AGENTS.md").read_text(encoding="utf-8"))


@app.command("logout")
def logout_cmd():
    """End botmother's session on Telegram and delete it locally."""
    emit(run(logout()))


@app.command()
def whoami():
    """Show the account botmother is logged in as."""

    async def go():
        client = await connected_client()
        try:
            me = await client.get_me()
            return {"id": me.id, "username": me.username, "name": " ".join(filter(None, (me.first_name, me.last_name)))}
        finally:
            await client.disconnect()

    emit(run(go()))


@bf_app.command("send")
def bf_send(
    text: Annotated[Optional[str], typer.Argument(help="Message text, e.g. /mybots")] = None,
    file: Annotated[Optional[str], typer.Option("--file", "-f", help="Photo/GIF/file to send.")] = None,
    timeout: Annotated[float, typer.Option(help="Seconds to wait for BotFather.")] = 20,
):
    """Send a message (and optionally a file) to BotFather and print its reply."""
    if not text and not file:
        fail("bad_arguments", "Give text, --file, or both.")

    async def go(bf: BotFather):
        bf.timeout = timeout
        return (await bf.send(text, file=file)).to_dict()

    emit(run(_with_botfather(go)))


@bf_app.command("click")
def bf_click(
    button: Annotated[str, typer.Argument(help="Button text. Matched in order: exact, then case-insensitive, then a part that only one button contains. So '@podelim_bot' picks @podelim_bot even though @test_podelim_bot contains it too.")],
    message_id: Annotated[Optional[int], typer.Option("--message", "-m", help="Message id holding the button.")] = None,
    timeout: Annotated[float, typer.Option(help="Seconds to wait for BotFather.")] = 20,
):
    """Press a button on BotFather's newest message (or on --message)."""

    async def go(bf: BotFather):
        bf.timeout = timeout
        return (await bf.click(button, message_id=message_id)).to_dict()

    emit(run(_with_botfather(go)))


@bf_app.command("last")
def bf_last(limit: Annotated[int, typer.Option("--limit", "-n")] = 1):
    """Show BotFather's newest message(s) with their buttons."""

    async def go(bf: BotFather):
        return {"messages": await bf.last(limit)}

    emit(run(_with_botfather(go)))


async def _with_web(fn):
    async with BotFatherWeb() as web:
        return await fn(web)


BotArg = Annotated[str, typer.Argument(help="Bot: @username, username or numeric id.")]
AppArg = Annotated[str, typer.Argument(help="App short name (t.me/<bot>/<short_name>) or numeric id.")]


@app.command("bots")
def bots_cmd():
    """List your bots: [{id, username, name}]."""
    emit(run(_with_web(lambda web: wc.list_bots(web))))


# --- web: raw Mini App API ------------------------------------------------------

@wc.web_app.command("methods")
def web_methods():
    """API methods and the parameter names the Mini App sends with each (read from its JS)."""
    emit(run(_with_web(lambda web: web.methods())))


@wc.web_app.command("page")
def web_page(path: Annotated[str, typer.Argument(help="e.g. /bot/<id>/apps, /bot/<id>/settings, or / for the bot list.")]):
    """Read a Mini App screen as JSON: text, links, form fields, toggles, state."""
    emit(run(_with_web(lambda web: web.page(path))))


@wc.web_app.command("call")
def web_call(
    method: Annotated[str, typer.Argument(help="API method, see: web methods")],
    params: Annotated[Optional[list[str]], typer.Argument(help="key=value pairs; nested keys as shown by web methods, e.g. settings[menu_button][url]=https://...")] = None,
    data: Annotated[Optional[str], typer.Option("--data", help='Params as JSON, nesting allowed: {"bid": 1, "settings": {"menu_button": null}}. Merged with key=value pairs.')] = None,
    verify: Annotated[Optional[str], typer.Option("--verify", help="Screen to read before and after, e.g. /bot/<id>/menuapp. Output adds what changed there.")] = None,
):
    """Call an API method and print the server's JSON as is (tokens hidden).
    With --verify, prints {result, screen, changed: {"fields.url": {before, after}, ...}}."""
    try:
        merged = {**(json.loads(data) if data else {}), **wc._parse_kv(params or [])}
    except json.JSONDecodeError as e:
        emit({"error": "bad_json", "message": f"--data is not valid JSON: {e}"})
        raise typer.Exit(1)

    async def go(web):
        if verify:
            return await web.watched(verify, lambda: web.call(method, merged))
        return await web.call(method, merged)
    emit(run(_with_web(go)))


@wc.web_app.command("upload")
def web_upload(
    file: Annotated[Path, typer.Argument(help="Image (cropped and resized like the Mini App does) or GIF/MP4 (sent as is).")],
    target: Annotated[str, typer.Option(help="Upload target the screen uses, e.g. game_pic (app cover 640x360).")] = "game_pic",
):
    """Upload media; prints {photo_id, ...} to pass to a method (e.g. setApp app_pic=<photo_id>)."""
    emit(run(_with_web(lambda web: wc.upload_media(web, file, target))))


# --- app: named Mini Apps --------------------------------------------------------

@wc.app_app.command("list")
def app_list(bot: BotArg):
    """A bot's named Mini Apps with id, short_name, title, description, url, photo_id."""
    async def go(web):
        return await wc.list_apps(web, await wc.resolve_bot(web, bot))
    emit(run(_with_web(go)))


@wc.app_app.command("get")
def app_get(bot: BotArg, app_ref: AppArg):
    """One named Mini App."""
    async def go(web):
        return await wc.find_app(web, await wc.resolve_bot(web, bot), app_ref)
    emit(run(_with_web(go)))


@wc.app_app.command("create")
def app_create(
    bot: BotArg,
    short_name: Annotated[str, typer.Option(help="Link name: t.me/<bot>/<short_name>. 3+ chars, can't be changed later.")],
    title: Annotated[str, typer.Option()],
    description: Annotated[str, typer.Option()],
    url: Annotated[str, typer.Option(help="Web app URL (https).")],
    photo: Annotated[Path, typer.Option(help="Cover image; cropped to 640x360. GIF/MP4 sent as is.")],
):
    """Create a named Mini App. Prints the server's response and the new app."""
    async def go(web):
        bid = await wc.resolve_bot(web, bot)
        media = await wc.upload_media(web, photo, "game_pic")
        res = await wc.save_app(web, bid, short_name=short_name, title=title, description=description,
                                url=url, photo_id=media["photo_id"])
        return {"result": res, "app": await wc.find_app(web, bid, short_name)}
    emit(run(_with_web(go)))


@wc.app_app.command("edit")
def app_edit(
    bot: BotArg,
    app_ref: AppArg,
    title: Annotated[Optional[str], typer.Option()] = None,
    description: Annotated[Optional[str], typer.Option()] = None,
    url: Annotated[Optional[str], typer.Option(help="New web app URL.")] = None,
    photo: Annotated[Optional[Path], typer.Option(help="New cover image.")] = None,
):
    """Change some fields of a named Mini App; the others keep their current values."""
    if not any((title, description, url, photo)):
        fail("bad_arguments", "Give at least one of --title, --description, --url, --photo.")

    async def go(web):
        bid = await wc.resolve_bot(web, bot)
        cur = await wc.find_app(web, bid, app_ref)
        photo_id = (await wc.upload_media(web, photo, "game_pic"))["photo_id"] if photo else cur["photo_id"]
        res = await wc.save_app(
            web, bid, app_id=cur["id"],
            title=title or cur["title"], description=description or cur["description"],
            url=url or cur["url"], photo_id=photo_id,
        )
        return {"result": res, "before": cur, "after": await wc.get_app(web, bid, cur["id"]) | {"short_name": cur["short_name"]}}
    emit(run(_with_web(go)))


@wc.app_app.command("delete")
def app_delete(
    bot: BotArg,
    app_ref: AppArg,
    yes: Annotated[bool, typer.Option("--yes", help="Required: confirms the deletion.")] = False,
):
    """Delete a named Mini App (its t.me link stops working). Needs --yes."""
    if not yes:
        emit({"error": "confirmation_required", "message": "Deleting an app can't be undone. Add --yes."})
        raise typer.Exit(1)

    async def go(web):
        bid = await wc.resolve_bot(web, bot)
        cur = await wc.find_app(web, bid, app_ref)
        res = wc._check(await web.call("setApp", {"bid": bid, "type": "app", "game_id": cur["id"], "delete": "true"}), "delete")
        return {"result": res, "deleted": cur}
    emit(run(_with_web(go)))


# --- main app -------------------------------------------------------------------

def _bot_cmd(fn):
    async def go(web, bot, *a, **kw):
        return await fn(web, await wc.resolve_bot(web, bot), *a, **kw)
    return go


@wc.mainapp_app.command("get")
def mainapp_get(bot: BotArg):
    """{enabled, url, mode}."""
    emit(run(_with_web(lambda web: _bot_cmd(wc.get_mainapp)(web, bot))))


@wc.mainapp_app.command("set")
def mainapp_set(
    bot: BotArg,
    url: Annotated[str, typer.Option(help="Main Mini App URL.")],
    mode: Annotated[Optional[str], typer.Option(help="compact | fullsize | fullscreen. Default: keep the current one.")] = None,
):
    """Set (or enable) the Main Mini App URL; the launch mode stays unless --mode. Prints before/after."""
    emit(run(_with_web(lambda web: _bot_cmd(wc.set_mainapp)(web, bot, url, mode))))


@wc.mainapp_app.command("disable")
def mainapp_disable(bot: BotArg, yes: Annotated[bool, typer.Option("--yes", help="Required.")] = False):
    """Turn the Main Mini App off. Needs --yes."""
    if not yes:
        emit({"error": "confirmation_required", "message": "This removes the bot's 'Open App' button. Add --yes."})
        raise typer.Exit(1)
    emit(run(_with_web(lambda web: _bot_cmd(wc.disable_mainapp)(web, bot))))


# --- menu button -----------------------------------------------------------------

@wc.menu_app.command("get")
def menu_get(bot: BotArg):
    """{enabled, title, url}."""
    emit(run(_with_web(lambda web: _bot_cmd(wc.get_menu)(web, bot))))


@wc.menu_app.command("set")
def menu_set(
    bot: BotArg,
    url: Annotated[Optional[str], typer.Option(help="Web app URL. Default: keep the current one.")] = None,
    title: Annotated[Optional[str], typer.Option(help="Button text. Default: keep the current one.")] = None,
):
    """Set the menu button's URL and/or title; what you don't pass is kept. Prints before/after."""
    if not url and not title:
        fail("bad_arguments", "Give --url, --title, or both.")
    emit(run(_with_web(lambda web: _bot_cmd(wc.set_menu)(web, bot, url, title))))


@wc.menu_app.command("disable")
def menu_disable(bot: BotArg, yes: Annotated[bool, typer.Option("--yes", help="Required.")] = False):
    """Turn the menu button's web app off. Needs --yes."""
    if not yes:
        emit({"error": "confirmation_required", "message": "This removes the menu button's web app. Add --yes."})
        raise typer.Exit(1)
    emit(run(_with_web(lambda web: _bot_cmd(wc.disable_menu)(web, bot))))


# --- urls ------------------------------------------------------------------------

@wc.urls_app.command("list")
def urls_list(bot: BotArg):
    """All of a bot's Mini App URLs: {main_app, menu_button, apps: [...]}."""
    emit(run(_with_web(lambda web: _bot_cmd(wc.all_urls)(web, bot))))


@wc.urls_app.command("replace")
def urls_replace(
    bot: BotArg,
    old: Annotated[str, typer.Argument(help="Old URL prefix, e.g. https://old.example.com")],
    new: Annotated[str, typer.Argument(help="New URL prefix, e.g. https://new.example.com")],
    dry_run: Annotated[bool, typer.Option("--dry-run", help="Only show what would change.")] = False,
):
    """Move every URL that starts with OLD to NEW (main app, menu button, named apps), keeping the rest of
    each URL. Then reads everything again: each change gets verified, and still_on_old lists any leftovers."""
    emit(run(_with_web(lambda web: _bot_cmd(wc.replace_urls)(web, bot, old, new, dry_run))))


if __name__ == "__main__":
    app()
