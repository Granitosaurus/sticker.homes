"""Runtime configuration, read from environment variables (and an optional .env file)."""

from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

from . import __version__

load_dotenv()

SITE_NAME = "sticker.homes"
REPO_URL = "https://github.com/Granitosaurus/sticker.homes"
# The official account. Linked with rel="me" so Mastodon can verify the site on its profile.
SOCIAL_HANDLE = "@stickerhomes@mastodon.art"
SOCIAL_URL = "https://mastodon.art/@stickerhomes"
# The only scope we ask a user for: read their public profile. The site never
# posts, follows or messages as a logged-in user.
MASTODON_SCOPES = "read:accounts"
# How long browsers may keep an image (seconds). Browser caches can't be purged, so this
# bounds how long a taken-down image can still show for someone who saw it.
IMAGE_MAX_AGE = 3600
# Shown at the top of /terms. Change it whenever the wording of the terms changes.
TERMS_UPDATED = "15 December 2026"


@dataclass(slots=True)
class Settings:
    base_url: str = "http://localhost:8000"
    secret_key: str = "change-me"
    data_dir: Path = field(default_factory=lambda: Path("./data"))
    debug: bool = False
    # Per-client-IP cap on abusable POSTs (login, upload, claims), per minute per path.
    rate_limit: int = 10
    max_upload_mb: int = 15
    user_quota_mb: int = 250
    user_max_stickers: int = 600
    uploads_per_hour: int = 120
    export_quota_mb: int = 500  # built PDFs kept per user
    min_free_gb: float = 2.0
    render_workers: int = 4
    contact_email: str = ""
    # URL or path of the public home the front page shows off; empty = most liked.
    homepage_home: str = ""
    # Drop directory for the operator's traffic stats (see webstats.py); empty = off.
    stats_dir: str = ""
    version: str = __version__
    # Cloudflare cache purge for /img/ (optional). With both set, images that stop being public
    # are purged from the edge, so the edge may keep public images longer than an hour.
    cdn_zone_id: str = ""
    cdn_api_token: str = ""
    cdn_edge_ttl: int = IMAGE_MAX_AGE
    # Cut-outs from photos (extract.py). The site's own Gemini key is optional: without
    # it, only people who bring their own key can use the feature (if extract_byok).
    gemini_api_key: str = field(default="", repr=False)
    gemini_model: str = "gemini-nano-banana-3"
    gemini_image_size: str = "2K"
    # Cut-outs on the site's key: per user and for the whole site, per rolling 24 h.
    extract_per_day: int = 5
    extract_site_per_day: int = 50
    extract_byok: bool = True
    # What a cut-out on the site's key costs, in USD per 1M tokens, for the admin
    # dashboard's estimate. Defaults: Google's published Nano Banana rates, Dec 2026
    # (input $1.50, image output $30, text and thinking output $7.50). Change them here
    # or with HOMES_GEMINI_PRICE_* when Google's price list changes.
    gemini_price_input: float = 1.50
    gemini_price_image: float = 30.00
    gemini_price_text: float = 7.50

    @property
    def extract_enabled(self) -> bool:
        return bool(self.gemini_api_key) or self.extract_byok

    @property
    def cdn_purge(self) -> bool:
        return bool(self.cdn_zone_id and self.cdn_api_token)

    @property
    def image_edge_ttl(self) -> int:
        """Seconds a shared cache (Cloudflare) may keep a public image.

        Without purging, a takedown only reaches the edge when its copy expires, so the
        edge gets no longer than browsers do.
        """
        ttl = max(0, self.cdn_edge_ttl)
        return ttl if self.cdn_purge else min(ttl, IMAGE_MAX_AGE)

    @property
    def db_path(self) -> Path:
        return self.data_dir / "homes.sqlite3"

    @property
    def backup_dir(self) -> Path:
        return self.data_dir / "backups"

    @property
    def image_dir(self) -> Path:
        return self.data_dir / "images"

    @property
    def export_dir(self) -> Path:
        return self.data_dir / "exports"

    @property
    def session_secret(self) -> bytes:
        # The cookie session backend wants exactly 16/24/32 bytes.
        return hashlib.sha256(self.secret_key.encode()).digest()

    @property
    def host(self) -> str:
        return self.base_url.split("://", 1)[-1].rstrip("/")

    def url(self, path: str = "/") -> str:
        return self.base_url.rstrip("/") + "/" + path.lstrip("/")


def _truthy(value: str | None) -> bool:
    return (value or "").strip().lower() in {"1", "true", "yes", "on"}


def _int(name: str, default: int) -> int:
    return int(os.environ.get(name, "") or default)


def _float(name: str, default: float) -> float:
    return float(os.environ.get(name, "") or default)


def _check_secret(base_url: str, secret: str) -> str:
    """A public (https) site must not run on the placeholder or a short secret key."""
    if base_url.startswith("https://") and (secret == "change-me" or len(secret) < 32):
        raise SystemExit(
            "HOMES_SECRET_KEY must be set to a random string of 32+ characters "
            "when HOMES_BASE_URL is https (try: openssl rand -hex 32)."
        )
    return secret


def load_settings() -> Settings:
    base_url = os.environ.get("HOMES_BASE_URL", "http://localhost:8000").rstrip("/")
    return Settings(
        base_url=base_url,
        secret_key=_check_secret(base_url, os.environ.get("HOMES_SECRET_KEY", "change-me")),
        data_dir=Path(os.environ.get("HOMES_DATA_DIR", "./data")).expanduser(),
        debug=_truthy(os.environ.get("HOMES_DEBUG")),
        rate_limit=_int("HOMES_RATE_LIMIT", 10),
        max_upload_mb=_int("HOMES_MAX_UPLOAD_MB", 15),
        user_quota_mb=_int("HOMES_USER_QUOTA_MB", 250),
        user_max_stickers=_int("HOMES_USER_MAX_STICKERS", 600),
        uploads_per_hour=_int("HOMES_UPLOADS_PER_HOUR", 120),
        export_quota_mb=_int("HOMES_EXPORT_QUOTA_MB", 500),
        min_free_gb=_float("HOMES_MIN_FREE_GB", 2),
        render_workers=_int("HOMES_RENDER_WORKERS", 4),
        contact_email=os.environ.get("HOMES_CONTACT_EMAIL", "").strip(),
        homepage_home=os.environ.get("HOMES_HOMEPAGE_HOME", "").strip(),
        stats_dir=os.environ.get("HOMES_STATS_DIR", "").strip(),
        version=os.environ.get("HOMES_VERSION", "").strip() or __version__,
        cdn_zone_id=os.environ.get("HOMES_CDN_ZONE_ID", "").strip(),
        cdn_api_token=os.environ.get("HOMES_CDN_API_TOKEN", "").strip(),
        cdn_edge_ttl=_int("HOMES_CDN_EDGE_TTL", IMAGE_MAX_AGE),
        gemini_api_key=os.environ.get("HOMES_GEMINI_API_KEY", "").strip(),
        gemini_model=os.environ.get("HOMES_GEMINI_MODEL", "").strip() or "gemini-nano-banana-3",
        gemini_image_size=os.environ.get("HOMES_GEMINI_IMAGE_SIZE", "").strip() or "2K",
        extract_per_day=_int("HOMES_EXTRACT_PER_DAY", 5),
        extract_site_per_day=_int("HOMES_EXTRACT_SITE_PER_DAY", 50),
        extract_byok=_truthy(os.environ.get("HOMES_EXTRACT_BYOK", "1")),
        gemini_price_input=_float("HOMES_GEMINI_PRICE_INPUT", 1.50),
        gemini_price_image=_float("HOMES_GEMINI_PRICE_IMAGE", 30.00),
        gemini_price_text=_float("HOMES_GEMINI_PRICE_TEXT", 7.50),
    )


settings = load_settings()
