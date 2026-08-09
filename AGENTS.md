# AGENTS.md — danysh (dany.sh landing page)

Guidance for AI agents working on the personal landing page.

## What this is

Personal landing page, curl-friendly like ysap.sh. Two services:

- `web` (`nginx:alpine`, container `danysh`) — static site, no build step,
  publishes `127.0.0.1:3700` only.
- `geo` (`python:3-alpine`, container `danysh-geo`, built from `./geo`) —
  stdlib-only HTTP sidecar for the geo footer line, the `/ip` /
  `/whereami` endpoints, and the visitor counter. Internal only, no
  published port.

**Public URLs (HTTPS):** `https://dany.sh`, `https://www.dany.sh`,
`https://sh.thecsdoctor.com` (mirror) — host nginx vhost
`/etc/nginx/conf.d/dany.sh.conf` proxies to `127.0.0.1:3700`.

## UA-split mechanism

Same content, two renderings. `default.conf` maps the User-Agent
(`curl|wget|httpie|powershell` → `$want_text=1`): CLI clients get the
plain-text ANSI pages (`/` → `/index.txt`, `/en/cv` → `/cv.en.txt`,
`/de/cv` → `/cv.de.txt`), browsers get the HTML pages. HTML and txt
content are kept **1:1 on purpose** — when you change one, change the other.

## Geo footer + /ip + /whereami

Every page (txt *and* HTML) ends with a footer line
`you are using <device> at <ip> from <place> to access this site`,
injected by SSI: `<!--# include virtual="/_geo" wait="yes" -->`.
`ssi on; ssi_types text/plain text/html;` is set at server level, so both
renderings expand it. `/_geo` is an `internal` location proxying to the
`geo` sidecar, passing `X-Geo-IP`/`X-Geo-UA` **headers** (never query args —
PowerShell UAs contain spaces). The sidecar resolves place via
https://ipwho.is (no key, 24 h in-mem cache, 2.5 s timeout), parses the
device from the UA (curl/Wget/HTTPie/PowerShell/Chrome/Firefox/Edge/Safari),
and centres the line to 78 cols for terminals (HTML trims + CSS-centres it
via a 4-line `<script>`). Private/unresolvable IPs → "a private network" /
"somewhere on the internet" — it must never break a page.

- `GET /ip` → just the client IP (text/plain)
- `GET /whereami` → JSON `{ip, city, region, country, latitude, longitude, place}`

## Visitor counter

Simple hit counter, lives in the `geo` sidecar (`next_visitor()`), persisted
to `/data/visitors.txt` on the `danysh_visitors` named volume (survives
restarts; the geo image pre-creates `/data` owned by `nobody` so a fresh
volume inherits the right owner — the container runs as `USER nobody`).

- Text pages: `index.txt` SSI-includes `/_visit` (internal location) right
  under the ASCII art → `hey visitor #N` (dim). Increments per text-page hit.
- Browser: `index.html` fetches the public `GET /visit` → JSON
  `{"visitors": n}` on load and shows a full-screen terminal-style splash
  ("welcome — you are visitor #N"); auto-dismisses after ~3.4 s, click/any
  key skips it. Splash markup in `index.html`, styles `.splash-*` in
  `terminal.css`. Any fetch failure silently skips the splash — decorative
  only, never breaks the page. No-JS browsers just don't see it.
- Bots/monitoring note: Uptime Kuma's UA takes the HTML path and never
  executes JS, so uptime checks don't inflate the count; curl-UA bots do
  (it's a hit counter, not unique visitors).

**Real client IP:** the host vhost sets `X-Forwarded-For`; the container
trusts it via `set_real_ip_from 192.168.0.0/20` (the `danysh_default`
docker subnet — port-publishing makes connections arrive from the gateway
`192.168.0.1`, NOT 127.0.0.1; trusting only loopback silently breaks XFF).
If the compose subnet ever changes, update `set_real_ip_from` to match
(`docker network inspect danysh_default`).

## CV pages + PDFs

- `/en/cv` + `/de/cv` — HTML CVs (`site/{en,de}/cv/index.html`, shared
  `site/assets/cv.css`), styled after the LaTeX original: serif display
  name, teal accents, ➢ bullets (inline SVG — a font glyph renders as tofu
  in headless-Chrome print), date top-right, download button top-right.
- `/en/cv.pdf` + `/de/cv.pdf` — **generated artifacts**, committed to
  `site/`. The `@media print` block in `cv.css` is the PDF look: white
  paper, no dark blocks, teal only as text, `@page` A4 with a deep bottom
  margin. Regenerate after editing the CV HTML/CSS (from the host):

  ```
  cd /tmp && uv run --with websocket-client python3 regen-cv-pdfs.py
  ```

  (script talks CDP to the openclaw-browser container at `127.0.0.1:9222`,
  `Emulation.setEmulatedMedia print` + `Page.printToPDF
  {printBackground:true, preferCSSPageSize:true}` against
  `http://127.0.0.1:3700/{en,de}/cv/`). The old
  `site/daniyal_cv_english.pdf` is still served at `/daniyal_cv_english.pdf`.

## Editing content

- Plain-text (ANSI) pages: `site/index.txt`, `site/cv.en.txt`, `site/cv.de.txt`
  — ANSI codes need **real ESC bytes** (`\x1b`); the Write tool strips them,
  so generate/overwrite these with `python3` (see git history or the
  heredocs in the 2026-07-30 session notes).
- HTML pages: `site/index.html`, `site/{en,de}/cv/index.html`
- Styles: `site/assets/terminal.css` (landing), `site/assets/cv.css` (CVs)
- Self-hosted fonts in `site/assets/fonts/` (Fraunces, Outfit, JetBrains
  Mono — no CDNs); `servers.jpg` is only the og:image.
- UA split / SSI / endpoints: `default.conf`; sidecar: `geo/geo.py`

`site/` is mounted read-only — static edits go live immediately (txt is
`no-cache`); `default.conf` changes need `docker restart danysh`; `geo/`
changes need `docker compose up -d --build`.
