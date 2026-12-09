"""Sign exact UTF-8 JSON bytes. Never put the private key in this repository."""
import argparse
import base64
import json
import os
from pathlib import Path
import subprocess
import tempfile


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("payload", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--key", required=True, type=Path)
    args = parser.parse_args()
    private_key = args.key.expanduser().resolve(strict=True)
    if Path(__file__).resolve().parents[1] in private_key.parents:
        parser.error("Keep the private key outside the publication directory.")
    payload = args.payload.read_bytes()
    config = json.loads(payload)
    if config.get("schema") != 1 or config.get("id") not in {"vortix.sports", "vortix.sports.server1"} or type(config.get("version")) != int or config["version"] < 1:
        parser.error("Expected a v1 Vortix Sports payload with a positive integer version.")
    sig = subprocess.run(["openssl", "dgst", "-sha256", "-sign", str(private_key)], input=payload,
                         stdout=subprocess.PIPE, check=True).stdout
    envelope = {k: base64.b64encode(v).decode("ascii") for k, v in (("payload", payload), ("signature", sig))}
    with tempfile.NamedTemporaryFile(mode="w", dir=args.output.parent, delete=False) as dest:
        json.dump(envelope, dest, indent=2)
        dest.write("\n")
    os.replace(dest.name, args.output)


if __name__ == "__main__":
    main()
