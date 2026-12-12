# botmother: guide for AI agents

botmother changes Telegram bot settings that only @BotFather can change. It works as its own device logged into the user's Telegram account. Print this guide with `botmother guide`.

## Contract

- stdout carries JSON only. Long-running commands (`login qr`) print one JSON object per line.
- On success the exit code is 0. A known failure prints `{"error": "<code>", "message": "..."}` with exit 1. Anything unexpected is `internal_error` with exit 2.
- Nothing prompts. The one exception: `login password` asks with hidden input, but only when a person runs it in a real terminal.
- Wherever a command takes a bot, you can pass `@username`, `username` or the numeric id.
- Every `set`, `edit` and `replace` reads BotFather again afterwards and prints `before` and `after`. Rely on that read-back. Don't re-check by hand.

## First step, every time

```
botmother login status
```

If the result is `logged_in`, go ahead. If it is `logged_out`, run the login below. It needs the user once.

## Login (the user is needed once)

Pick one:

**QR (default).** Run `botmother login qr` in the background. It prints a line about every 30 s:
`{"status": "scan_qr", "qr_text": "...", "qr_png": "/path.png", "url": "tg://login?...", "expires": ...}`
Show the newest `qr_text` to the user inside a code block, or open `qr_png` if they're at this machine. Tell them: *Telegram on your phone → Settings → Devices → Link Desktop Device, then scan.* The command then ends with `logged_in`, `password_needed` or `qr_timeout`.

**Phone.**
```
botmother login phone +34600000000     # Telegram sends a code to the user's app
botmother login code 12345             # the user tells you the code
```

**If the result says `password_needed`** (the account has 2FA): never ask the user to type the password into the chat. Ask them to do one of these:
- run `botmother login password` in their own terminal (hidden input);
- pipe it from a password manager: `op read "op://..." | botmother login password`;
- on macOS, let them type it into a hidden dialog:
  `osascript -e 'text returned of (display dialog "Telegram 2FA password" default answer "" with hidden answer)' | botmother login password`

Then confirm with `botmother whoami`.

## Recipes

**Which bots exist**
```
botmother bots                                   # [{"id", "username", "name"}]
```

**See every Mini App URL of a bot**
```
botmother urls list @bot
# {"main_app": {"enabled", "url", "mode"}, "menu_button": {"enabled", "title", "url"}, "apps": [ ...named apps ]}
```

**Move a bot to a new domain** (e.g. after a deploy to a new host). Run the dry run first and check what it would change:
```
botmother urls replace @bot https://old.example.com https://new.example.com --dry-run
botmother urls replace @bot https://old.example.com https://new.example.com
```
It succeeded only if `"ok": true`. `still_on_old` lists anything that didn't move. A prefix ends at a host or path boundary, so `https://a.com` won't touch `https://a.com.evil.net`. Path, query and the main app's mode are kept.

**Main Mini App** (the "Open App" button on the bot's profile)
```
botmother mainapp get     @bot                   # {"enabled", "url", "mode"}
botmother mainapp set     @bot --url https://... [--mode compact|fullsize|fullscreen]
botmother mainapp disable @bot --yes
```
If you don't pass `--mode`, the current mode stays.

**Menu button** (the button next to the chat input)
```
botmother menu get     @bot                      # {"enabled", "title", "url"}
botmother menu set     @bot --url https://... --title "Open"
botmother menu disable @bot --yes
```
What you don't pass is kept. If the button is off, pass both, or you get `missing_value`.

**Named Mini Apps** (direct links `t.me/<bot>/<short_name>`)
```
botmother app list   @bot                        # [{"id", "short_name", "title", "description", "url", "photo_id"}]
botmother app get    @bot <short_name|id>
botmother app create @bot --short-name game --title "Game" --description "..." --url https://... --photo cover.png
botmother app edit   @bot <short_name|id> [--title] [--description] [--url] [--photo]
botmother app delete @bot <short_name|id> --yes
```
Photos are center-cropped to 640x360. GIF and MP4 files are uploaded as they are.

## Anything else: the raw Mini App API

When no command above covers what you need (profile, commands, settings, usernames, payments, ...), use the same internal API the BotFather Mini App uses:

```
botmother web methods                            # all methods and the parameters the Mini App sends
botmother web page /bot/<id>/<screen>            # any screen as JSON: text, links, fields, toggles, state
botmother web call <method> key=value ...
botmother web call <method> --data '{"bid": "<id>", "settings": {...}}'
botmother web call <method> ... --verify /bot/<id>/<screen>    # adds {"changed": {field: {before, after}}}
botmother web upload pic.png --target <target>   # returns a photo_id for a method's picture parameter
```

Workflow:
1. Read the screen with `web page` to see its fields and their current values.
2. Find the method in `web methods`. Nested parameters are shown the way they're sent, e.g. `settings[menu_button][url]`.
3. Call it with `--verify` on the same screen, then check `changed`.

Screens are under `/bot/<id>/`: `profile`, `commands`, `settings`, `apps`, `editapp/<n>`, `mainapp`, `menuapp`, `usernames`, `payments`, `games`, `login`, `transfer`, `cloud`, and others. Get `<id>` from `botmother bots`. Most settings go through `changeSettings` with `bid` plus a `settings` object.

The API is undocumented and can change. If something fails with `webapp_changed`, fall back to chat:

```
botmother bf send "/mybots"
botmother bf click "Edit Bot"     # matched: exact, then case-insensitive, then a unique part of the text
botmother bf last [-n 3]
```

## Rules

- **Ask the user before** anything destructive or hard to undo: deleting a bot (`requestDeleteBot`), transferring one (`requestTransferBot`, `checkTransferRecipient`), revoking a token (`revokeAccessToken`, `revokeCloudToken`, `revokeOIDCClientSecret`), removing usernames, deleting apps, disabling the main app or the menu button. Commands that delete or disable refuse without `--yes`. Don't add `--yes` until the user has said yes.
- Bot tokens are replaced with `<bot token hidden>` in all output. Don't try to get them some other way. Ask the user if you need one.
- Don't run `botmother logout` unless the user asks. It ends the session, and logging in again needs them.
- For bulk URL changes, run `--dry-run` first.

## Errors and what to do

| code | meaning, next step |
|---|---|
| `not_logged_in` | Run the login above. |
| `bot_not_found` | Check `botmother bots`. Only bots of the logged-in account are visible. |
| `app_not_found` | Check `botmother app list @bot`. |
| `not_found` | No such Mini App screen. Check the path after `/bot/<id>/`. |
| `botfather_error` | BotFather refused. `message` says why (bad URL, short name taken, ...). Fix the input. |
| `missing_value` | A required option is missing, e.g. both `--url` and `--title` are needed to turn on a menu button that's off. |
| `confirmation_required` | Destructive. Ask the user, then add `--yes`. |
| `bad_arguments`, `bad_json`, `file_not_found` | Fix the command. |
| `upload_failed` | The image was rejected. Try PNG or JPG. |
| `webapp_auth_failed`, `webapp_http_error` | Retry once. If it still fails, check `login status`. |
| `webapp_changed` | Telegram changed the Mini App. Use `web page` and `web methods` to adapt, or the `bf` chat fallback. |
| `button_not_found`, `botfather_timeout` | Chat mode. Check `bf last` and retry. |
| `qr_timeout` | Nobody scanned. Run `login qr` again when the user is ready. |
| `password_needed` (status, not an error) | See 2FA above. |
| `bad_code`, `bad_password` | Ask the user again. |
| `no_pending_login`, `wrong_step` | Start over with `login qr` or `login phone`. |
| `missing_password` | No password on stdin. Use one of the 2FA options. |
| `internal_error` (exit 2) | A bug. Report `message` to the user. |
