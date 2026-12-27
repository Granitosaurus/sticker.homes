# sticker.homes

Build sticker collections ("homes") from your own PNGs plus a shared,
admin-approved public library. Style each sticker (size, copies, filters, cut
line), then export a print-ready A4 PDF that a scan-to-cut machine (ScanNCut
Direct Cut) cuts in one pass. Homes can be made public and shared at
`/user/<you@instance>/home/<name>` (Bluesky: `/user/<handle>/home/<name>`).

It's the web version of `raven:~/projects/sticker-sheet`: the layout pipeline
(`sticker_homes/pipeline.py`) is that tool's code with the CLI, Real-ESRGAN and
KDE Connect removed. The skeleton (Mastodon login, sqlite, Litestar, CSP,
rate limits, container) comes from giveaway.quest.

Stack: Python 3.13 · Litestar · SQLite · Jinja · Tailwind v4 + daisyUI ·
vanilla JS for the editor (no framework, no inline scripts) · Pillow/numpy/scipy
· img2pdf · cyclopts CLI.

## Development

```sh
cp .env.example .env          # set HOMES_SECRET_KEY at least
nix develop                   # python, uv, tailwind+daisyUI, ruff; runs `uv sync`
dev                           # build CSS, serve http://127.0.0.1:8000 with reload
uv run pytest -W error::DeprecationWarning
ruff check . && ruff format .
uv run homes --help
```

Mastodon redirects back to `HOMES_BASE_URL/auth/callback`, so log in through
`http://127.0.0.1:8000` on the same machine (see giveaway.quest's README).
Bluesky works the same way: off https the app uses atproto's `http://localhost`
development client, which redirects to `127.0.0.1`.

## Configuration

| Variable | Default | Meaning |
|---|---|---|
| `HOMES_BASE_URL` | `http://localhost:8000` | Public URL: OAuth redirect, share links, sitemap |
| `HOMES_SECRET_KEY` | `change-me` | Signs session + CSRF cookies, keys the claims IP hash. The app refuses to start with the default or under 32 chars when `HOMES_BASE_URL` is https |
| `HOMES_TRUSTED_PROXIES` | `127.0.0.1` | Peers whose `X-Forwarded-For` is believed (the tunnel/proxy address, e.g. the cloudflared container IP). Never `*` |
| `HOMES_DATA_DIR` | `./data` | `homes.sqlite3`, `images/`, `exports/`, `backups/` |
| `HOMES_DEBUG` | off | Tracebacks in responses |
| `HOMES_RATE_LIMIT` | `10` | Per-IP POSTs/minute on login, uploads, claims; `0` disables |
| `HOMES_MAX_UPLOAD_MB` | `15` | Per file, before decoding |
| `HOMES_USER_QUOTA_MB` | `250` | Stored (re-encoded) bytes per user |
| `HOMES_USER_MAX_STICKERS` | `600` | Stickers per user |
| `HOMES_UPLOADS_PER_HOUR` | `120` | New stickers per user per hour |
| `HOMES_EXPORT_QUOTA_MB` | `500` | Built PDFs kept per user; the oldest are deleted beyond it |
| `HOMES_MIN_FREE_GB` | `2` | Refuse new images below this much free disk (site-wide) |
| `HOMES_RENDER_WORKERS` | `4` | Processes the layout step may use per export |
| `HOMES_CONTACT_EMAIL` | empty | Shown on `/claims` as an alternative channel |
| `HOMES_HOMEPAGE_HOME` | empty | URL or `/user/<acct>/home/<slug>` of the listed home shown on the front page; if unset or not listed, the most liked listed home |
| `HOMES_CDN_ZONE_ID` | empty | Cloudflare zone of `HOMES_BASE_URL`; with the token, images that stop being public are purged from Cloudflare's cache |
| `HOMES_CDN_API_TOKEN` | empty | Cloudflare API token with Zone > Cache Purge > Purge on that zone only |
| `HOMES_CDN_EDGE_TTL` | `3600` | Seconds Cloudflare may keep a public image (`s-maxage`). Capped at 3600 unless both settings above are set |
| `HOMES_GEMINI_API_KEY` | empty | The site's own Gemini API key for Cut out (`/extract`). Empty: only people who bring their own key can use it |
| `HOMES_GEMINI_MODEL` | `gemini-nano-banana-3` | Image model for cut-outs (Nano Banana 3) |
| `HOMES_GEMINI_IMAGE_SIZE` | `2K` | Cut-out resolution asked of the model: `1K`, `2K` or `4K` |
| `HOMES_EXTRACT_PER_DAY` | `5` | Cut-outs per user per rolling 24 h on the site's key (admins: no limit). `0`: own keys only |
| `HOMES_EXTRACT_SITE_PER_DAY` | `50` | Cut-outs for the whole site per rolling 24 h on the site's key |
| `HOMES_EXTRACT_BYOK` | `1` | Let people use their own Gemini key (kept in their browser). With this off and no site key, Cut out is hidden |
| `HOMES_GEMINI_PRICE_INPUT` | `1.50` | USD per 1M input tokens, for the admin dashboard's cut-out cost estimate |
| `HOMES_GEMINI_PRICE_IMAGE` | `30.00` | USD per 1M image output tokens (about $0.034 per 1K image, $0.05 per 2K) |
| `HOMES_GEMINI_PRICE_TEXT` | `7.50` | USD per 1M text and thinking output tokens |

## Admin CLI

Admins live in the database (`users.is_admin`), not in env. Someone has to log in once, then:

```sh
homes admin grant you@fosstodon.org     # or: revoke
homes admin users                       # usage per user, A=admin B=banned
homes admin ban user@instance [--unban] # also hides their stickers and homes
homes library queue                     # pending public-library submissions
homes library approve <id> [--note ..] / reject <id> --note "why"
homes library hide <id> [--unhide]      # takedown everywhere
homes library delete <id> --yes
homes library list [--status pending] [--owner u@i] [-q cat]
homes home list [--public] / home hide <id> [--unhide]   # flags P/H, then L listed, R listing in review, X declined
homes claims list [--all] / show <id> / resolve <id> [--note ..] [--dismiss|--reopen]
homes stats / backup / gc [--dry-run] / serve / init-db
```

The same review queue, claims inbox and hide buttons are at `/admin` (a 404 for
non-admins).

## How it fits together

- **Users** log in with Mastodon (`read:accounts`) or Bluesky / any atproto
  account (`atproto`, authentication only). Either way the token is revoked right
  after login and never stored. The two give separate accounts. A Mastodon user is
  `name@server`, a Bluesky user their handle (`homes admin grant you.bsky.social`).
- **Stickers** are a user's entries for **images**. Images are content-addressed
  (`data/images/<sha[:2]>/<sha>.png` + `.webp` thumbnail) and shared between users
  who upload the same file. A sticker is `private` → `pending` (submitted, needs a
  credit) → `public` (admin approved) or `rejected`; `hidden` is an admin takedown.
- **Homes** collect designs (stickers) and have a theme. Each home has **sheets**:
  print layouts of its stickers (size, copies, effects, border, page options). The
  sheet editor autosaves the list as JSON (`PUT /api/sheets/<id>/items`); the
  server re-validates and clamps every value with the pipeline's limits.
- **Exports** are queued (`POST /api/sheets/<id>/export`) and built one at a time
  by the app's background loop in a **subprocess** (`python -m sticker_homes.render`)
  with a timeout and an address-space limit. Every request builds afresh; a hash
  of everything that affects the PDF marks builds that are out of date.
  The newest build per sheet is kept; older ones are pruned after 14 days.
- **Public homes** show all their stickers, including the owner's private ones
  (by design, see NOTES.md), and offer each sheet's last built PDF to anyone.
- **Claims** (`/claims`) land in a table for an admin to read; nothing is
  automated. Rate-limited per IP (middleware + 5/day per keyed IP hash) and
  capped at 500 open.

See `NOTES.md` for the security model, design decisions and follow-ups.

## License

The code is licensed under the [GNU AGPL-3.0](LICENSE.md). Bundled generator art is CC0
(see `sticker_homes/static/generators/NOTICE.md`), the Nunito font in `sticker_homes/fonts/` is OFL; uploaded stickers keep their own licences.
