#!/usr/bin/env python3
"""dany.sh app sidecar (runs inside the single `danysh` container next to
nginx; reachable only as http://127.0.0.1:8000 from the nginx vhost).

All jobs are keyed off the X-Geo-IP / X-Geo-UA headers that the nginx vhost
sets (never query args — PowerShell UAs contain spaces):

  GET /_geo     (via nginx internal location) — centred footer lines:
                "you are using curl/8.5.0 at 203.0.113.7 from Berlin, Germany ..."
                "52.5200°N, 13.4050°E · ☀️ clear sky, 24°C, wind 12 km/h"
  GET /ip       — just the client IP, text/plain
  GET /whereami — JSON: ip, city, region, country, latitude, longitude,
                  place, weather {emoji, phrase, temp_c, wind_kmh}
  GET /visit    — hit counter +1, JSON {"visitors": n} (browser splash)
  GET /visitors — hit counter, NO increment (external consumers)
  GET /_visit   (via nginx internal location) — hit counter +1 as a plain
                text line for the curl pages: "hey visitor #42"
  GET /health   — liveness

Geo data comes from ipwho.is (free, no key, HTTPS), cached in memory for 24 h.
Weather comes from Open-Meteo (free, no key, HTTPS), cached for 30 min per
rounded coordinate. A client on a private/loopback IP (LAN, the docker
gateway when realip breaks) can't be geo-located, so we resolve OUR OWN
public IP once (ipwho.is with an empty IP) and use its geo + weather — a LAN
visitor shares the household's public egress IP anyway. The visitor counter
persists to VISITOR_FILE (default /data/visitors.txt, a docker volume).
Every failure mode degrades to a generic phrase; this service must never
break the pages that include it.
"""

import ipaddress
import json
import os
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

WIDTH = 78
GEO_TTL = 24 * 60 * 60      # ipwho.is cache
WX_TTL = 30 * 60            # open-meteo cache
SELF_TTL = 60 * 60          # our own public IP re-resolve interval
TIMEOUT = 2.5
_geo_cache = {}             # ip -> (epoch, info dict)
_wx_cache = {}              # (round(lat,1), round(lon,1)) -> (epoch, weather)
_self = {"at": 0, "info": None}  # geo of our own public IP

FIELDS = "success,ip,city,region,country,latitude,longitude"

VISITOR_FILE = os.environ.get("VISITOR_FILE", "/data/visitors.txt")
_lock = threading.Lock()

# WMO weather interpretation codes -> (day emoji, night emoji, phrase).
# Night only swaps the sun-ish codes; clouds/rain/snow look the same.
WEATHER = {
    0:  ("☀️", "🌙", "clear sky"),
    1:  ("🌤️", "🌙", "mainly clear"),
    2:  ("⛅", "☁️", "partly cloudy"),
    3:  ("☁️", "☁️", "overcast"),
    45: ("🌫️", "🌫️", "foggy"),
    48: ("🌫️", "🌫️", "icy fog"),
    51: ("🌦️", "🌦️", "light drizzle"),
    53: ("🌦️", "🌦️", "drizzle"),
    55: ("🌧️", "🌧️", "heavy drizzle"),
    56: ("🌧️", "🌧️", "freezing drizzle"),
    57: ("🌧️", "🌧️", "freezing drizzle"),
    61: ("🌦️", "🌦️", "light rain"),
    63: ("🌧️", "🌧️", "rain"),
    65: ("🌧️", "🌧️", "heavy rain"),
    66: ("🌧️", "🌧️", "freezing rain"),
    67: ("🌧️", "🌧️", "freezing rain"),
    71: ("🌨️", "🌨️", "light snow"),
    73: ("🌨️", "🌨️", "snow"),
    75: ("❄️", "❄️", "heavy snow"),
    77: ("❄️", "❄️", "snow grains"),
    80: ("🌦️", "🌦️", "light showers"),
    81: ("🌧️", "🌧️", "rain showers"),
    82: ("⛈️", "⛈️", "violent showers"),
    85: ("🌨️", "🌨️", "snow showers"),
    86: ("❄️", "❄️", "heavy snow showers"),
    95: ("⛈️", "⛈️", "thunderstorm"),
    96: ("⛈️", "⛈️", "thunderstorm with hail"),
    99: ("⛈️", "⛈️", "thunderstorm with heavy hail"),
}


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


def _fetch_json(url):
    req = urllib.request.Request(url, headers={"User-Agent": "dany.sh-geo/2.0"})
    with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


def _info_from(d, ip):
    """Normalise an ipwho.is response into our info dict."""
    city, region, country = d.get("city"), d.get("region"), d.get("country")
    # "Berlin, Land Berlin, Germany" reads badly — drop a region that just
    # restates the city
    if city and region and (city in region or region in city):
        region = None
    seen, parts = set(), []
    for p in (city, region, country):
        if p and p not in seen:
            seen.add(p)
            parts.append(p)
    return {
        "ip": ip or d.get("ip"),
        "city": city,
        "region": region,
        "country": country,
        "latitude": d.get("latitude"),
        "longitude": d.get("longitude"),
        "place": ", ".join(parts) if parts else "somewhere on the internet",
    }


def _unknown_info(ip=None):
    return {"ip": ip, "city": None, "region": None, "country": None,
            "latitude": None, "longitude": None,
            "place": "somewhere on the internet"}


def _own_info():
    """Geo of THIS server's public IP — the stand-in for clients whose IP is
    private (LAN) or otherwise unusable: they share our egress IP anyway.
    Cached for SELF_TTL; on failure we keep the last good value."""
    if _self["info"] and time.time() - _self["at"] < SELF_TTL:
        return _self["info"]
    try:
        d = _fetch_json("https://ipwho.is/?fields=%s" % FIELDS)  # empty IP = caller
        if d.get("success"):
            _self["info"] = _info_from(d, d.get("ip"))
            _self["at"] = time.time()
            return _self["info"]
    except Exception:
        pass
    # failure: keep any stale value, but retry after 60 s not SELF_TTL
    _self["at"] = time.time() - SELF_TTL + 60
    return _self["info"] or _unknown_info()


def info_for(ip):
    """Geo info for a client IP. Private/loopback/reserved clients get the
    server's own public-IP geo (see _own_info); lookup failures degrade to
    'somewhere on the internet'."""
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return _unknown_info(ip)
    if addr.is_private or addr.is_loopback or addr.is_link_local or addr.is_reserved:
        return _own_info()
    hit = _geo_cache.get(ip)
    if hit and time.time() - hit[0] < GEO_TTL:
        return hit[1]
    info = _unknown_info(ip)
    try:
        d = _fetch_json("https://ipwho.is/%s?fields=%s" % (ip, FIELDS))
        if d.get("success"):
            info = _info_from(d, ip)
            _geo_cache[ip] = (time.time(), info)
        else:
            _geo_cache[ip] = (time.time() - GEO_TTL + 600, info)  # retry in 10 min
    except Exception:
        _geo_cache[ip] = (time.time() - GEO_TTL + 600, info)
    return info


def weather_for(lat, lon):
    """Current weather at a coordinate from Open-Meteo (free, no key).
    Cached 30 min per ~11 km grid cell. Returns None on any failure."""
    if lat is None or lon is None:
        return None
    key = (round(float(lat), 1), round(float(lon), 1))
    hit = _wx_cache.get(key)
    if hit and time.time() - hit[0] < WX_TTL:
        return hit[1]
    wx = None
    try:
        d = _fetch_json(
            "https://api.open-meteo.com/v1/forecast"
            "?latitude=%s&longitude=%s&timezone=auto"
            "&current=temperature_2m,weather_code,wind_speed_10m,is_day" % key)
        cur = d.get("current") or {}
        code = cur.get("weather_code")
        if code in WEATHER:
            day, night, phrase = WEATHER[code]
            emoji = day if cur.get("is_day", 1) else night
            wx = {
                "code": code,
                "emoji": emoji,
                "phrase": phrase,
                "temp_c": cur.get("temperature_2m"),
                "wind_kmh": cur.get("wind_speed_10m"),
            }
    except Exception:
        pass
    # failures retry after 5 min, not the full WX_TTL
    _wx_cache[key] = (time.time() if wx else time.time() - WX_TTL + 300, wx)
    return wx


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


def _centre(text):
    if len(text) >= WIDTH:
        return text
    return " " * ((WIDTH - len(text)) // 2) + text


def _coords(lat, lon):
    ns = "N" if lat >= 0 else "S"
    ew = "E" if lon >= 0 else "W"
    return "%.4f°%s, %.4f°%s" % (abs(lat), ns, abs(lon), ew)


def _wx_line(wx):
    s = "%s %s" % (wx["emoji"], wx["phrase"])
    if wx.get("temp_c") is not None:
        s += ", %d°C" % round(wx["temp_c"])
    if wx.get("wind_kmh") is not None:
        s += ", wind %d km/h" % round(wx["wind_kmh"])
    return s


def footer_lines(ip, ua):
    info = info_for(ip)
    line1 = "you are using %s at %s from %s to access this site" % (
        device_for(ua), info["ip"] or ip or "an unknown ip", info["place"])
    lines = [line1]
    if info["latitude"] is not None and info["longitude"] is not None:
        parts = [_coords(info["latitude"], info["longitude"])]
        wx = weather_for(info["latitude"], info["longitude"])
        if wx:
            parts.append(_wx_line(wx))
        lines.append(" · ".join(parts))
    return [_centre(l) for l in lines]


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
            self._reply(((info_for(ip)["ip"] or ip) + "\n").encode(),
                        "text/plain; charset=utf-8")
        elif path == "/whereami":
            ip, _ = self._client()
            info = info_for(ip)
            body = dict(info)
            body["weather"] = weather_for(info["latitude"], info["longitude"])
            self._reply((json.dumps(body, ensure_ascii=False) + "\n").encode(),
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
        else:  # footer lines for the SSI include
            ip, ua = self._client()
            self._reply(("\n".join(footer_lines(ip, ua)) + "\n").encode(),
                        "text/plain; charset=utf-8")

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    # loopback only: the nginx in the same container is the sole consumer
    ThreadingHTTPServer(("127.0.0.1", 8000), Handler).serve_forever()
