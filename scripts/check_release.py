"""Offline release check for the first-party GitHub-hosted Sports source."""
import argparse
import base64
import json
from pathlib import Path
import re
import subprocess
import tempfile
from urllib.parse import urlsplit


def check(root):
    repo = root / "sports"
    release = repo / "v1"
    envelope = json.loads((release / "package.json").read_bytes())
    payload = base64.b64decode(envelope["payload"], validate=True)
    signature = base64.b64decode(envelope["signature"], validate=True)
    if payload != (repo / "package-source.json").read_bytes():
        raise ValueError("Re-sign the package after changing package-source.json.")
    with tempfile.TemporaryDirectory() as temp:
        sig = Path(temp) / "signature.bin"
        sig.write_bytes(signature)
        subprocess.run(["openssl", "dgst", "-sha256", "-verify", str(repo / "public.pem"),
                        "-signature", str(sig)], input=payload, check=True)
    cfg = json.loads(payload)
    if cfg["id"] != "vortix.sports" or cfg["schema"] != 1 or cfg["sessionMode"] != "isolated":
        raise ValueError("Unsupported source identity or protocol.")
    domains = set(cfg["domains"])
    prefix = "/itsm77aker/gvghvghcghc/main/sports/v1/"
    groups = {
        "catalog": ("events", "id", "title", "sport", "league", "startsAtMs", "endsAtMs"),
        "playback": ("type", "url"),
        "choice": ("title", "options", "label", "url"),
    }
    aliases = cfg.get("fields", {})
    if set(aliases) - set(groups):
        raise ValueError("Unrecognized field mapping group.")
    for group, keys in groups.items():
        mapping = aliases.get(group, {})
        names = [mapping.get(key, key) for key in keys]
        if set(mapping) - set(keys) or len(set(names)) != len(names) or not all(
                re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,47}", name) for name in names):
            raise ValueError(f"Invalid {group} field mapping.")

    def field(group, key):
        return aliases.get(group, {}).get(key, key)

    def hosted(url):
        u = urlsplit(url)
        if u.scheme != "https" or u.username is not None or u.password is not None or u.fragment or u.hostname not in domains or u.port not in (None, 443):
            raise ValueError("URL outside the signed source permissions.")
        if u.hostname != "raw.githubusercontent.com":
            return None  # The deployer must test its HTTPS service separately.
        if not u.path.startswith(prefix):
            raise ValueError("Unexpected GitHub repository or directory.")
        tail = u.path[len(prefix):]
        if "%" in tail or "\\" in tail or any(x in (".", "..", "") for x in tail.split("/")):
            raise ValueError("Invalid repository path.")
        p = release / tail
        if not p.is_file():
            raise ValueError(f"Missing release file: {tail}")
        return p

    def descriptor(url, allow_choice=True):
        p = hosted(url)
        if p is None:
            return
        item = json.loads(p.read_bytes())
        kind = item[field("playback", "type")]
        if kind in ("hls", "dash", "mp4"):
            hosted(item[field("playback", "url")])
        elif kind == "choice" and allow_choice and 1 <= len(item[field("choice", "options")]) <= 12:
            for option in item[field("choice", "options")]:
                if not 1 <= len(option[field("choice", "label")]) <= 96:
                    raise ValueError("Invalid broadcast choice label.")
                descriptor(option[field("choice", "url")], False)
        else:
            raise ValueError("Unsupported or nested source choice.")

    if not cfg["playbackBaseUrl"].endswith("/"):
        raise ValueError("playbackBaseUrl must end with a slash.")
    p = hosted(cfg["catalogUrl"])
    if p:
        events = json.loads(p.read_bytes())[field("catalog", "events")]
        ids = set()
        for event in events:
            key = event[field("catalog", "id")]
            if not re.fullmatch("[A-Za-z0-9][A-Za-z0-9._-]{0,95}", key) or key in ids or not event[field("catalog", "title")].strip():
                raise ValueError("Duplicate or invalid event.")
            ids.add(key)
            descriptor(cfg["playbackBaseUrl"] + key + ".json")
        print(f"Verified {len(ids)} local catalog event(s) and all referenced repository files.")
    else:
        print("External catalog configured. Verify the deployed service separately.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path, nargs="?", default=Path(__file__).resolve().parents[1])
    check(parser.parse_args().root)
