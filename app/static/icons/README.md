# Regenerate PWA icons from ../../favicon.svg

```bash
magick -background white -density 384 -depth 8 app/static/favicon.svg -resize 192x192 app/static/icons/icon-192.png
magick -background white -density 384 -depth 8 app/static/favicon.svg -resize 512x512 app/static/icons/icon-512.png
magick -background white -density 384 -depth 8 app/static/favicon.svg -resize 307x307 -gravity center -extent 512x512 app/static/icons/icon-maskable-512.png
magick -background white -density 384 -depth 8 app/static/favicon.svg -resize 180x180 app/static/icons/apple-touch-icon-180.png
```

Run from the repo root. White background is required (the apple-touch-icon
must not be transparent; the favicon's `prefers-color-scheme` media query
does not apply when rasterizing, so these are the light-mode colors).
307 = 60% of 512 → 20% margin per side for the maskable safe zone.
