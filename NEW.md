<!--
Add a bullet point per notable change as you work. `uv run invoke release`
turns everything below this comment into the GitHub release notes for the
next tag, then empties this file back to just this comment.
-->
- Generate is now **Build** (`/build`): it assembles a sticker from the parts you pick, nothing AI about it. Old `/generate` links redirect.
- Open Peeps: the face and the neck/hands are now always the same skin colour (picking a hair colour used to repaint only the face).
- Notionists: shirt prints are now drawn in the line colour or the outfit colour, whichever shows on that shirt, instead of an odd inverted colour, and prints under open jackets are shrunk to fit the shirt instead of being cut off.
- New `scripts/build_check.py` renders both sticker sets and checks them for cropping and misplaced prints, with an optional Claude review of the renders.
