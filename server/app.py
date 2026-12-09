"""WSGI backend for a Vortix Sports source. Requires Python 3.10 or later."""
import hashlib
import hmac
import json
import os
import re
import secrets
import stat
import time
from http import HTTPStatus
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlencode, urlsplit

EVENT_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,95}")
MEDIA = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,95}\.mp4")
HOST_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", re.ASCII)
HERE = Path(__file__).resolve().parent


def native_broadcasts(rows):
    if not isinstance(rows, list) or len(rows) > 12:
        raise ValueError("invalid broadcasts")
    broadcasts = {}
    for row in rows:
        if not isinstance(row, dict) or set(row) != {"id", "label", "type", "url"}:
            raise ValueError("invalid broadcast fields")
        ident, label, kind, url = row["id"], row["label"], row["type"], row["url"]
        if (not isinstance(ident, str) or not EVENT_ID.fullmatch(ident) or ident in broadcasts or
            not isinstance(label, str) or not 1 <= len(label.strip()) <= 96 or not label.isprintable() or
            kind not in ("hls", "dash") or not isinstance(url, str) or len(url) > 8192 or
            not url.isascii() or not url.isprintable() or " " in url or "\\" in url or "#" in url):
            raise ValueError("invalid broadcast")
        parsed = urlsplit(url)
        host = parsed.hostname or ""
        labels = host.split(".")
        path = unquote(parsed.path).lower()
        if (parsed.scheme != "https" or parsed.username is not None or parsed.password is not None or
            parsed.port not in (None, 443) or len(host) > 253 or len(labels) < 2 or
            not all(HOST_LABEL.fullmatch(part) for part in labels) or not labels[-1][0].isalpha() or
            labels[-1] in ("localhost", "local", "lan", "internal", "home", "arpa", "onion", "test", "invalid") or
            path.endswith((".html", ".htm", ".xhtml")) or {"embed", "iframe"}.intersection(path.split("/"))):
            raise ValueError("expected a public HTTPS media URL")
        broadcasts[ident] = (label.strip(), {"type": kind, "url": url})
    return broadcasts


def read_events(path):
    with path.open("rb") as file:
        data = file.read(512 * 1024 + 1)
    if len(data) > 512 * 1024:
        raise ValueError("oversized schedule")
    rows = json.loads(data)["events"]
    if not isinstance(rows, list) or len(rows) > 2048:
        raise ValueError("invalid schedule")
    result = {}
    for row in rows:
        if not isinstance(row, dict) or ("media" in row) == ("broadcasts" in row):
            raise ValueError("expected a local media file or a list of native broadcasts")
        event_id = row["id"]
        if not isinstance(event_id, str) or not EVENT_ID.fullmatch(event_id) or event_id in result:
            raise ValueError("invalid event ID")
        if "media" in row:
            media = row["media"]
            if not isinstance(media, str) or not MEDIA.fullmatch(media):
                raise ValueError("invalid local media file")
        else:
            media = native_broadcasts(row["broadcasts"])
        public = {"id": event_id}
        for key, limit in (("title", 256), ("sport", 96), ("league", 128)):
            value = row.get(key, "")
            if not isinstance(value, str) or len(value) > limit or (key == "title" and not value.strip()):
                raise ValueError("invalid event description")
            public[key] = value
        for key in ("startsAtMs", "endsAtMs"):
            if key in row:
                if type(row[key]) is not int or not 0 <= row[key] < 2**63:
                    raise ValueError("invalid event time")
                public[key] = row[key]
        if "endsAtMs" in public and public["endsAtMs"] <= public.get("startsAtMs", -1):
            raise ValueError("invalid time range")
        enabled = row.get("enabled", True)
        if type(enabled) is not bool:
            raise ValueError("invalid event enabled flag")
        result[event_id] = (public, media, enabled)
    return result


def byte_range(header, size):
    if not header:
        return 0, size
    match = re.fullmatch(r"bytes=(\d{0,19})-(\d{0,19})", header)
    if not match or size == 0 or not any(match.groups()):
        raise ValueError("invalid range")
    a, b = match.groups()
    lower = int(a) if a else max(0, size - int(b))
    upper = min(size, int(b) + 1) if a and b else size
    if not 0 <= lower < upper <= size:
        raise ValueError("unsatisfiable range")
    return lower, upper


class FileSlice:
    def __init__(self, file, start, end):
        self.file = file
        self.file.seek(start)
        self.remaining = end - start

    def __iter__(self):
        try:
            while self.remaining:
                block = self.file.read(min(65536, self.remaining))
                if not block:
                    break
                self.remaining -= len(block)
                yield block
        finally:
            self.close()

    def close(self):
        self.file.close()


def create_app(origin, schedule, media_dir, key, ttl=3600, clock=time.time, nonce=secrets.token_urlsafe):
    parsed = urlsplit(origin)
    if (parsed.scheme != "https" or parsed.username is not None or parsed.password is not None or
        not parsed.hostname or parsed.port not in (None, 443) or parsed.path not in ("", "/") or
        parsed.query or parsed.fragment):
        raise ValueError("SPORTS_ORIGIN must be a dedicated HTTPS origin on port 443")
    if len(key) < 32 or not 1 <= ttl <= 86400:
        raise ValueError("use at least 32 random key bytes and a playback TTL from 1 to 86400 seconds")
    origin = origin.rstrip("/")
    schedule, media_dir = Path(schedule), Path(media_dir)

    def signature(name, expires, token):
        message = f"v1\n{name}\n{expires}\n{token}".encode("ascii")
        return hmac.new(key, message, hashlib.sha256).hexdigest()

    def application(env, respond):
        method = env["REQUEST_METHOD"]
        path = env.get("PATH_INFO", "")
        base = [("Cache-Control", "private, no-store"), ("X-Content-Type-Options", "nosniff")]

        def result(code, body, extra=()):
            raw = json.dumps(body, separators=(",", ":")).encode("utf-8")
            respond(f"{code} {HTTPStatus(code).phrase}", [*base, *extra, ("Content-Type", "application/json"), ("Content-Length", str(len(raw)))])
            return [] if method == "HEAD" else [raw]

        if method not in ("GET", "HEAD"):
            return result(405, {"error": "method not allowed"}, [("Allow", "GET, HEAD")])

        descriptor = re.fullmatch(fr"/v1/playback/({EVENT_ID.pattern})(?:/({EVENT_ID.pattern}))?\.json", path)
        if path == "/v1/catalog.json" or descriptor:
            try:
                events = read_events(schedule)  # An atomic schedule/asset replacement takes effect on the next request.
            except (OSError, ValueError, KeyError, TypeError, RecursionError):
                return result(503, {"error": "schedule temporarily unavailable"})
            if descriptor is None:
                return result(200, {"events": [public for public, _, enabled in events.values() if enabled]})
            event = events.get(descriptor[1])
            if event is None or not event[2]:
                return result(404, {"error": "unknown event"})
            asset = event[1]
            if isinstance(asset, dict):
                if descriptor[2] is not None:
                    broadcast = asset.get(descriptor[2])
                    return result(200, broadcast[1]) if broadcast else result(404, {"error": "unknown broadcast"})
                if not asset:
                    return result(404, {"error": "no native broadcast available"})
                if len(asset) == 1:
                    return result(200, next(iter(asset.values()))[1])
                return result(200, {"type": "choice", "title": event[0]["title"].strip()[:128], "options": [
                    {"label": label, "url": f"{origin}/v1/playback/{descriptor[1]}/{ident}.json"}
                    for ident, (label, _) in asset.items()
                ]})
            if descriptor[2] is not None:
                return result(404, {"error": "unknown broadcast"})
            exp, token = str(int(clock()) + ttl), nonce(16)
            query = urlencode({"exp": exp, "nonce": token, "sig": signature(asset, exp, token)})
            return result(200, {"type": "mp4", "url": f"{origin}/v1/media/{asset}?{query}"})

        asset = path.removeprefix("/v1/media/")
        if path == asset or not MEDIA.fullmatch(asset):
            return result(404, {"error": "not found"})
        try:
            params = parse_qs(env.get("QUERY_STRING", ""), strict_parsing=True, max_num_fields=3)
            exp, token, sig = (params[k][0] for k in ("exp", "nonce", "sig"))
            valid = (re.fullmatch(r"[0-9]{1,12}", exp) and re.fullmatch(r"[A-Za-z0-9_-]{1,64}", token) and
                     re.fullmatch(r"[a-f0-9]{64}", sig) and 0 < int(exp) - int(clock()) <= ttl and
                     hmac.compare_digest(sig, signature(asset, exp, token)))
        except (KeyError, ValueError):
            valid = False
        if not valid:
            return result(403, {"error": "invalid or expired playback link"})
        try:
            # Only fixed MP4 basenames under the operator's media root; never open symlink targets.
            fd = os.open(media_dir / asset, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            file = os.fdopen(fd, "rb")
        except OSError:
            return result(404, {"error": "media unavailable"})
        info = os.fstat(file.fileno())
        if not stat.S_ISREG(info.st_mode):
            file.close()
            return result(404, {"error": "media unavailable"})
        size = info.st_size
        try:
            start, end = byte_range(env.get("HTTP_RANGE"), size)
        except ValueError:
            file.close()
            return result(416, {"error": "invalid range"}, [("Content-Range", f"bytes */{size}")])
        headers = [*base, ("Content-Type", "video/mp4"), ("Accept-Ranges", "bytes"), ("Content-Length", str(end - start))]
        partial = bool(env.get("HTTP_RANGE"))
        if partial:
            headers.append(("Content-Range", f"bytes {start}-{end - 1}/{size}"))
        respond("206 Partial Content" if partial else "200 OK", headers)
        if method == "HEAD":
            file.close()
            return []
        return FileSlice(file, start, end)

    return application


def from_env():
    return create_app(os.environ["SPORTS_ORIGIN"], os.environ.get("SPORTS_SCHEDULE", HERE / "events.json"),
                      os.environ.get("SPORTS_MEDIA_DIR", HERE.parent / "sports/v1/media"),
                      bytes.fromhex(os.environ["SPORTS_MEDIA_KEY"]), int(os.environ.get("SPORTS_LINK_TTL", "3600")))


if __name__ == "__main__":
    from wsgiref.simple_server import make_server, WSGIRequestHandler

    class QuietHandler(WSGIRequestHandler):
        def log_request(self, code="-", size="-"):
            pass  # Do not log signed media URLs.

    with make_server("127.0.0.1", int(os.environ.get("PORT", "8000")), from_env(), handler_class=QuietHandler) as server:
        server.serve_forever()
