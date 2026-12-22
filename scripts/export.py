#!/usr/bin/python3 -IB
"""Export a reviewed working revision without refs, history or site configuration."""
import argparse
import gzip
import hashlib
import sys
import os
from pathlib import Path
import subprocess
import tarfile
import tempfile

ROOT = Path(__file__).resolve().parents[1]
PATHS = (".gitignore", "LICENSE", "README.md", "CONTRIBUTING.md", "install.sh", "bootstrap.py", "bin", "docs", "examples",
         "scripts", "systemd", "tests", "updater")

GITHUB_FILES = (".github/pull_request_template.md", ".github/release.yml",
                ".github/workflows/ci.yml",
                ".github/workflows/release.yml", ".github/workflows/release-prep.yml")


def export(dest, package=None):
    def git(*args):
        return subprocess.check_output(["git", *args], cwd=ROOT, text=True).strip()
    if git("status", "--porcelain"):
        raise SystemExit("Review and commit local changes first")
    tree = git("rev-parse", "HEAD^{tree}")
    paths = list(PATHS)
    if package is None:
        paths.extend(GITHUB_FILES)
    elif package != "snapshot":
        sys.path.insert(0, str(ROOT))
        from bootstrap import version
        try:
            version(package)
        except ValueError as exc:
            raise SystemExit(str(exc)) from exc
        if git("show", tree + ":VERSION") != package:
            raise SystemExit("Release tag must match committed VERSION")
    if package not in (None, "snapshot") or (ROOT/"VERSION").is_file():
        paths.append("VERSION")
    with tempfile.TemporaryDirectory(dir=dest.parent) as tmp:
        archive = Path(tmp)/"source.tar"
        prefix = f"labctl-{package}/" if package else ""
        git("-c", "tar.umask=0022", "archive", "--format=tar", "--mtime=2000-01-01T00:00:00Z",
            "--prefix=" + prefix, "-o", str(archive), tree, "--", *paths)
        with tarfile.open(archive) as tar:
            for item in tar:
                name = Path(item.name)
                if not package and (name.as_posix() in GITHUB_FILES and item.isfile()
                                    or name.as_posix() in (".github", ".github/workflows") and item.isdir()):
                    continue
                if (not (item.isdir() or item.isfile()) or name.is_absolute() or ".." in name.parts
                        or any(p.startswith(".") and p != ".gitignore" for p in name.parts)
                        or name.suffix in {".pem", ".key", ".log", ".bundle", ".tar", ".env"}):
                    raise SystemExit(f"Review unexpected entry {name}")
            if package:
                if not tar.getmember(prefix + "updater/footprint.toml").isfile():
                    raise SystemExit("Missing guest footprint")
                for required in ("install.sh", "tests/run", "bin/labctl", "bin/monitor", "bootstrap.py"):
                    item = tar.getmember(prefix + required)
                    if not item.isfile() or not item.mode & 0o111:
                        raise SystemExit(f"Missing executable {required}")
        if package:
            compressed = archive.with_suffix(".tar.gz")
            with compressed.open("wb") as raw, gzip.GzipFile(
                    filename="", mode="wb", fileobj=raw, mtime=0) as out:
                out.write(archive.read_bytes())
            archive = compressed
        archive.chmod(0o600)
        os.link(archive, dest)
        print(hashlib.sha256(archive.read_bytes()).hexdigest(), dest)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path, help="new tar file outside the checkout")
    parser.add_argument("--package", metavar="TAG", help="build a release tar.gz or use snapshot for CI")
    args = parser.parse_args()
    dest = args.destination.absolute()
    if dest.resolve().is_relative_to(ROOT) or os.path.lexists(dest):
        parser.error("Choose an unused destination outside the checkout")
    export(dest, args.package)
