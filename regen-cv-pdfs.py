#!/usr/bin/env python3
"""Regenerate site/{en,de}/cv.pdf from the live CV pages.

Talks CDP to the openclaw-browser container (headless Chrome at
127.0.0.1:9222), renders each CV page with print media and saves
Page.printToPDF output. Run from the host after editing the CV HTML/CSS:

    uv run --with websocket-client python3 regen-cv-pdfs.py
"""

import base64
import json
import os
import time
import urllib.request

import websocket

CDP = "http://127.0.0.1:9222"
SITE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "site")
PAGES = {
    "http://127.0.0.1:3700/en/cv/": os.path.join(SITE, "en", "cv.pdf"),
    "http://127.0.0.1:3700/de/cv/": os.path.join(SITE, "de", "cv.pdf"),
}


def print_pdf(url, out_path):
    req = urllib.request.Request(CDP + "/json/new?about:blank", method="PUT")
    tab = json.loads(urllib.request.urlopen(req, timeout=10).read())
    ws = websocket.create_connection(tab["webSocketDebuggerUrl"], timeout=30)
    mid = [0]

    def send(method, params=None):
        mid[0] += 1
        ws.send(json.dumps({"id": mid[0], "method": method, "params": params or {}}))
        while True:
            msg = json.loads(ws.recv())
            if msg.get("id") == mid[0]:
                return msg.get("result", {})

    try:
        send("Page.enable")
        send("Emulation.setEmulatedMedia", {"media": "print"})
        send("Page.navigate", {"url": url})
        time.sleep(4)  # fonts + layout settle
        res = send("Page.printToPDF",
                   {"printBackground": True, "preferCSSPageSize": True})
        data = base64.b64decode(res["data"])
        with open(out_path, "wb") as f:
            f.write(data)
        print("%s: %d bytes" % (out_path, len(data)))
    finally:
        ws.close()
        urllib.request.urlopen(
            urllib.request.Request(CDP + "/json/close/" + tab["id"]),
            timeout=10).read()


if __name__ == "__main__":
    for url, out in PAGES.items():
        print_pdf(url, out)
