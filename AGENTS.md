# AGENTS.md — danysh (dany.sh landing page)

Guidance for AI agents working on the personal landing page.

## What this is

Personal landing page, curl-friendly like ysap.sh. **One** container
(`danysh`, built from `./Dockerfile` = nginx:alpine + python3) runs both:

- nginx — static site, no build step, UA-split, SSI; publishes
  `127.0.0.1:3700` only.
- `geo.py` — stdlib-only HTTP sidecar (forked off as `nobody` by
  `entrypoint.sh`, listens on **127.0.0.1:8000** inside the container) for
  the geo+weather footer, the `/ip` / `/whereami` endpoints, and the
  visitor counter. Loopback-only: nginx is its sole client.

(Merged 2026-08-10 — used to be two containers, `danysh` + `danysh-geo`.)

**Public URLs:** `https://dany.sh`, `https://www.dany.sh`,
`https://sh.thecsdoctor.com` (mirror) — host nginx vhosts in
`/etc/nginx/conf.d/{dany.sh,www.dany.sh,sh.thecsdoctor.com}.conf` proxy to
`127.0.0.1:3700`. **Their `:80` blocks serve the site directly** (no
http→https 301) so plain `curl dany.sh` shows the page; certbot `--nginx`
still injects its ACME challenge location into those blocks, renewal is
unaffected. (Cloudflare's `always_use_https` is OFF and Full(strict) passes
http through to origin :80 — the 301 used to come from the origin, not CF.)

## UA-split mechanism

Same content, two renderings. `default.conf` maps the User-Agent
(`curl|wget|httpie|powershell` → `$want_text=1`): CLI clients get the
plain-text ANSI pages (`/` → `/index.txt`, `/en/cv` → `/cv.en.txt`,
`/de/cv` → `/cv.de.txt`), browsers get the HTML pages. HTML and txt
content are kept **1:1 on purpose** — when you change one, change the other.

## Geo + weather footer, /ip, /whereami

Every page (txt *and* HTML) ends with two footer lines

```
you are using <device> at <ip> from <city, country> to access this site
<lat>°N, <lon>°E · <emoji> <phrase>, <t>°C, wind <w> km/h
```

injected by SSI: `<!--# include virtual="/_geo" wait="yes" -->`.
`ssi on; ssi_types text/plain text/html; ssi_silent_errors on;` at server
level — a dead sidecar drops the footer silently, never 500s a page.
`/_geo` is an `internal` location proxying to `127.0.0.1:8000`, passing
`X-Geo-IP`/`X-Geo-UA` **headers** (never query args — PowerShell UAs contain
spaces). The sidecar:

- geo: https://ipwho.is (no key, 24 h in-mem cache, 2.5 s timeout; failures
  retried after 10 min, never cached for a day).
- weather: https://api.open-meteo.com (no key, 30 min cache per ~11 km grid
  cell, `timezone=auto` so `is_day` is local). WMO weather codes map to
  (day emoji, night emoji, phrase) in the `WEATHER` dict — night swaps the
  sun-ish codes for 🌙.
- **private/loopback client IPs** (LAN visitors, or the docker gateway when
  realip breaks) can't be geo-located: the sidecar resolves the server's
  OWN public IP once an hour (`https://ipwho.is/` with an empty IP) and
  uses its geo + weather — LAN visitors share the household egress IP.
- device parsed from UA (curl/Wget/HTTPie/PowerShell/Chrome/Firefox/Edge/
  Safari); lines centred to 78 cols for terminals (HTML trims + CSS-centres).
- every failure degrades to "somewhere on the internet" / no weather line —
  it must never break a page.

- `GET /ip` → just the effective client IP (public fallback applied)
- `GET /whereami` → JSON `{ip, city, region, country, latitude, longitude,
  place, weather:{code, emoji, phrase, temp_c, wind_kmh}|null}`

## Visitor counter

Simple hit counter in `geo.py` (`next_visitor()`), persisted to
`/data/visitors.txt` on the `danysh_visitors` named volume (survives
restarts/rebuilds; the Dockerfile pre-creates `/data` owned by `nobody` so
a fresh volume inherits the right owner — the sidecar runs as `nobody`).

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
trusts loopback + RFC1918 (docker port-publishing makes connections arrive
from the docker gateway, NOT 127.0.0.1) plus the **Cloudflare edge ranges**
(https://www.cloudflare.com/ips — dany.sh/www are CF-proxied, so XFF is
`<client>, <cf-edge>`), with `real_ip_recursive on`. Without the CF ranges
you get the CF edge's city; without the docker subnet you get the gateway
IP and "a private network" for everyone
(`~/postmortems/rootcause_danysh-private-network-footer.md`). If CF
announces new ranges, add them to `default.conf`.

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
- UA split / SSI / endpoints: `default.conf`; sidecar: `geo.py`

`site/` is mounted read-only — static edits go live immediately (txt is
`no-cache`); `default.conf` changes need `docker restart danysh`;
`geo.py`/`Dockerfile`/`entrypoint.sh` changes need
`docker compose up -d --build`.
