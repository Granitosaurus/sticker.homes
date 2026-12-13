<!--
Add a bullet point per notable change as you work. `uv run invoke release`
turns everything below this comment into the GitHub release notes for the
next tag, then empties this file back to just this comment.
-->
- Every sticker's popup has a "Download PNG" button that saves the image as `<sticker-name>.png` (same visibility rules as viewing it).
- Sticker images are friendlier to Cloudflare's cache: ETag/304, no cookies on public images, no-store 404s, and optional purging of images that stop being public (`HOMES_CDN_ZONE_ID`, `HOMES_CDN_API_TOKEN`), which allows a longer edge TTL (`HOMES_CDN_EDGE_TTL`).
