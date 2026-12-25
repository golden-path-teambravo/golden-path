#!/usr/bin/env python3
"""Installs the deploy-verifier runner's tools into a shared emptyDir (TEAMBRAVO-116, 117).

  python3 install_tools.py /tools

Runs as the CronJob pods' init container, with the same pinned Python image
as the runner. Downloads kubectl and PyYAML and checks each against a pinned
SHA-256 before anything uses it; on any mismatch it exits non-zero and the
runner never starts.
  /tools/bin/kubectl   kubectl KUBECTL_VERSION for linux/amd64
  /tools/pylib         PyYAML, from requirements.txt (pip --require-hashes)
"""

import hashlib
import os
import subprocess
import sys
import urllib.request

KUBECTL_VERSION = "v1.36.8"
KUBECTL_URL = f"https://dl.k8s.io/release/{KUBECTL_VERSION}/bin/linux/amd64/kubectl"
KUBECTL_SHA256 = "ce77dd448bc306a1dee7b5913fa805b2dd1d6039340b8032b17be1b1c0c79f4d"
REQUIREMENTS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "requirements.txt")


def fetch(url, expected, dest, opener=urllib.request.urlopen):
    digest = hashlib.sha256()
    partial = dest + ".partial"
    with opener(url, timeout=60) as response, open(partial, "wb") as fh:
        while True:
            chunk = response.read(1 << 20)
            if not chunk:
                break
            digest.update(chunk)
            fh.write(chunk)
    if digest.hexdigest() != expected:
        os.remove(partial)
        raise SystemExit(f"error: {url} has SHA-256 {digest.hexdigest()}, expected {expected}")
    os.chmod(partial, 0o555)
    os.replace(partial, dest)


def main(argv, opener=urllib.request.urlopen, run=subprocess.run):
    if len(argv) != 2:
        print("usage: install_tools.py <directory>", file=sys.stderr)
        return 2
    root = argv[1]
    for sub in ("bin", "pylib", "home", "tmp"):
        os.makedirs(os.path.join(root, sub), exist_ok=True)
    fetch(KUBECTL_URL, KUBECTL_SHA256, os.path.join(root, "bin", "kubectl"), opener=opener)
    p = run([sys.executable, "-m", "pip", "install", "--quiet", "--require-hashes", "--no-deps",
             "--only-binary", ":all:", "--target", os.path.join(root, "pylib"), "-r", REQUIREMENTS])
    if p.returncode:
        print("error: pip could not install the pinned packages", file=sys.stderr)
        return 1
    print(f"installed kubectl {KUBECTL_VERSION} and the pinned Python packages")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
