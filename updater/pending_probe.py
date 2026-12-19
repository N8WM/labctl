"""Read-only payload sent as source. Package and VM image checks use python3-apt."""
import json
import os
import platform
import stat
import sys
from pathlib import Path

LIMIT = 24


def read_small(path, limit):
    try:
        with open(path, "rb", opener=lambda p, flags: os.open(
                p, flags | os.O_NOFOLLOW | os.O_NONBLOCK)) as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                return None
            data = stream.read(limit + 1)
            return data.decode("ascii").strip() if len(data) <= limit else None
    except (OSError, UnicodeError):
        return None


def reboot(root="/run"):
    marker = root + "/reboot-required"
    try:
        if not stat.S_ISREG(os.stat(marker, follow_symlinks=False).st_mode):
            return None, None
    except FileNotFoundError:
        return (False if os.path.isdir(root) else None), None
    except OSError:
        return None, None
    text = read_small(marker + ".pkgs", 4096)
    names = sorted(set(text.split())) if text else []
    return True, names if names and len(names) <= LIMIT else None


def collect(cache, policy, apt):
    newer, holds = [], []
    for pkg in cache.packages:
        current = pkg.current_ver
        held = pkg.selected_state == apt.SELSTATE_HOLD
        if not current and not held:
            continue
        candidate = policy.get_candidate_ver(pkg)
        name = pkg.name + ":" + pkg.architecture
        if held:
            holds.append(name)
        if current and candidate and apt.version_compare(
                candidate.ver_str, current.ver_str) > 0:
            newer.append([name, current.ver_str, candidate.ver_str, held])
    return {"count": len(newer), "newer": sorted(newer)[:LIMIT],
            "hold_count": len(holds), "holds": sorted(holds)[:LIMIT]}


def kernel_images(cache, apt, running, root=Path("/")):
    """Only trust unambiguous primary links to complete packaged images."""
    boot = root / "boot"
    links = [root / "vmlinuz", boot / "vmlinuz"]
    targets = set()
    for link in links:
        try:
            mode = link.lstat().st_mode
        except FileNotFoundError:
            continue
        if not stat.S_ISLNK(mode):
            return None
        targets.add(link.resolve(strict=True))
    if len(targets) != 1:
        return None
    image = targets.pop()
    if image.parent != boot or not image.name.startswith("vmlinuz-"):
        return None
    target = image.name.removeprefix("vmlinuz-")

    def version(release):
        for prefix in ("vmlinuz-", "initrd.img-"):
            entry = (boot / (prefix + release)).lstat()
            if not stat.S_ISREG(entry.st_mode) or not entry.st_size:
                return None
        pkg = cache["linux-image-" + release]
        if pkg.current_state == apt.CURSTATE_INSTALLED and pkg.current_ver:
            return pkg.current_ver.ver_str

    current = version(running)
    expected = current if target == running else version(target)
    if current and expected:
        return dict(target=target, current_version=current, target_version=expected)


def packages(running=None):
    import apt_pkg as apt
    apt.init()
    # Read local indexes in memory. Never update lists or write binary caches.
    for key in ("pkgcache", "srcpkgcache"):
        apt.config.set("Dir::Cache::" + key, "")
    cache = apt.Cache(None)
    data = {} if all(f.not_source for f in cache.file_list) else collect(cache, apt.DepCache(cache), apt)
    if running:
        try:
            data["images"] = kernel_images(cache, apt, running)
        except (OSError, KeyError, RuntimeError, ValueError):
            pass
    return data or None


def identity():
    try:
        fields = platform.freedesktop_os_release()
        return {"id": fields.get("ID"), "version": fields.get("VERSION_ID")}
    except (AttributeError, OSError, ValueError):
        return None


if __name__ == "__main__":
    flag, reasons = reboot()
    running = platform.release() if sys.argv[1:] == ["vm"] else None
    print(json.dumps(dict(running=running, flag=flag, reasons=reasons, os=identity(),
                          boot=read_small("/proc/sys/kernel/random/boot_id", 64))), flush=True)
    try:
        print(json.dumps(packages(running)))
    except Exception:
        # Preserve independent marker evidence on unsupported or damaged APT.
        print("null")
