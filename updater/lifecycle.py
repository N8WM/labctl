"""Release-level public support from the host's distro-info-data package."""
import csv
from datetime import date, datetime, timezone
from functools import lru_cache
from pathlib import Path
import re
import subprocess

ROOT = Path("/usr/share/distro-info")
FILES = {"debian": "debian.csv", "ubuntu": "ubuntu.csv"}
WINDOW = 180
TOKEN = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9._+:~-]{0,95}")
STATUSES = {"supported", "expiring", "lts_only", "expired", "unknown"}


def token(value):
    return value if isinstance(value, str) and TOKEN.fullmatch(value) else None


def command(*args):
    return subprocess.check_output(args, text=True, timeout=5, stderr=subprocess.DEVNULL).strip()


@lru_cache(maxsize=1)
def provenance():
    """Check for an available data update using local indexes, once per CLI process."""
    version, freshness = None, "unknown"
    try:
        state, raw = command("/usr/bin/dpkg-query", "-W",
                             "-f=${db:Status-Status} ${Version}", "distro-info-data").split()
        if state == "installed":
            version = token(raw)
        if version:
            info = command("/usr/bin/apt-cache", "-o", "Dir::Cache::pkgcache=",
                           "-o", "Dir::Cache::srcpkgcache=", "--no-all-versions",
                           "show", "distro-info-data")
            candidate = next((line[9:] for line in info.splitlines()
                              if line.startswith("Version: ")), None)
            if candidate == version:
                freshness = "matches_cached_candidate"
            elif token(candidate):
                command("/usr/bin/dpkg", "--compare-versions", version, "lt", candidate)
                freshness = "newer_data_available"
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    return version, freshness


@lru_cache(maxsize=len(FILES))
def releases(path):
    """One stable snapshot per distribution per invocation, including read failures."""
    try:
        with path.open(encoding="utf-8-sig", newline="") as stream:
            reader = csv.DictReader(stream, strict=True)
            headers = reader.fieldnames or []
            required = {"version", "release", "eol"}
            if path.name == FILES["debian"]:
                required.add("eol-lts")
            if not required.issubset(headers) or len(headers) != len(set(headers)):
                return ()
            return tuple(reader)
    except (OSError, ValueError, csv.Error):
        return ()


def reset_cache():
    releases.cache_clear()
    provenance.cache_clear()


def boundary(path, version, debian, today):
    versions = {version} if debian else {version, version + " LTS"}
    row, = [r for r in releases(path) if r["version"] in versions]
    released = date.fromisoformat(row["release"] or "")
    standard = date.fromisoformat(row["eol"] or "")
    if released > today or standard < released or None in row:
        raise ValueError("unreleased or invalid")
    end, phase = standard, "standard"
    if debian and today > standard:
        # No inferred LTS window when the public end date is missing.
        end = date.fromisoformat(row["eol-lts"] or "")
        if end < standard:
            raise ValueError("invalid LTS boundary")
        phase = "lts"
    days = (end - today).days
    if days < 0:
        status = "expired"
    elif days <= WINDOW:
        status = "expiring"
    else:
        status = "lts_only" if phase == "lts" else "supported"
    return dict(phase=phase, status=status, end=end.isoformat(), days_left=days)


def assess(identity, *, host=False, today=None, root=ROOT):
    today = today or datetime.now(timezone.utc).date()
    identity = identity if isinstance(identity, dict) else {}
    distro, version = token(identity.get("id")), token(identity.get("version"))
    source_version, freshness = (provenance() if distro and version else (None, "unknown"))
    result = dict(id=distro, version=version, as_of=today.isoformat(),
                  scope="base_os" if host else "guest_os", status="unknown",
                  source="distro-info-data", source_version=source_version,
                  freshness=freshness, phase=None, end=None, days_left=None)
    if not distro or not version:
        return dict(result, reason="missing_identity")
    if distro not in FILES:
        return dict(result, reason="unsupported_distribution")
    if not source_version:
        return dict(result, reason="unverified_source")
    if freshness == "newer_data_available":
        return dict(result, reason="outdated_source")
    try:
        result.update(boundary(root / FILES[distro], version, distro == "debian", today))
    except (OSError, ValueError, csv.Error):
        return dict(result, reason="no_reliable_dates")
    return result


def describe(info):
    """Render only bounded fields, including when reading archived observations."""
    if not isinstance(info, dict):
        return ""
    distro = token(info.get("id")) or "?"
    distro = {"ubuntu": "Ubuntu", "debian": "Debian"}.get(distro, distro)
    version = token(info.get("version")) or "?"
    status = token(info.get("status"))
    if status not in STATUSES:
        status = "unknown"
    phase = "LTS" if info.get("phase") == "lts" else "standard"
    end = token(info.get("end"))
    text = f"{distro} {version} {status.replace('_', ' ')}"
    if status == "unknown":
        text += " (" + (token(info.get("reason")) or "unverified").replace("_", " ") + ")"
    elif end:
        text += f" ({phase} end {end})"
        if status == "expired":
            text += ", extended coverage unverified"
    if info.get("freshness") == "unknown":
        text += ", data freshness unknown"
    if info.get("scope") == "base_os":
        text += ", base OS only (PVE unverified)"
    return text
