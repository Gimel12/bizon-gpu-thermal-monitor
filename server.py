"""Serve the read-only BIZON GPU temperature dashboard."""
import argparse
from collections import deque
import gzip
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import socket
import threading
import time
from urllib.parse import urlsplit

SAMPLE_PATH = Path('/run/bizon-gpu-thermals/sample.json')
PUBLIC_DIR = Path(__file__).resolve().parent / 'public'
INTERVAL = 2
HISTORY_SECONDS = 15 * 60
STATIC = {'/': ('index.html', 'text/html; charset=utf-8'),
          '/app.js': ('app.js', 'text/javascript; charset=utf-8'),
          '/styles.css': ('styles.css', 'text/css; charset=utf-8')}


def mark_recent_slowdown(sample, previous):
    prior_cards = {}
    if previous and 0 < sample['ts'] - previous['ts'] <= 2 * INTERVAL + 1:
        prior_cards = {card['uuid']: card for card in previous['gpus'] if card['uuid'].startswith('GPU-')}
    for card in sample['gpus']:
        previous_card = prior_cards.get(card['uuid'], {})
        changes = []
        for key in ('sw_thermal_us', 'hw_thermal_us'):
            before, after = previous_card.get(key), card.get(key)
            if before is not None and after is not None and after >= before:
                changes.append(after > before)
        # A positive reading establishes an event. Two valid counters are needed to rule one out.
        card['recent_thermal'] = True if any(changes) else (False if len(changes) == 2 else None)


class Telemetry:
    def __init__(self):
        self.history = deque(maxlen=HISTORY_SECONDS // INTERVAL + 2)
        self.lock = threading.Lock()
        self.hostname = socket.gethostname()

    def collect(self):
        while True:
            try:
                data = json.loads(SAMPLE_PATH.read_bytes())
                timestamp = float(data['ts'])
                if not isinstance(data['gpus'], list):
                    raise ValueError('Expected a GPU list')
                with self.lock:
                    if not self.history or self.history[-1]['ts'] != timestamp:
                        mark_recent_slowdown(data, self.history[-1] if self.history else None)
                        self.history.append(data)
            except (OSError, ValueError, KeyError, TypeError):
                # Existing samples keep their original timestamps during outages.
                pass
            time.sleep(0.5)

    def snapshot(self):
        now = time.time()
        with self.lock:
            history = [s for s in self.history if now - s['ts'] <= HISTORY_SECONDS]
        return json.dumps({'now': now, 'hostname': self.hostname, 'interval': INTERVAL,
                           'history': history}, separators=(',', ':'), allow_nan=False).encode()


class Handler(BaseHTTPRequestHandler):
    server_version = 'BIZON Thermal Monitor'

    def setup(self):
        super().setup()
        self.connection.settimeout(10)

    def do_GET(self):
        self.respond(True)

    def do_HEAD(self):
        self.respond(False)

    def respond(self, send_body):
        path = urlsplit(self.path).path
        compressed = False
        if path == '/api/telemetry':
            body = self.server.telemetry.snapshot()
            mime = 'application/json'
            cache = 'no-store'
            if 'gzip' in self.headers.get('Accept-Encoding', '') and len(body) > 2048:
                body = gzip.compress(body, compresslevel=1)
                compressed = True
        elif path in STATIC:
            filename, mime = STATIC[path]
            try:
                body = (PUBLIC_DIR / filename).read_bytes()
            except OSError:
                self.send_error(404)
                return
            cache = 'no-cache'
        else:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header('Content-Type', mime)
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', cache)
        self.send_header('X-Content-Type-Options', 'nosniff')
        if path == '/api/telemetry':
            self.send_header('Vary', 'Accept-Encoding')
        if compressed:
            self.send_header('Content-Encoding', 'gzip')
        self.end_headers()
        if send_body:
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError, TimeoutError):
                pass

    def log_request(self, code='-', size='-'):
        # Successful polling traffic does not need a journal entry every two seconds.
        if code != 200:
            super().log_request(code, size)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--bind', required=True)
    parser.add_argument('--port', type=int, required=True)
    args = parser.parse_args()
    telemetry = Telemetry()
    with ThreadingHTTPServer((args.bind, args.port), Handler) as server:
        server.telemetry = telemetry
        threading.Thread(target=telemetry.collect, name='sample-history', daemon=True).start()
        server.serve_forever()
