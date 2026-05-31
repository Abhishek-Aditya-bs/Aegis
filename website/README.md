# AEGIS marketing site

Single-page static site, deployed to Cloudflare Pages.

- `index.html` — self-contained, Tailwind via CDN. No build step.
- `_headers` — Cloudflare-Pages-format header file (security + cache).

## Deploy

```bash
# from the repo root, with wrangler already authenticated:
npx wrangler pages deploy website --project-name aegis-controlplane-website --branch main
```

Cloudflare Pages auto-detects `_headers`. No `wrangler.toml` required for a
pure-static deploy — `npx wrangler pages deploy <dir>` is the entire interface.

## Local preview

```bash
npx wrangler pages dev website          # http://127.0.0.1:8788
# or just open the file directly:
open website/index.html
```

## Updating

The site is intentionally a single file. Edit `index.html`, run the deploy
command again — Cloudflare Pages assigns a fresh preview URL and rolls the
production alias forward atomically.
