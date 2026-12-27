# Implementation notes

Why things are the way they are. First iteration: 2026-12-06.

## Decisions taken with the owner

- **No AI upscaling in v1.** stork has no GPU; Real-ESRGAN on CPU takes minutes
  per image. Sources are enlarged by plain resampling, and the editor and the
  cart flag "soft ×N" past 1.15× (same threshold as sticker-sheet's auto mode).
  Uploads are stored at up to 4000 px, so a later GPU worker can upscale the
  stored originals without a migration. If that worker is added (e.g. on
  bulbul), it should *pull* jobs from the public site over HTTPS. stork must
  never reach into the fleet (one-way trust, see /etc/nixos/CLAUDE.md).
- **Public homes show everything in them**, the owner's unreviewed private
  stickers included. Reports and claims plus admin takedowns cover abuse.
  `services.can_view_image` encodes this rule: an image is visible if a sticker
  using it is public, or sits in a public, non-hidden home of a non-banned
  owner. A clone of someone's home skips the stickers the cloner can't use (the
  original owner's private ones), so private uploads don't spread by cloning.
- **Public homes are link-only unless an admin lists them** (2026-12-13). Because a
  public home shows unreviewed private stickers (copyright risk), it stays out of
  every directory until the owner picks "Public and listed" and an admin approves
  it. See "Home listing" below.
- **Open source, AGPL-3.0** (public repo; license chosen 2026-12-07).
- **Terms of service** (`/terms`, 2026-12-13): a plain-language template, not legal advice. Agreement
  is by use (a line on the login page and the upload form), with no checkbox: login is OAuth, so there's
  no signup form to block on, and existing users would otherwise need a forced re-accept flow.
  Takedowns go through the existing `/claims` form. Bump `config.TERMS_UPDATED` whenever the wording changes.

## Upload safety

- Every upload (file or URL) goes through `storage.normalise`: a Pillow decode
  with a 64 MP cap (the DecompressionBombWarning is turned into an error), an
  allow-list of formats (PNG/JPEG/WebP/GIF, first frame only), EXIF rotation,
  RGBA, a trim to visible pixels, a downscale to ≤ 4000 px, then a *fresh* PNG
  encode with no metadata. Bytes the user sent are never stored or served back.
  At most two decodes run at once (`_decode_slots`).
- 64 MP, not 40: dex's own `cat.png` is 48 MP. stork has 31 GB RAM / 8 cores.
- Images are served only through `/img/<sha>.(png|webp)`, which checks access.
  Public images are cached for an hour in browsers (not `immutable`: takedowns must
  reach browser caches); private ones get `private, max-age=3600`. See "Images and
  the CDN" for the edge.
- Quotas: per-user count, bytes (re-encoded size), uploads/hour; a site-wide
  free-disk floor refuses *new* images (dedup hits still work).
- **URL import SSRF defence** (`storage.fetch_url`): http(s) only, ports 80/443
  only, no userinfo, every resolved address must be `is_global` (that also
  covers loopback, RFC 1918, link-local/metadata 169.254, CGNAT/Tailscale
  100.64/10, ULA and v6 loopback). The request goes **to the checked IP**, with
  the original Host header and TLS SNI, which closes the DNS-rebinding window.
  Redirects are followed by hand (max 3), each hop re-checked. The body is
  streamed and cut off at the size limit, with a 10 s timeout. On stork,
  `rootless-podman-egress` additionally blocks the tailnet, LAN and host from
  the container.
- Upload filenames are only used to derive a display name (sanitised); never
  for paths.

## Rendering

- **Builds run in a child process, one at a time.** `pipeline.nest` forks a
  ProcessPool (fork context, and it relies on fork to share `_CTX` without
  pickling). Forking the multi-threaded uvicorn process can deadlock on locks
  held by other threads; the child is single-threaded, so it can fork safely.
  The child also gets `RLIMIT_AS` = 6 GB and a 240 s wall-clock timeout.
- The queue is in sqlite (`exports`), driven by the app's background loop
  (every 2 s). On startup `running` rows go back to `queued`, unless already
  tried twice (a build that takes the server down must not loop). **Run exactly one
  uvicorn worker** (`homes serve` forces it): more than one would run two loops
  and could double-claim a job. (`claim_next_export` isn't atomic across
  processes. Make it an `UPDATE ... RETURNING` before ever scaling out.)
- Live sticker previews (`/api/preview`) run in-process at ~450 px on a cached
  900 px copy of the source, with at most two at once and an in-memory LRU.
  They need login; the editor debounces slider moves by 180 ms. px/mm is
  capped (`PREVIEW_MAX_PX_PER_MM`) and renders are budgeted per user (429).
- `pipeline.py` is the ported sticker-sheet code (ruff-formatted, otherwise
  unchanged apart from `args` → `Options` and errors → `LayoutError`). Keep
  `apply_fx` in step with `editor.js`'s `fxStyle`: the browser preview of
  filters must match the print.
- Sheet options exposed to users are clamped (`OPTION_LIMITS`): gap ≥ 2 mm,
  margin 5-30 mm, angle step 5-90°. dpi is fixed at 360; per-border limits are
  the cutter limits from sticker-sheet (`BORDER_LIMITS`). Caps per home: 80
  entries, 300 copies.

## Web

- Same CSP as giveaway.quest (`script-src 'self'`, no inline anything) plus
  `blob:` in img-src for local upload previews. Everything interactive is in
  `static/app.js` (data-attributes) and `static/editor.js`.
- JSON/multipart API calls send the CSRF token in `x-csrftoken`, read from the
  `<meta name="csrf-token">` in base.html (`csrf_token()` Jinja callable).
- Litestar gotchas hit here: a query param named `scope` collides with the
  reserved ASGI `scope` kwarg (the library uses `?tab=mine`). Path params need
  `FromPath[...]` and JSON bodies `Annotated[..., Body()]`, or Litestar emits a
  deprecation warning (the tests run with `-W error::DeprecationWarning`).
  `TestClient.set_session_data({})` *merges*, so it doesn't log out; tests use
  `logout()` (sets `user_id` to None).
- `request_max_body_size` is 1 MB, raised to (max_upload_mb × 20 files + 1) MB
  on the two upload routes only.
- Database: `db.connect()` holds the single write lock for its whole block, so
  no network, image decoding or rendering inside it; read-only work uses
  `db.read()`.
- Requests to other servers go through `outbound.request` (total deadline, byte
  cap, no compression), never bare `httpx`.
- A built PDF keeps its images, so visitors only get it while every one is still
  in the home and usable (`services.export_is_shareable`).
- Admin routes 404 for non-admins (guard), so the area isn't advertised.

## Homes, designs and sheets (schema v3)

- A **home** collects *designs* (`home_stickers`: just which stickers). It has any
  number of **sheets** (`sheets` + `sheet_items`): each is its own print layout
  with per-sticker size, copies, filters, cut line and page options. Builds
  (`exports`) belong to a sheet (`exports.sheet_id`).
- Pages: `/user/<acct>/home/<slug>` (designs + each sheet's newest PDF),
  `.../edit` (pick designs, manage sheets), `.../sheet/<id>/edit` (the layout
  editor, `static/editor.js`). Pick/remove: `static/home-edit.js`.
- Designs keep the owner's order (`home_stickers.pos`, rewritten 0..n-1 by
  `services.reorder_home_stickers`; `POST /api/homes/<id>/stickers` takes `order`). The edit
  page reorders by pointer drag (touch needs a 250 ms hold, so swipes still scroll) or arrow
  keys. Reordering doesn't touch existing sheets; new sheets start in the home's order.
- A sheet can only use stickers that are in its home; removing a design from a
  home removes its entries from the home's sheets. Public visitors see only
  sheets that have a PDF; the owner also sees the "edited since built" flag.
- Migration v3 turned every old home into designs + a "Sheet 1" with its old
  layout and builds. `homes.options` is unused now. Back up the db before the
  first start on an existing install.

## Library editing

- "Mine" is edited inline (`static/library.js`): name, credit, tag chips, licence
  select and the private/public badge each save on their own via
  `PATCH /api/stickers/<id>` and `POST .../submit|withdraw`, `DELETE`. The old
  form routes (`/stickers/<id>/edit` etc.) still exist for no-JS use.
- Licence (`stickers.license`, keys in `services.LICENSES`) defaults to CC0.
  `arr` (all rights reserved) can't be submitted to the public library.
- PNG text chunks `Title`, `Author`, `License` (a creativecommons.org URL), `Source` and
  `Keywords` are read at upload (`storage.embedded_meta`, mapped in
  `services.embedded_fields`) and fill name/credit/licence/source/tags of a *new* sticker.
  Everything else is still stripped by the re-encode. They are claims, trusted like the edit
  form; stickers still start private and go through review. Used to seed open houses (OpenMoji).
- Admins get `ADMIN_LIMIT_FACTOR` (100x) the sticker count and storage caps and skip the hourly
  upload cap, and are exempt from the per-IP write rate limit (`web._throttled`); everyone else is
  limited by `HOMES_RATE_LIMIT`.
- Uploads start as soon as files are chosen/dropped, in batches of 5 per request
  (the write rate limit counts requests, not files).

## Review fixes (0.1)

- Edits to name/tags/credit/licence of a *public* sticker send it back to `pending`
  (re-review); CC BY etc. can't be saved without a credit while shared.
- `db.connect()` uses `BEGIN IMMEDIATE` (one writer at a time, no busy-upgrade errors).
- Mastodon instance hosts must resolve to public addresses (`mastodon._require_public`);
  the check isn't pinned to the connection like `storage.fetch_url`, so DNS rebinding
  is a residual risk. stork's egress firewall is the second layer.
- Search is FTS5 (trigram) over name/tags/credit; likes are one row per (home|sticker, user).

## Bluesky login (atproto OAuth, `bluesky.py`)

- Public client, scope `atproto` only. The profile is read without the token from
  Bluesky's public API, so we never need more. A confidential client would only
  buy long sessions, which we don't keep.
- No library: the Python atproto OAuth packages were at 0.1.0. PAR, PKCE and DPoP
  are a few functions on `cryptography`. `dnspython` is for handle TXT records.
- The client id is `<base_url>/oauth/client-metadata.json`, fetched by the user's
  server. Cloudflare must not challenge that path.
- `users.instance` is `atproto` and `remote_id` the DID, so a handle change or a
  server move keeps the account. The handle is refreshed at each login only.
- Handle -> DID -> DID document is checked both ways before redirecting, and the
  token's `sub` must be that DID. Every request is pinned to a checked public IP
  (`outbound.public_request`).
- No account linking: Mastodon and Bluesky logins are separate users.

## Follow-ups

- Deploy wiring on stork: the `giveaway-quest` treatment (compose unit, tag
  deploy timer, cloudflared.env split, B2 backups). `data/images` is immutable
  content-addressed files, so back it up with `rclone copy --immutable` beside
  the db snapshot.
- Notify uploaders of review decisions (Mastodon DM from a site account, like
  gq's winner DMs)?
- A GPU upscale worker (see above), and "remove plain background" for JPEGs.
- Per-sticker report links in the library (today: one report link per home page,
  and the claims form takes any URL).
- Delete-account flow (today: an admin bans; there's no self-serve deletion).
- `exports` and `home_items` keep a sticker alive only while it exists: deleting
  a public sticker removes it from *other* users' homes (cascade). The library
  "Delete" confirm says so; consider soft-retiring public stickers instead.

## Builder (combination stickers)

- Users see this as **Build** (`/build`, `/build/{id}`, `POST /api/build/{id}`); it was called
  Generate through v0.6, and `/generate*` still 301s to `/build*`. In code a sticker set is still a
  "generator" (`generators.py`, `static/generators/*.json`).

- A generator is one JSON file in `static/generators/` (layers, each with options holding an SVG
  fragment with `{{FILL}}`/`{{STROKE}}`/`{{INK}}` placeholders, see "Colours" below). It's built by `scripts/build_openpeeps.py`
  from a react-peeps checkout (the Open Peeps art is CC0; see `static/generators/NOTICE.md`).
  v1 is busts only; sitting/standing poses exist upstream but aren't extracted.
- The same JSON drives the browser preview (`static/build.js`, `compose`) and the saved PNG
  (`generators.compose_svg`); keep the two in step, like `apply_fx`/`fxStyle`.
- The client sends only choices (part ids, `#rrggbb` colours, flip). `generators.clean_selection`
  validates them against the registry and the server renders with resvg (`resvg-py`, bundled wheel,
  no system libs). No user markup or bytes reach the rasteriser. The PNG carries Title/Author/
  License/Source/Keywords chunks, so it goes through `services.ingest` like an upload: quotas,
  dedup (identical choices give the same sticker) and credit/licence prefill all behave the same.
- Not stored: the selection itself, so a generated sticker can't be reopened for editing yet
  (would need a `stickers.generator` JSON column + migration).
- A few parts overflow the 850x1200 canvas (arms, tall hair), so boxes are measured on a larger canvas
  and the view widens to the chosen parts (`generators.view_for` / `viewFor` in build.js).
- Layer settings read by both composers: `required` (no "None"), `chance` (randomise), `color_from`
  (paper areas follow another layer's colour, e.g. the hand follows skin), `into` (drawn inside another
  layer at its `{{key}}` placeholder, e.g. a shirt print), `fill_label`.
- Open Peeps has a single "paper" colour: the outfit's fill paints the fabric and the neck/hands, and
  the hair part's fill paints the face. So hair has `color_from: body` and the colour row reads "Skin
  and outfit colour"; giving hair its own paper colour split the skin in two (fixed after v0.6). The
  hair's own colour goes on its ink only.
- Colours: `{{FILL}}` is paper (the layer's colour, or `color_from`'s), `{{STROKE}}` the line colour of
  the whole sticker, `{{INK}}` the part's own colour on its lines (or `ink_from`'s, e.g. Notionists
  eyebrows follow the hair). `{{UID}}` names a part's clip path and is made unique per drawing (the
  page shows a part in the preview and a thumbnail). `generators.paint` / `paint` in build.js.
  Layer `fill: true` means the layer has a colour row; `ink: true` layers pick random colours from
  the darker half of the palette and default to `default` (#000000).
- Hair, beards and glasses are drawn in ink, so through v0.7 the only control that recoloured them was
  the line colour, shown under every tab, which recoloured every line ("hair colour leaks into
  everything"). Now their ink is `{{INK}}`. Open Peeps hair ink is one path for the hair *and* the
  jaw/ear outline, so the build script draws it twice: line colour, then `{{INK}}` clipped to where the
  ink is thick (`genlib.mass`: an opening of radius 11, traced to a path with `genlib.trace`).
  Hairstyles that are mostly outline (Bald, Bangs, Mohawk, Beanie, Corn Rows, ...) have no hair
  colour, and the colour row hides when the chosen part doesn't use its colour. Dark clothing areas
  are ink too, so they still follow the line colour.
- Leak check: `generators.colour_leaks` changes each part colour and counts changed pixels outside
  the layers that use that colour; `build_check.py` flags any, and tests run it on random builds.
- Notionists shirt prints are drawn in `currentColor`; each outfit wraps `{{graphic}}` in
  `<g color="{{STROKE}}">` or `<g color="{{FILL}}">`, whichever stands out on that shirt (the build
  script samples it). This replaced upstream's white print + `mix-blend-mode: difference`, which turned
  prints the complementary colour on coloured outfits. Open-jacket outfits (05-10) mask the print to
  the visible shirt; they carry a `slot` [x, y, w, h] and the print is shrunk to fit it
  (`generators.fit_print` / `fitPrint`), so it isn't cut off by the jacket.
- Parts must not use `style` attributes (CSP), and no part needs a class or blend mode any more.
- Visual check: `uv run python scripts/build_check.py` renders seeded random builds, every print on
  every outfit (and every part with `--sweep`) exactly as saved, flags crops at the image edge,
  prints spilling out of their slot and colour leaks, and writes contact sheets + `report.md` to
  `build-check/`.
  Add `--review` (and `uv run --with anthropic`) to have Claude look at each sheet for visual bugs;
  it needs `ANTHROPIC_API_KEY` or an `ant auth login` profile and skips cleanly without one.
  `STICKER_REVIEW_MODEL` overrides the model.
- To add a generator: write a build script (see `scripts/genlib.py`) that emits the same JSON shape.

## Home listing (schema v6)

- A home is private, public link-only, or public and listed. `homes.is_public` is
  still "anyone with the link"; `homes.listing` (`unlisted | pending | listed |
  rejected`) is the directory part. Directories are the front page (its list and the
  featured `HOMES_HOMEPAGE_HOME`), `/houses`, profiles (`/user/<acct>`) and
  `sitemap.xml`; all of them filter on `services.LISTED_SQL` (public, not hidden,
  owner not banned, listing = listed). New directory queries must use it too.
- The owner's choice is one radio (`visibility` = private/unlisted/listed) on the
  new-home form (default private) and in home settings. Asking for a listing sets
  `pending`; the admin decides in the "Open house listing requests" queue on
  `/admin` (`POST /admin/listings/<id>`), which shows the owner's own non-library
  stickers, the part nobody has reviewed. A declined request keeps its note and stays
  `rejected` until the owner asks again. Going private drops an approval.
- Adding the owner's own non-library stickers to a listed home sends it back to
  `pending` (`add_home_stickers`); public-library stickers don't. A sticker that
  leaves the library *after* the home was approved doesn't trigger a re-review.
- Home pages that aren't listed send `<meta name="robots" content="noindex">`, so a
  shared link doesn't get them into search results. Likes still work by link.
- Migration v6: every home that was public at upgrade time stayed listed, without
  review (owner's choice, 2026-12-13); private homes start unlisted.

## Images and the CDN (`cdn.py`)

- The site is only reachable through the Cloudflare Tunnel, so Cloudflare already sits in
  front of `/img/`; `.png`/`.webp` are in its default cached extensions. No separate asset
  host or R2 bucket: images stay same-origin, so `can_view_image` keeps deciding every
  request and the CSP needs nothing new.
- The answer for one URL depends on who asks, so: public images `public, max-age=3600,
  s-maxage=<edge ttl>`; private ones `private`; 404s `no-store` (a cached 404 would hide a
  freshly shared image, and Cloudflare caches 404s for a few minutes by default).
  `no_cookies_on_shared_cache` (app.py) drops Set-Cookie from any `public` response: the
  session and CSRF middlewares would otherwise add one, and Cloudflare doesn't cache those.
- ETag is `"<sha>.<ext>"` (content-addressed, never changes); `If-None-Match` gets a 304.
- Edge TTL (`HOMES_CDN_EDGE_TTL`) is capped at the browser hour unless purging is set up
  (`HOMES_CDN_ZONE_ID` + `HOMES_CDN_API_TOKEN`). With it, sqlite triggers
  (`db.SCHEMA_POST`) queue into `cdn_purge` every image that may have lost visibility:
  sticker hidden / left the library / deleted, home made private or hidden / deleted,
  sticker removed from a home, owner banned. Triggers rather than calls in services, so
  the CLI and FK cascades are covered too. `cdn.flush` (background loop, every 2 s)
  re-checks each sha with `image_is_public` and purges the `.png` and `.webp` URLs of the
  ones that aren't, 30 URLs per API call; on failure it keeps the queue and retries after
  60 s. Without purge settings it only empties the queue.
- The triggers are `CREATE TRIGGER IF NOT EXISTS`: changing one later needs a `DROP
  TRIGGER` in a migration, or old databases keep the old body.
- Downloads: the sticker popup's "Download PNG" is `/img/<sha>.png?dl=<name>`, the same
  access check, with `Content-Disposition: attachment; filename="<slug>.png"` and a
  `private` cache policy, so query-string variants never sit at the edge (URL purges
  don't cover them). It's the stored original, not the print version with filters/border.

## Sticker ids, short links and back-print QR codes

- A QR code on a printed sheet points at `/s/<id>` for good, so **sticker ids must never be
  reused**. `stickers.id` is `AUTOINCREMENT` since schema v7 (plain rowids hand the top id to the
  next insert after a delete). The v7 migration rebuilds the table (create, copy, drop, rename; the CDN purge triggers on other tables are dropped around it and recreated by `SCHEMA_POST`;
  indexes and FTS triggers back); ids deleted *before* it can't be protected, but nothing was printed
  then. `/s/<id>` redirects to `/library?sticker=<id>`; a private or removed sticker lands on the
  library with a note.
- `stickers.description` (280 chars, one line): shown in the popup, edited inline in "Mine". Editing
  it sends a public sticker back to review, like name/credit/tags.
- Sheet option `backprint` (`backprint.py`): the PDF gets front, back, front, back pages. Each code
  is placed at the middle of the sticker's biggest inscribed circle, mirrored across the page
  (long-edge flip) but not itself mirrored. The URL is upper-cased so QR alphanumeric mode applies;
  error correction Q keeps ids up to 5 digits at version 2 (25x25), 4 dots per module at 360 dpi
  (about 7 mm). A 3-dot version-1 code was read fine by a phone on dex's inkjet. Stickers whose
  circle is smaller than the code plus 1 mm of registration slack get none (about under 12 mm).
- Old builds stay "current": the spec only gains `backprint`, item `id`s and `qr_base` when the
  option is on. Back pages aren't in the preview thumbnails (previews list front pages only).
- Not done: a human-readable URL printed under the code, a short-edge flip option.

## Cut out (`extract.py`, schema v8)

- `/extract`: upload a still (photo, film frame), say in a few words what to cut out, and
  Google's Gemini image model returns that subject on a transparent background. The
  browser shows it; "Add to my stickers" posts it back to `/api/extract/save`, an ordinary
  upload (`normalise` + `ingest`: quotas, dedup) that also sets the name and licence.
  Nothing is stored before the user saves, so bad results don't clutter the library.
- Model: `gemini-nano-banana-3` (Nano Banana 3, released 2026-12-08; Gemini API paid tier
  only, no free tier), through the Interactions API (`POST .../v1beta/interactions`) with
  an image response format of `background: transparent`, `mime_type: image/png`,
  `image_size` from `HOMES_GEMINI_IMAGE_SIZE`. `HOMES_GEMINI_MODEL` swaps the model. The
  reply parser takes the last image of the model's own output (`steps` of type
  `model_output`, `outputs`, `output_image` or generateContent's `candidates`), never the
  input the API may echo back.
- The photo is decoded with the upload checks (`storage.photo_for_model`) and re-encoded
  (JPEG, or PNG if it has alpha, at most 2048 px), so EXIF/GPS never reach Google. The
  model's PNG goes through `storage.normalise` before it reaches the browser.
- Throttling, site key only: per user (`HOMES_EXTRACT_PER_DAY`, default 5) and site-wide
  (`HOMES_EXTRACT_SITE_PER_DAY`, default 50) per rolling 24 h, in the `extractions` table
  (no photo or prompt kept). A call is counted before it goes out, so parallel requests
  can't slip past; a call the model never answered (network error, non-200) is deleted
  again, an answer without an image still counts. Admins are never throttled: no per-user or
  site limit, no in-flight slot, no per-IP rate limit. Their calls don't use up the
  site-wide allowance for everyone else, but are still recorded and priced. Everyone else:
  at most 3 calls in flight site-wide (`extract._slots`, 429 past that), and the per-IP
  write rate limit applies to every call.
- Bring your own key (`HOMES_EXTRACT_BYOK`, on by default): the key stays in the user's
  browser (`localStorage` if they tick "remember", otherwise `sessionStorage`) and goes only
  in the `x-gemini-key` header of `/api/extract`. The server uses it for that one call; it
  is never written to the database, logged, or put in a response. Errors are our own
  messages, never the upstream body. Calls on an own key are recorded (`own_key = 1`) but
  not limited. Not stored server-side on purpose: an encrypted copy would still be
  decryptable by whoever holds `HOMES_SECRET_KEY`, and the key is only needed while the
  user is on the page. The CSP (`script-src 'self'`) is what keeps other scripts away from
  `localStorage`.
- Saved cut-outs default to "All rights reserved": the photo is often someone else's (a
  film still), and that licence can't be submitted to the public library. The user can
  pick another when they own the photo.
- Costs: every answered call keeps the model, image size and the token usage the reply
  reported (`usage.total_input_tokens` / `total_output_tokens` / `total_thought_tokens`, or
  generateContent's `usageMetadata`) and a USD estimate at `HOMES_GEMINI_PRICE_*`. Output
  tokens are priced as image output, thinking as text. A reply without usage is priced
  from the size (`extract.IMAGE_TOKENS`: 1120 / 1680 / 3780 tokens for 1K / 2K / 4K) and
  flagged. The admin dashboard (`services.extract_costs`) shows site-key spending today,
  over 7 days, this month and all time (UTC), the month's top users, and how many calls
  ran on people's own keys (not on the site's bill). Prices are Google's Dec 2026 rates for
  Nano Banana (1K $0.034, 2K about $0.05); Google's billing stays the real bill.
- Not done: picking a region by tapping or drawing on the photo (the model supports it),
  layer decomposition (several cut-outs at once), and a per-user setting for an own key.

## Link previews and page metadata (`cards.py`)

- `base.html.jinja` writes every `og:`/`twitter:` tag from the page's `title` and `description`
  blocks; pages override `og_title`, or pass `card` (picture + alt), `canonical`, `share_url` or
  `fediverse_creator` to `render`. Error pages empty the `social` block and are `noindex`.
- A public home (link-only included, that's what gets shared) has `/user/<acct>/home/<slug>/card.jpg`,
  a public library sticker `/s/<id>/card.jpg`: 1200x630, drawn from the 320 px thumbnails and kept in
  memory. Access is checked as a stranger, whoever asks, because the answer is cached for everyone.
  JPEG because WhatsApp drops heavy images.
- The `?v=` hash changes with the title, theme and stickers, so platforms fetch a new picture. Cards
  aren't in the CDN purge queue: they expire after 5 minutes at the edge instead. Platforms keep their own
  copies, which no takedown of ours can reach.
- `cards.THEMES` repeats the `.home-theme-*` colours of `assets/app.css` as hex; keep them in step.
- The font is Nunito (OFL, `sticker_homes/fonts/`). It has no emoji, CJK, Thai or Arabic: such characters
  are dropped from the picture, and a title made mostly of them becomes "A sticker home" (the text tags
  keep the real title).
- Site and guide cards plus the PNG/ICO icons are built by `scripts/build_social.py` and committed.
- `fediverse:creator` credits a home's Mastodon owner. Mastodon only shows it if they allow this domain in
  their profile's author attribution settings; same for @stickerhomes on the site's own pages.
- HEAD is answered like GET (`app.answer_head`); Litestar alone returns 405.

## Operator traffic stats

- `webstats.py` (same module as giveaway.quest): an ASGI wrapper around `app.asgi_handler`
  (app-level `middleware=` is per matched route and would miss 404s) counts requests per minute,
  per route template, per client IP (hourly) and distinct IPs per day, then writes `stats.json`
  every 15 s to `HOMES_STATS_DIR` (compose bind-mounts `/var/lib/roost-drop/sticker.homes`). The
  host's roost-agent republishes it; roost keeps per-IP rows 14 days. User-Agent is only
  classed, plus the self-reported name for bots and tools (`bot_name`).
- `/img/` hits served from Cloudflare's edge never reach the app, so they aren't counted.
- On stork, once: `mkdir /var/lib/roost-drop/sticker.homes && podman unshare chown 10001:10001
  /var/lib/roost-drop/sticker.homes` (check the container uid in the Dockerfile first).

## Printing guide (`/guide`)

- All text, figure slots and controls are in `templates/guide.html.jinja`; the page reads fine as an
  article without JS or WebGL. `static/guide/`: `scenes.js` (one function per animation), `kit.js`
  (materials, bendable paper, sticker art, the machines), `guide.js` (runs the figures).
- A figure is `figure('<scene>', tint, alt)`. Buttons and sliders carry `data-stage/-key/-value` and
  land in the scene's `S.state`; captions use `data-when="stage:key:value"` (or `:from:to`).
- One WebGL renderer draws every figure and copies it to that figure's 2D canvas (browsers cap live
  contexts). Only visible figures are drawn. Every figure starts by itself when it comes into
  view, also with reduced motion (owner's choice, 2026-12-27), and has a pause button; `poster` is
  the moment a paused figure shows when its mode changes.
- three.js is vendored as `static/vendor/three-<version>.min.js`, a tree-shaken bundle made by
  `scripts/build_three.sh`: the CSP allows no CDN and no inline import map. Using another three
  class means adding it to that script's list and rebuilding. Renovate doesn't track it.
- `guide.js` passes its own `?v=` on to the modules it imports, so a release never mixes versions.
- The inset demo is to scale for the pipeline defaults (`Options.outline` 2 mm, `line_width`
  0.35 mm); change it (and its captions) if those change.
