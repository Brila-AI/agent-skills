---
description: Build an embeddable reviews widget from a generated Brila site, styled to match the store it will live on.
argument-hint: "[site id or live URL]"
---

The user wants an embeddable widget (most often a **reviews widget** for Shopify/Webflow/WordPress)
built from a Brila site. Use the **brila-widget** skill.

Site — id or live URL (may be empty — if so, ask which generated site, or list their sites: the
`list_sites` MCP tool when available, else `GET /api/public/v1/sites`, matched by name/URL): $ARGUMENTS

Steps:
1. Ask for the URL of the user's own store and **visually inspect it** (open/screenshot) to read its
   palette, fonts, and component style. For a site that is not theirs, ask for the brand color and font.
2. Build the widget with the bundled script, which fetches the reviews itself and needs
   `BRILA_API_KEY` (or `--api-key-file`):
   `python3 "$CLAUDE_PLUGIN_ROOT/skills/brila-widget/scripts/build_widget.py" "<site_id>" --accent "#c0392b"`.
   On Windows use `py -3`. Don't read the review sections or the widget file.
3. Pass `--no-jsonld` unless the destination store is the same business as the Brila site.
4. Give paste instructions for the platform (Shopify: Customize → Custom Liquid). The snippet carries
   no API key and makes no calls — safe to embed anywhere; rebuild to refresh the reviews.
