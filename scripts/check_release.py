"""Offline release check for the first-party GitHub-hosted Sports source."""
import argparse
import base64
import json
from pathlib import Path
import re
import subprocess
import tempfile
from urllib.parse import urlsplit
from zipfile import ZipFile


SHARED_DELIVERY_PARENTS = set("""
amazonaws.com cloudfront.net azure.com azureedge.net azurefd.net azurewebsites.net windows.net google.com
googleapis.com googleusercontent.com gvt1.com gvt2.com firebaseio.com github.com githubusercontent.com github.io
cloudflare.com cloudflare.net workers.dev pages.dev fastly.net fastlylb.net akamai.net akamaihd.net
akamaized.net akamaiedge.net edgekey.net edgesuite.net b-cdn.net netlify.app vercel.app herokuapp.com
appspot.com blogspot.com digitaloceanspaces.com cloudflarestorage.com example.com example.net example.org
""".split())
LOCAL_SUFFIXES = set("localhost local lan internal home arpa onion test invalid example".split())


def check_delivery_zone(grouped, domains, catalog_host):
    if "deliveryZone" not in grouped:
        return
    zone = grouped["deliveryZone"]
    label = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
    if not isinstance(zone, str) or not re.fullmatch(label + r"\.[a-z](?:[a-z0-9-]{0,61}[a-z0-9])?", zone):
        raise ValueError("A delivery zone must be a lowercase two-label DNS name.")
    tld = zone.split(".")[1]
    if tld in LOCAL_SUFFIXES or zone in SHARED_DELIVERY_PARENTS:
        raise ValueError("Shared or reserved domains cannot be delivery zones.")
    anchors = domains - set(grouped["embedHosts"]) - {catalog_host}
    if not any(re.fullmatch(label + r"\." + re.escape(zone), host) for host in anchors):
        raise ValueError("A delivery zone needs an independent permitted media host.")
    # The Android build JDK ships ICANN and private suffix rules together, grouped by TLD.
    properties = subprocess.run(["java", "-XshowSettings:properties", "-version"], check=True,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True).stdout
    java_home = Path(re.search(r"^\s*java\.home = (.+)$", properties, re.M).group(1))
    with ZipFile(java_home / "lib/security/public_suffix_list.dat") as psl:
        rules = {line[1:].decode() for line in psl.read(tld).splitlines()} if tld in psl.namelist() else set()
    if ("!" + zone) not in rules and (zone in rules or ("*." + tld) in rules):
        raise ValueError("A delivery zone must be registrable under the public suffix list.")


def check(root, *, server1=False, native=False):
    repo = root / "sports"
    release = repo / "v1"
    stem = "server1-native" if native else "server1" if server1 else "package"
    source = repo / (stem + "-source.json")
    envelope = json.loads((release / (stem + ".json")).read_bytes())
    payload = base64.b64decode(envelope["payload"], validate=True)
    signature = base64.b64decode(envelope["signature"], validate=True)
    if payload != source.read_bytes():
        raise ValueError(f"Re-sign the package after changing {source.name}.")
    with tempfile.TemporaryDirectory() as temp:
        sig = Path(temp) / "signature.bin"
        sig.write_bytes(signature)
        subprocess.run(["openssl", "dgst", "-sha256", "-verify", str(repo / "public.pem"),
                        "-signature", str(sig)], input=payload, check=True)
    cfg = json.loads(payload)
    expected_id = "vortix.sports.server1" if native or server1 else "vortix.sports"
    if cfg["id"] != expected_id or cfg["schema"] != 1 or type(cfg["version"]) is not int or cfg["version"] < 1 or cfg["sessionMode"] != "isolated":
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
        if kind in (("hls", "dash") if native else ("hls", "dash", "mp4")):
            hosted(item[field("playback", "url")])
        elif kind == "choice" and allow_choice and 1 <= len(item[field("choice", "options")]) <= 12:
            for option in item[field("choice", "options")]:
                if not 1 <= len(option[field("choice", "label")]) <= 96:
                    raise ValueError("Invalid broadcast choice label.")
                descriptor(option[field("choice", "url")], False)
        else:
            raise ValueError("Unsupported or nested source choice.")

    base = urlsplit(cfg["playbackBaseUrl"])
    if (base.scheme != "https" or base.username is not None or base.password is not None or
        base.hostname not in domains or base.port not in (None, 443) or base.query or base.fragment or
        not base.path.endswith("/")):
        raise ValueError("playbackBaseUrl must end with a slash.")
    p = hosted(cfg["catalogUrl"])
    if native:
        required = {"schema", "id", "version", "name", "domains", "catalogUrl", "playbackBaseUrl", "sessionMode", "playbackMode"}
        if cfg.get("playbackMode") != "native" or set(cfg) - {"groupedCatalog", "fields", "updateUrl"} != required:
            raise ValueError("Invalid native player configuration.")
        if "updateUrl" in cfg:
            if not isinstance(cfg["updateUrl"], str) or "?" in cfg["updateUrl"]:
                raise ValueError("Registry updates require a public URL without query parameters.")
            hosted(cfg["updateUrl"])
        if base.hostname == "raw.githubusercontent.com":
            tail = base.path.removeprefix(prefix).rstrip("/")
            if not base.path.startswith(prefix) or not re.fullmatch(r"[A-Za-z0-9_-]+(?:/[A-Za-z0-9_-]+)*", tail):
                raise ValueError("Invalid GitHub playback directory.")
            for item in sorted((release / tail).glob("*.json")):
                if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,95}", item.stem):
                    raise ValueError("Invalid event ID.")
                descriptor(cfg["playbackBaseUrl"] + item.name)
        if "groupedCatalog" in cfg:
            grouped = cfg["groupedCatalog"]
            keys = "groups groupName entries id fallbackId title league startsAt endsAt alwaysLive".split()
            if set(grouped) - {"broadcasts"} != set(keys) or not all(isinstance(grouped[k], str) and
                    re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,47}", grouped[k]) for k in keys):
                raise ValueError("Invalid native catalog fields.")
            if "broadcasts" in grouped:
                b = grouped["broadcasts"]
                if (not isinstance(b, dict) or set(b) - {"type"} != {"url", "alternates", "label", "fallbackLabel", "locale"}
                    or not all(isinstance(v, str) and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,47}", v) for v in b.values())
                    or len(set(b.values())) != len(b) or b["url"].lower() in {"iframe", "embed"}):
                    raise ValueError("Invalid native broadcast fields.")
            print("Verified Server 1 native package and available playback descriptors.")
            return
    if server1:
        grouped = cfg["groupedCatalog"]
        fields = set("groups groupName entries id fallbackId title league startsAt endsAt alwaysLive alternates embed label fallbackLabel locale".split())
        if set(grouped) - {"deliveryZone"} != fields | {"embedHosts"} or not all(
                isinstance(grouped[k], str) and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,47}", grouped[k]) for k in fields):
            raise ValueError("Invalid grouped catalog fields.")
        hosts = grouped["embedHosts"]
        if not isinstance(hosts, list) or not hosts or not set(hosts) <= domains:
            raise ValueError("Player host outside the signed source permissions.")
        check_delivery_zone(grouped, domains, urlsplit(cfg["catalogUrl"]).hostname)
        print("Verified Server 1 signed catalog configuration and player hosts.")
        return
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
    root = parser.parse_args().root
    check(root)
    check(root, server1=True)
    check(root, native=True)
