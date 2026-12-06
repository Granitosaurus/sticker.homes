# sticker.homes

Litestar + sqlite web app; read `README.md` (run/config/CLI) and `NOTES.md`
(security model, design decisions, gotchas) before changing things.

- Work inside the flake shell: `nix develop` (Python 3.13 from nix, uv, tailwind+daisyUI, ruff).
- Tests: `uv run pytest -W error::DeprecationWarning`. Lint: `ruff check . && ruff format .`.
- Domain logic goes in `sticker_homes/services.py` (takes a connection first);
  handlers stay thin and are registered via Routers.
- Uploads must go through `storage.normalise` / `storage.fetch_url`; never
  store or serve user bytes directly, never fetch a URL any other way.
- `pipeline.py` is ported from `~/projects/sticker-sheet`; `apply_fx` must stay
  in step with `fxStyle` in `static/editor.js`.
- No inline scripts/styles/handlers (CSP is `script-src 'self'`).
- Never commit `.env`, `cloudflared.env`, `data/`, or the built `sticker_homes/static/app.css`.
