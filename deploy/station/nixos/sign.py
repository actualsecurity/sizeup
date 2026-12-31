"""Signs a file with the key that signs the builds (nix's own form, NAME:base64), for update.py to check: FILE.sig.

    sign.py KEYFILE FILE        needs openssl 3. Used by .github/workflows/station-builds.yml and test-updates.nix
"""

import base64
import os
import subprocess
import sys
import tempfile
from pathlib import Path

PRIVATE = bytes.fromhex("302e020100300506032b657004220420")             # what openssl wants before a key's 32 private bytes


def sign(key: Path, file: Path) -> None:
    raw = base64.b64decode(key.read_text().strip().partition(":")[2], validate=True)
    if len(raw) != 64:
        raise SystemExit("not a signing key")
    with tempfile.TemporaryDirectory() as d:
        der = Path(d) / "key"
        with open(os.open(der, os.O_WRONLY | os.O_CREAT, 0o600), "wb") as f:
            f.write(PRIVATE + raw[:32])
        subprocess.run(["openssl", "pkeyutl", "-sign", "-rawin", "-keyform", "DER", "-inkey", str(der), "-in", str(file),
                        "-out", f"{file}.sig"], check=True)


if __name__ == "__main__":
    sign(Path(sys.argv[1]), Path(sys.argv[2]))
