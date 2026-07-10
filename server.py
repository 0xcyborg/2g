import os
import socket
import mimetypes
from http.server import BaseHTTPRequestHandler
from socketserver import ThreadingTCPServer

# ------------------------------------------------------------
# Configuration
# ------------------------------------------------------------

# Folder to serve files from (lives next to this script: ./public/)
SERVE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "public")

PORT = 80

# 2G transfer math:
#   Worst-case 2G speed: ~30 kbps (GPRS floor)  = ~3.75 KB/s
#   Best-case  2G speed: ~100 kbps (EDGE)        = ~12.5 KB/s
#   Largest file on server: ~3 MB MP3
#   At 3.75 KB/s that takes ~800 seconds.
#   We use 1800 s (30 min) to be safe for big files on very slow days.
SOCKET_TIMEOUT = 1800   # seconds

# Send data in small chunks so the old phone's tiny receive buffer
# never gets overwhelmed and partial-progress is visible sooner.
CHUNK_SIZE = 4096       # 4 KB — matches typical 2G MTU well

# Extra MIME types that Python's mimetypes module may not know
EXTRA_TYPES = {
    ".mp3": "audio/mpeg",
    ".avi": "video/x-msvideo",
    ".mp4": "video/mp4",
    ".ogg": "audio/ogg",
    ".wav": "audio/wav",
    ".htm": "text/html; charset=utf-8",
    ".html": "text/html; charset=utf-8",
}


# ------------------------------------------------------------
# Handler
# ------------------------------------------------------------

class SlowConnectionHandler(BaseHTTPRequestHandler):
    # HTTP/1.0 — no persistent connections, simpler for old phones.
    # Avoids keep-alive confusion on half-duplex 2G links.
    protocol_version = "HTTP/1.0"

    # ---- socket setup ----------------------------------------
    def setup(self):
        super().setup()
        # Long timeout so the transfer survives the slow link.
        self.connection.settimeout(SOCKET_TIMEOUT)
        # Disable Nagle's algorithm: send each chunk immediately
        # rather than buffering — reduces latency on slow links.
        try:
            self.connection.setsockopt(
                socket.IPPROTO_TCP, socket.TCP_NODELAY, 1
            )
        except (OSError, AttributeError):
            pass

    # ---- MIME helper -----------------------------------------
    def _guess_type(self, path):
        ext = os.path.splitext(path)[1].lower()
        if ext in EXTRA_TYPES:
            return EXTRA_TYPES[ext]
        guessed, _ = mimetypes.guess_type(path)
        return guessed or "application/octet-stream"

    # ---- Path resolution (shared by GET and HEAD) -----------
    def _resolve_path(self, url_path):
        """Resolve a URL path to a filesystem path safely.
        Returns the resolved path, or None if it is outside SERVE_DIR
        (path traversal attempt) or does not exist as a file.
        Automatically appends index.html for directories.
        """
        rel = url_path.lstrip("/").replace("/", os.sep)
        raw = os.path.join(SERVE_DIR, rel)

        # Resolve symlinks / .. components to an absolute real path.
        # Then verify the result is still inside SERVE_DIR.
        try:
            real = os.path.realpath(raw)
            serve_real = os.path.realpath(SERVE_DIR)
        except OSError:
            return None

        if not real.startswith(serve_real + os.sep) and real != serve_real:
            return None  # Path traversal attempt

        if os.path.isdir(real):
            real = os.path.join(real, "index.html")

        if not os.path.isfile(real):
            return None

        return real

    # ---- GET -------------------------------------------------
    def do_GET(self):
        url_path = self.path.split("?")[0]
        fs_path = self._resolve_path(url_path)

        if fs_path is None:
            self._send_404()
            return

        file_size = os.path.getsize(fs_path)
        content_type = self._guess_type(fs_path)

        # --- Range support (resume / partial download) ----------
        range_header = self.headers.get("Range", "")
        # Default: serve the whole file
        start, end = 0, max(file_size - 1, 0)
        is_partial = False

        if file_size > 0 and range_header.startswith("bytes="):
            try:
                parts = range_header[6:].split("-")
                if len(parts) == 2:
                    start_str, end_str = parts[0].strip(), parts[1].strip()
                    if not start_str and not end_str:
                        # "bytes=-"  — invalid, treat as no range (200)
                        pass
                    elif not start_str:
                        # "bytes=-N" — suffix range: last N bytes
                        suffix = int(end_str)
                        start = max(file_size - suffix, 0)
                        end   = file_size - 1
                        is_partial = True
                    else:
                        # "bytes=N-" or "bytes=N-M"
                        start = int(start_str)
                        end   = int(end_str) if end_str else file_size - 1
                        end   = min(end, file_size - 1)
                        if start > end:      # invalid range → full file
                            start, end = 0, file_size - 1
                        else:
                            is_partial = True
            except (ValueError, IndexError):
                is_partial = False  # malformed → full file (200)

        send_length = end - start + 1 if file_size > 0 else 0

        # --- Send headers ---------------------------------------
        if is_partial:
            self.send_response(206)  # Partial Content
            self.send_header("Content-Range",
                             f"bytes {start}-{end}/{file_size}")
        else:
            self.send_response(200)

        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(send_length))
        # Allow clients to resume — critical on flaky 2G
        self.send_header("Accept-Ranges", "bytes")
        # No caching headers needed; old Nokia phones ignore them anyway
        self.end_headers()

        # --- Stream file in small chunks ------------------------
        try:
            with open(fs_path, "rb") as f:
                f.seek(start)
                remaining = send_length
                while remaining > 0:
                    chunk = f.read(min(CHUNK_SIZE, remaining))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    self.wfile.flush()   # push each chunk immediately
                    remaining -= len(chunk)
        except (BrokenPipeError, ConnectionResetError, TimeoutError, OSError):
            # Client dropped — perfectly normal on 2G.
            # OSError covers Windows-specific errors like WinError 10053
            # (connection aborted) and WinError 10054 (reset by peer).
            print(f"  [info] Connection lost while sending {url_path}")

    # ---- HEAD (some old browsers check this first) -----------
    def do_HEAD(self):
        url_path = self.path.split("?")[0]
        fs_path = self._resolve_path(url_path)  # reuses the safe resolver

        if fs_path is None:
            self._send_404()
            return

        self.send_response(200)
        self.send_header("Content-Type", self._guess_type(fs_path))
        self.send_header("Content-Length", str(os.path.getsize(fs_path)))
        self.send_header("Accept-Ranges", "bytes")
        self.end_headers()

    # ---- 404 helper ------------------------------------------
    def _send_404(self):
        body = b"<html><body><h1>404 Not Found</h1></body></html>"
        self.send_response(404)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    # ---- Logging ---------------------------------------------
    def log_message(self, format, *args):
        print("%s - [%s] %s" % (
            self.client_address[0],
            self.log_date_time_string(),
            format % args,
        ))


# ------------------------------------------------------------
# Server
# ------------------------------------------------------------

class RobustServer(ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads      = True
    # timeout here controls how often serve_forever()'s select() loop
    # wakes up to check for a shutdown signal — NOT per-socket timeout.
    # Per-socket timeouts are set in Handler.setup() via settimeout().
    # A short value (5 s) keeps Ctrl+C responsive.
    timeout             = 5


if __name__ == "__main__":
    if not os.path.isdir(SERVE_DIR):
        print(f"ERROR: Serve directory not found: {SERVE_DIR}")
        raise SystemExit(1)

    with RobustServer(("0.0.0.0", PORT), SlowConnectionHandler) as server:
        print(f"Serving files from : {SERVE_DIR}")
        print(f"Socket timeout     : {SOCKET_TIMEOUT}s  "
              f"(enough for a 3 MB file at 30 kbps 2G)")
        print(f"Chunk size         : {CHUNK_SIZE} bytes")
        print(f"Listening on       : http://0.0.0.0:{PORT}")
        print("Press Ctrl+C to stop.\n")
        server.serve_forever()