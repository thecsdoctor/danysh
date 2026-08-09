#!/usr/bin/env python3
"""dany.sh geo sidecar.

Public-ish jobs, all keyed off the X-Geo-IP / X-Geo-UA headers that the
nginx vhost sets (never query args — PowerShell UAs contain spaces):

  GET /_geo     (via nginx internal location) — one centred footer line:
                "you are using curl/8.5.0 at 203.0.113.7 from Berlin, Germany ..."
  GET /ip       — just the client IP, text/plain
  GET /whereami — JSON: ip, city, region, country, latitude, longitude, place
  GET /visit    — hit counter +1, JSON {"visitors": n} (browser splash)
  GET /_visit   (via nginx internal location) — hit counter +1 as a plain
                text line for the curl pages: "hey visitor #42"
  GET /health   — liveness

Geo data comes from ipwho.is (free, no key, HTTPS) and is cached in memory for
24 h. The visitor counter persists to VISITOR_FILE (default /data/visitors.txt,
a docker volume). Every failure mode degrades to a generic phrase; this service
must never break the pages that include it.
"""

import ipaddress
import json
import os
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

WIDTH = 78
TTL = 24 * 60 * 60
TIMEOUT = 2.5
_cache = {}  # ip -> (epoch, info dict)

FIELDS = "success,city,region,country,latitude,longitude"

VISITOR_FILE = os.environ.get("VISITOR_FILE", "/data/visitors.txt")
_lock = threading.Lock()


def next_visitor():
    """Increment the hit counter, return the new value. Never raises — an
    unreadable/unwritable store just keeps counting in memory for this run."""
    with _lock:
        n = 0
        try:
            with open(VISITOR_FILE) as f:
                n = int(f.read().strip() or "0")
        except Exception:
            pass
        n += 1
        try:
            with open(VISITOR_FILE, "w") as f:
                f.write("%d\n" % n)
        except Exception:
            pass
        return n


def current_visitor():
    """Read the counter WITHOUT incrementing (for read-only consumers like
    the GitHub profile SVG pipeline)."""
    try:
        with open(VISITOR_FILE) as f:
            return int(f.read().strip() or "0")
    except Exception:
        return 0


def _private_info():
    return {"city": None, "region": None, "country": None,
            "latitude": None, "longitude": None, "place": "a private network"}


def _unknown_info():
    return {"city": None, "region": None, "country": None,
            "latitude": None, "longitude": None, "place": "somewhere on the internet"}


def info_for(ip):
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return _unknown_info()
    if addr.is_private or addr.is_loopback or addr.is_link_local or addr.is_reserved:
        return _private_info()
    hit = _cache.get(ip)
    if hit and time.time() - hit[0] < TTL:
        return hit[1]
    info = _unknown_info()
    try:
        req = urllib.request.Request(
            "https://ipwho.is/%s?fields=%s" % (ip, FIELDS),
            headers={"User-Agent": "dany.sh-geo/1.0"},
        )
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            d = json.loads(r.read().decode("utf-8", "replace"))
        if d.get("success"):
            seen, parts = set(), []
            for p in (d.get("city"), d.get("region"), d.get("country")):
                if p and p not in seen:
                    seen.add(p)
                    parts.append(p)
            info = {
                "city": d.get("city"),
                "region": d.get("region"),
                "country": d.get("country"),
                "latitude": d.get("latitude"),
                "longitude": d.get("longitude"),
                "place": ", ".join(parts) if parts else "somewhere on the internet",
            }
    except Exception:
        pass
    _cache[ip] = (time.time(), info)
    return info


def _major(ua, token):
    """Extract the major version after 'token/' in a UA string."""
    i = ua.lower().find(token)
    if i < 0:
        return ""
    ver = ua[i + len(token):].split()[0].split(".")[0]
    return " " + ver if ver.isdigit() else ""


def device_for(ua):
    if not ua:
        return "an unknown device"
    first = ua.split()[0]
    low = ua.lower()
    if "curl" in low:
        return first if first.lower().startswith("curl") else "curl"
    if "wget" in low:
        return first if first.lower().startswith("wget") else "Wget"
    if "httpie" in low:
        return "HTTPie"
    if "powershell" in low:
        return "PowerShell"
    # browsers — order matters: Edge/Chromium UAs also contain "chrome",
    # Chrome UAs also contain "safari"
    if "edg" in low:
        return "Edge" + _major(ua, "edg/")
    if "firefox" in low:
        return "Firefox" + _major(ua, "firefox/")
    if "chrome" in low or "chromium" in low:
        return "Chrome" + _major(ua, "chrome/")
    if "safari" in low:
        return "Safari" + _major(ua, "version/")
    return first


def footer_line(ip, ua):
    text = "you are using %s at %s from %s to access this site" % (
        device_for(ua), ip or "an unknown ip", info_for(ip)["place"])
    if len(text) >= WIDTH:
        return text
    return " " * ((WIDTH - len(text)) // 2) + text


class Handler(BaseHTTPRequestHandler):
    def _client(self):
        ip = self.headers.get("X-Geo-IP", "") or self.client_address[0]
        ua = self.headers.get("X-Geo-UA", "")
        return ip, ua

    def _reply(self, body, ctype):
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = self.path.split("?", 1)[0].rstrip("/") or "/"
        if path == "/health":
            self._reply(b"ok\n", "text/plain; charset=utf-8")
        elif path == "/ip":
            ip, _ = self._client()
            self._reply((ip + "\n").encode(), "text/plain; charset=utf-8")
        elif path == "/whereami":
            ip, _ = self._client()
            body = dict(info_for(ip), ip=ip)
            self._reply((json.dumps(body) + "\n").encode(),
                        "application/json; charset=utf-8")
        elif path == "/visit":
            n = next_visitor()
            self._reply((json.dumps({"visitors": n}) + "\n").encode(),
                        "application/json; charset=utf-8")
        elif path == "/visitors":
            self._reply((json.dumps({"visitors": current_visitor()}) + "\n").encode(),
                        "application/json; charset=utf-8")
        elif path == "/_visit":
            n = next_visitor()
            self._reply(("hey visitor #%d\n" % n).encode(),
                        "text/plain; charset=utf-8")
        else:  # footer line for the SSI include
            ip, ua = self._client()
            self._reply((footer_line(ip, ua) + "\n").encode(),
                        "text/plain; charset=utf-8")

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", 8000), Handler).serve_forever()
