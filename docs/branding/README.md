# Branding assets

The banner and the logo are hand-drawn SVG. No icon font, stock illustration or
third-party icon set is embedded, so nothing here needs a separate licence.

| File | Size | Purpose |
|---|---|---|
| `banner.svg` / `banner.png` | 1280×360 | README header |
| `logo.svg` / `logo.png` | 512×512 | Square mark, repository avatar |
| `logo-256.png` | 256×256 | Small contexts |

## Palette

| Token | Hex | Used for |
|---|---|---|
| Background start | `#0B1220` | Banner and logo background |
| Background end | `#111C33` | Gradient corner |
| Border | `#1E293B` | Hairline around the banner |
| Accent (start) | `#2563EB` | Decaying bars, bottom |
| Accent (end) | `#60A5FA` | Decaying bars, top |
| Locked (start) | `#0E9F6E` | The first, frozen solve |
| Locked (end) | `#34D399` | The first, frozen solve, top |
| Text primary | `#F8FAFC` | Project name |
| Text secondary | `#CBD5E1` | Tagline |
| Text muted | `#94A3B8` | Repository URL, floor label |
| Text faint | `#64748B` | Chart caption |

## Regenerating the PNGs

The PNG files are rendered from the SVG sources with librsvg:

```bash
cd docs/branding
rsvg-convert -w 1280 -h 360 banner.svg -o banner.png
rsvg-convert -w 512  -h 512 logo.svg   -o logo.png
rsvg-convert -w 256  -h 256 logo.svg   -o logo-256.png
```

Edit the SVG, not the PNG. The text uses `DejaVu Sans`, which is the font
librsvg resolves on a stock Linux system; keep that family in the `font-family`
attribute so the rendering stays reproducible.
