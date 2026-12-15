<!--
Add a bullet point per notable change as you work. `uv run invoke release`
turns everything below this comment into the GitHub release notes for the
next tag, then empties this file back to just this comment.
-->
- Builder: each part's colour now only paints that part. Hair, beards, glasses and accessories
  have their own colour in both sticker sets (Notionists eyebrows follow the hair), and the line
  colour moved under the preview as one setting for the whole sticker. Before, the only control
  that recoloured hair or glasses was the line colour, which recoloured every line.
- `scripts/build_check.py` and the tests now check for colour leaks: changing one part's colour
  must not change any pixel outside that part.
