"""Screenshots of the built ui for the readme: python ui/scripts/shots.py <out dir> <page>..."""
import http.server
import socketserver
import sys
import threading
from functools import partial
from pathlib import Path

from playwright.sync_api import sync_playwright

root = Path(__file__).resolve().parent.parent / "out"
out = Path(sys.argv[1])
out.mkdir(parents=True, exist_ok=True)
handler = partial(http.server.SimpleHTTPRequestHandler, directory=str(root))
socketserver.TCPServer.allow_reuse_address = True
srv = socketserver.TCPServer(("127.0.0.1", 8765), handler)
threading.Thread(target=srv.serve_forever, daemon=True).start()
with sync_playwright() as p:
    b = p.chromium.launch(executable_path="/usr/bin/google-chrome", args=["--no-sandbox"])
    page = b.new_page(viewport={"width": 1280, "height": 900}, device_scale_factor=2)
    for spec in sys.argv[2:]:
        name, _, path = spec.partition("=")
        page.goto(f"http://127.0.0.1:8765{path}")
        page.wait_for_load_state("networkidle")
        page.screenshot(path=str(out / f"{name}.png"), full_page=True)
        print("wrote", out / f"{name}.png")
    b.close()
srv.shutdown()
