import itertools
import json
import os
import tempfile
import unittest
from pathlib import Path
from urllib.parse import urlsplit

from app import create_app


class SportsBackendTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.schedule = self.root / "schedule.json"
        self.now = 1_800_000_000
        self.key = bytes(range(32))
        nonce = itertools.count()
        self.app = create_app("https://sports.example.org", self.schedule, self.root, self.key,
                              ttl=60, clock=lambda: self.now, nonce=lambda _: f"token{next(nonce)}")
        self.publish("Kickoff", "main.mp4")
        (self.root / "main.mp4").write_bytes(b"first-field")
        (self.root / "backup.mp4").write_bytes(b"second-field")

    def publish(self, title, asset, enabled=True):
        next_file = self.root / "next.json"
        next_file.write_text(json.dumps({"events": [{
            "id": "match", "title": title, "sport": "Football", "media": asset, "enabled": enabled
        }]}))
        next_file.replace(self.schedule)

    def request(self, path, method="GET", **env):
        target = urlsplit(path)
        state = []
        response = self.app({"PATH_INFO": target.path, "QUERY_STRING": target.query, "REQUEST_METHOD": method,
                             "HTTP_HOST": "not-the-configured-origin.example", **env},
                            lambda status, headers: state.extend((int(status.split()[0]), dict(headers))))
        try:
            body = b"".join(response)
        finally:
            if hasattr(response, "close"):
                response.close()
        return *state, body

    def resolve(self):
        code, _, body = self.request("/v1/playback/match.json")
        self.assertEqual(code, 200)
        result = json.loads(body)
        self.assertEqual(result["type"], "mp4")
        self.assertEqual(urlsplit(result["url"]).netloc, "sports.example.org")
        return result["url"]

    def test_repair_changes_catalog_and_next_resolution_without_restart(self):
        code, _, body = self.request("/v1/catalog.json")
        self.assertEqual(code, 200)
        self.assertEqual(json.loads(body)["events"], [{"id": "match", "title": "Kickoff", "sport": "Football", "league": ""}])
        original = self.resolve()
        self.assertEqual(self.request(original)[2], b"first-field")
        self.publish("New commentary", "backup.mp4")
        code, _, body = self.request("/v1/catalog.json")
        self.assertEqual(json.loads(body)["events"][0]["title"], "New commentary")
        updated = self.resolve()
        self.assertNotEqual(urlsplit(updated).path, urlsplit(original).path)
        self.assertEqual(self.request(updated)[2], b"second-field")
        self.assertNotEqual(updated, self.resolve())  # Fresh bearer URL even in the same clock second.
        self.publish("New commentary", "backup.mp4", enabled=False)
        self.assertEqual(json.loads(self.request("/v1/catalog.json")[2]), {"events": []})
        self.assertEqual(self.request("/v1/playback/match.json")[0], 404)

    def test_tampered_and_expired_links_fail(self):
        uri = self.resolve()
        self.assertEqual(self.request(uri.replace("main.mp4", "backup.mp4"))[0], 403)
        self.assertEqual(self.request(uri.replace("nonce=token0", "nonce=token9"))[0], 403)
        self.assertEqual(self.request(uri + "&sig=extra")[0], 403)
        self.now += 60
        self.assertEqual(self.request(uri)[0], 403)
        self.assertEqual(self.request(self.resolve())[0], 200)

    def test_media3_range_and_head(self):
        uri = self.resolve()
        for spec, expected, bounds in (("bytes=1-4", b"irst", "1-4"), ("bytes=-5", b"field", "6-10"),
                                        ("bytes=6-", b"field", "6-10")):
            status, headers, body = self.request(uri, HTTP_RANGE=spec)
            self.assertEqual((status, body, headers["Content-Range"]), (206, expected, f"bytes {bounds}/11"))
        status, headers, body = self.request(uri, "HEAD")
        self.assertEqual((status, headers["Content-Length"], body), (200, "11", b""))
        self.assertEqual(self.request(uri, HTTP_RANGE="bytes=80-90")[0], 416)
        self.assertEqual(self.request(uri, HTTP_RANGE="bytes=0-1,5-9")[0], 416)

    def test_unavailable_media_unknown_events_and_safe_paths(self):
        self.assertEqual(self.request("/v1/playback/no-match.json")[0], 404)
        self.assertEqual(self.request("/v1/catalog.json", "POST")[0], 405)
        self.assertEqual(self.request("/v1/media/main.mp4")[0], 403)
        uri = self.resolve()
        (self.root / "main.mp4").unlink()
        self.assertEqual(self.request(uri)[0], 404)
        os.symlink(self.root / "backup.mp4", self.root / "main.mp4")
        self.assertEqual(self.request(uri)[0], 404)
        for attack in ("../secret.mp4", "https://thirdparty.example/a.mp4"):
            self.publish("Bad config", attack)
            self.assertEqual(self.request("/v1/catalog.json")[0], 503)
        self.schedule.write_text("{")
        self.assertEqual(self.request("/v1/catalog.json")[0], 503)

    def test_invalid_deployment_settings_fail_closed(self):
        for origin in ("http://sports.example", "https://user:pwd@sports.example", "https://sports.example:8080"):
            with self.assertRaises(ValueError):
                create_app(origin, self.schedule, self.root, self.key)
        with self.assertRaises(ValueError):
            create_app("https://sports.example", self.schedule, self.root, b"tiny")


if __name__ == "__main__":
    unittest.main()
