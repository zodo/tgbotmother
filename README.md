# botmother

CLI for AI agents to manage Telegram bots the way a person does in @BotFather: names, avatars, commands, settings, Mini Apps. Every command prints JSON on stdout. Errors are `{"error": "<code>", "message": "..."}` with exit code 1. Nothing ever prompts.

Run it with `uv run botmother ...` from this folder.

## How it works

botmother logs in as its own Telegram device on the user's account. It then opens BotFather's Mini App over plain HTTP, the same way the Telegram app does when you tap "Open App", and calls its internal JSON API. That API is undocumented and can change. Chat mode (`bf ...`) still works as a fallback.

botmother ships its own app ID ("tgbotmother"), stored in the code with light obfuscation so scrapers don't pick it up. To use your own app, set `TELEGRAM_API_ID` / `TELEGRAM_API_HASH` in the environment or in `~/.config/botmother/.env` (get them at my.telegram.org). Session files live in `~/.config/botmother/` (mode 600).

## Login (needs the user once)

```
botmother login status
botmother login qr              # JSON lines: {"status":"scan_qr","qr_png":...}; open qr_png for the user
                                # user: Telegram > Settings > Devices > Link Desktop Device
botmother login phone +34...    # or: code goes to the user's Telegram app
botmother login code 12345
botmother login password        # only if a step returned password_needed; reads stdin or BOTMOTHER_2FA_PASSWORD
```

To get the password without it appearing in a transcript, show a hidden macOS dialog:
`osascript -e 'text returned of (display dialog "2FA password" default answer "" with hidden answer)' | botmother login password`

## Commands

```
botmother bots                                   # [{id, username, name}]

botmother app list   @bot                        # named Mini Apps (t.me/<bot>/<short_name>)
botmother app get    @bot <short_name|id>
botmother app create @bot --short-name x --title T --description D --url https://... --photo cover.png
botmother app edit   @bot <short_name|id> [--title] [--description] [--url] [--photo]
botmother app delete @bot <short_name|id> --yes
```

Images are center-cropped to the sizes the Mini App uses (app covers 640x360). GIF and MP4 files are sent unchanged.

```
botmother mainapp get     @bot                   # {enabled, url, mode}
botmother mainapp set     @bot --url https://... [--mode compact|fullsize|fullscreen]   # mode kept unless given
botmother mainapp disable @bot --yes

botmother menu get     @bot                      # chat menu button: {enabled, title, url}
botmother menu set     @bot [--url] [--title]    # what you don't pass is kept; both needed if it's off
botmother menu disable @bot --yes

botmother urls list    @bot                      # every Mini App URL: main app, menu button, named apps
botmother urls replace @bot https://old.host https://new.host [--dry-run]
```

`urls replace` is for moving domains. It rewrites every URL that starts with the old prefix and keeps the rest of the path. The prefix must end at a host or path boundary, so `https://a.com` won't match `https://a.com.evil.net`. Afterwards it reads every screen again: each change gets `verified: true/false`, `still_on_old` lists anything left over, and `ok` is true only if everything moved.

All `set`/`edit` commands print `before` and `after`, read back from BotFather.

### Raw Mini App API (anything without a helper yet)

```
botmother web methods                            # API methods and the parameters the Mini App sends
botmother web page /bot/<id>/settings            # any screen as JSON: text, links, fields, toggles, state
botmother web call <method> key=value ...        # e.g. setApp bid=<id> ...
botmother web call <method> --data '{"bid": "<id>", "settings": {"menu_button": null}}'   # nested params as JSON
botmother web call <method> ... --verify /bot/<id>/<screen>   # adds what changed on that screen (before/after)
botmother web upload cover.png --target game_pic # -> {photo_id, ...} for a method's picture parameter
```

To find out what a screen changes: read it with `web page`, look up the method in `web methods`, then `web call` it with `--verify` on that screen. Nested parameters appear in `web methods` the way they're sent (`settings[menu_button][url]`). Pass them as `key[sub]=value` pairs or as `--data` JSON. Many settings go through `changeSettings` with `bid` plus a `settings` object. Screens live under `/bot/<id>/`: `apps`, `editapp/<n>`, `mainapp`, `menuapp`, `profile`, `commands`, `settings`, `usernames`, `payments`, `cloud`, and others.

### Chat fallback

```
botmother bf send "/mybots" [--file pic.png]
botmother bf click "Edit Bot"                    # exact match first, then case-insensitive, then a unique part
botmother bf last
```

## Errors

Known failures: `{"error": "<code>", "message": ...}`, exit 1. Codes include `not_logged_in`, `bot_not_found`, `app_not_found`, `botfather_error` (BotFather refused; the message says why), `confirmation_required`, `missing_value`, `webapp_auth_failed`, `webapp_changed`, `button_not_found`, `botfather_timeout`. Anything unexpected: `internal_error`, exit 2. No tracebacks.

## Safety

- Bot tokens are hidden in all output (`<bot token hidden>`).
- Deleting or disabling needs `--yes`.
- `botmother logout` ends the session on Telegram and deletes the local files.
