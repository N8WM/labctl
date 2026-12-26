"""Install committed Labctl releases on this Proxmox host."""
import argparse
import contextlib
import fcntl
import hashlib
import urllib.request
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import bootstrap
from scripts import ownership
from bootstrap import gh_ready, GITHUB_CLI_KEYRING_DIGEST

SUPPORTS_VERBOSE = True
BASE = Path("/opt/labctl")
RELEASES = BASE / "releases"
CURRENT = BASE / "current"
PREVIOUS = BASE / "previous"
PUBLIC = Path("/usr/local/bin/labctl")
UNIT = "homelab-postboot.service"
OVERRIDE = Path("/etc/systemd/system") / (UNIT + ".d") / "50-labctl.conf"
CONTENT = b"[Service]\nExecStart=\nExecStart=/opt/labctl/current/bin/postboot --record\n"
LOCK = Path("/run/home-server-update.lock")
CONFIG = Path("/etc/labctl/inventory.toml")
HEALTH = Path("/usr/local/bin/health")
SERVICE = Path("/etc/systemd/system") / UNIT
TIMER = SERVICE.with_suffix(".timer")


def read(*argv):
    return subprocess.check_output(argv, text=True, timeout=30).strip()


def unit_state(unit):
    result = read("systemctl", "show", unit.name, "--property=ActiveState,FragmentPath,"
                  "DropInPaths,UnitFileState,Job,LoadState,Result,ActiveEnterTimestampMonotonic")
    data = dict(line.split("=", 1) for line in result.splitlines() if "=" in line)
    if (not data.get("ActiveState") or data.get("Job")
            or data.get("LoadState") not in ("loaded", "not-found")):
        raise ValueError(f"Cannot confirm {unit.name} is idle")
    return data


def require(condition, message):
    if not condition:
        raise SystemExit(message)


def release(link):
    if not link.is_symlink():
        require(not link.exists(), f"Unmanaged path {link}")
        return None
    path = link.resolve(strict=True)
    require(path.parent == RELEASES and re.fullmatch("[0-9a-f]{40}", path.name)
            and (path / "REVISION").read_text().strip() == path.name, "Invalid release pointer")
    return path


def point(link, target):
    if target is None:
        link.unlink(missing_ok=True)
        return
    with tempfile.TemporaryDirectory(dir=link.parent) as scratch:
        tmp = Path(scratch) / "link"
        tmp.symlink_to(target)
        os.replace(tmp, link)


def validate(path):
    cli = path / "bin/labctl"
    if CONFIG.is_file():
        try:
            data = json.loads(read(cli, "list", "--json"))
        except (subprocess.CalledProcessError, ValueError):
            raise SystemExit(
                "The selected version could not load the inventory or config.toml. No switch made. "
                "Check the guest settings. For rollback, restore the saved compatible "
                "inventory and matching guest scripts and sudo rules, then retry --dry-run."
            ) from None
        require(data["mode"] == "list" and data["items"], "Invalid inventory")
    else:
        # Fresh dry runs validate the seed without touching the host.
        read("/usr/bin/python3", "-IB", "-c",
             "import sys,pathlib;sys.path.insert(0,sys.argv[1]);from updater import inventory,settings;"
             "settings.limits();"
             "guests=inventory.load(pathlib.Path(sys.argv[1])/'examples/inventory.toml');"
             "sys.exit(any(g.enabled for g in guests))", path)
    require(read(cli, "version").splitlines()[0] == "Labctl " + path.name, "Revision mismatch")
    read(cli, "history", "--boots", "--json")
    read(cli, "status", "--json")
    read("/usr/bin/python3", "-IB", "-c",
         "import sys;sys.path.insert(0,sys.argv[1]);from updater import postboot,host,recovery", path)


def check_idle(target):
    require(json.loads(read(target/"bin/labctl","status","--json"))["session"] is None,
            "Finish the current session before switching")
    require(read("systemctl","show",UNIT,"-p","ActiveState","--value") == "inactive",
            "Post-boot check is busy or unavailable")


def activate(target, *, new_release=None, created=None):
    old, prev = release(CURRENT), release(PREVIOUS)
    link = CURRENT / "bin/labctl"
    require(not os.path.lexists(PUBLIC) or PUBLIC.is_symlink() and PUBLIC.readlink() == link,
            "Unmanaged labctl executable")
    existing = PUBLIC.is_symlink()
    require(not OVERRIDE.parent.is_symlink() and not OVERRIDE.is_symlink()
            and (not OVERRIDE.exists() or OVERRIDE.read_bytes() == CONTENT), "Unmanaged override")
    # Older base units need the compatibility override. A native unit stands alone.
    added = (not OVERRIDE.exists() and "/opt/labctl/current/bin/postboot --record" not in
             read("systemctl", "show", UNIT, "-p", "ExecStart", "--value"))
    check_idle(target)
    try:
        point(CURRENT, target)
        if not existing:
            point(PUBLIC, link)
        if added:
            OVERRIDE.parent.mkdir(exist_ok=True)
            with tempfile.TemporaryDirectory(dir=OVERRIDE.parent) as scratch:
                f = Path(scratch)/"override"
                f.write_bytes(CONTENT)
                f.chmod(0o644)
                os.replace(f, OVERRIDE)
            subprocess.run(["systemctl","daemon-reload"],check=True)
        require(PUBLIC.resolve() == target/"bin/labctl", "Incorrect public command")
        require("/opt/labctl/current/bin/postboot --record" in
                read("systemctl","show",UNIT,"-p","ExecStart","--value"), "Wrong postboot command")
        validate(CURRENT.resolve())
        if old != target:
            point(PREVIOUS, old)
        if created is not None and (new_release or created or added):
            ownership.record(BASE, new_release, [*created, *([OVERRIDE] if added else [])])
    except BaseException:
        point(CURRENT, old)
        point(PREVIOUS, prev)
        if not existing:
            PUBLIC.unlink(missing_ok=True)
        if added:
            OVERRIDE.unlink(missing_ok=True)
            subprocess.run(["systemctl","daemon-reload"],check=True)
        raise


def release_label(path):
    marker = path/"VERSION"
    tag = marker.read_text().strip() if marker.is_file() else ""
    return tag if bootstrap.STABLE.fullmatch(tag) else path.name[:12]


def build(stage, verified, *, verbose=False):
    directory, rev, _ = verified
    require(re.fullmatch("[0-9a-f]{40}", rev), "Invalid source revision")
    source = shutil.copytree(directory, stage/rev)
    (source/"REVISION").write_text(rev+"\n")
    with tempfile.TemporaryFile() as log:
        if subprocess.run(["./tests/run"],cwd=source,stdin=subprocess.DEVNULL,
                          stdout=log,stderr=log).returncode:
            log.seek(0)
            raise SystemExit("Validation failed.\n" + log.read().decode(errors="replace")[-1800:])
        if verbose:
            log.seek(0)
            print(" ", sum(int(s.split()[1]) for s in log if s.startswith(b"Ran ")), "tests passed")
    for item in source.iterdir():
        if item.name not in ("bin","updater","docs","LICENSE","README.md", "CONTRIBUTING.md","REVISION","systemd","examples","scripts","bootstrap.py","VERSION"):
            if item.is_dir():
                shutil.rmtree(item)
            else:
                item.unlink()
    validate(source)
    return source


def initial_files(source):
    """Plan additions only. Never claim a foreign path or replace local data."""
    missing = []
    for dest, src, mode in (
            (CONFIG, source/"examples/inventory.toml", 0o600),
            (HEALTH, source/"examples/host-health", 0o755),
            (SERVICE, source/"systemd"/SERVICE.name, 0o644),
            (TIMER, source/"systemd"/TIMER.name, 0o644)):
        require(not dest.parent.is_symlink() and not dest.is_symlink(), f"Unsafe path {dest}")
        if dest.parent.exists():
            info = dest.parent.stat()
            require(info.st_uid == os.geteuid() and not info.st_mode & 0o022,
                    f"Review writable installation directory {dest.parent}")
        if dest.exists():
            require(dest.is_file(), f"Unexpected path {dest}")
            if dest in (SERVICE, TIMER):
                require(dest.read_bytes() == src.read_bytes(), f"Review existing unit {dest}")
            info = dest.stat()
            require(info.st_uid == os.geteuid() and not info.st_mode & 0o022, f"Review permissions on {dest}")
            if dest == HEALTH:
                require(os.access(dest, os.X_OK), "Review existing host health script")
            continue
        if dest in (SERVICE, TIMER):
            require(not read("systemctl","show",dest.name,"-p","FragmentPath","--value"),
                    f"Review existing system unit {dest.name}")
        missing.append((dest, src, mode))
    return missing


@contextlib.contextmanager
def initialize(source, *, files=None):
    if files is None:
        files = initial_files(source)
    created = []
    new_units = any(dest.parent == SERVICE.parent for dest, _, _ in files)
    enabled = False
    try:
        for dest, src, mode in files:
            dest.parent.mkdir(mode=0o700 if dest == CONFIG else 0o755, parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(dir=dest.parent) as tmp:
                staged = Path(tmp)/dest.name
                staged.write_bytes(src.read_bytes())
                staged.chmod(mode)
                os.link(staged, dest)
                created.append((dest, staged.stat().st_ino))
        if new_units:
            subprocess.run(["systemctl","daemon-reload"], check=True)
        if any(dest == TIMER for dest, _ in created):
            # Enable for future boots only. Do not start the timer during installation.
            enabled = True
            subprocess.run(["systemctl","enable",TIMER.name], check=True)
        yield [path for path, _ in created if path != CONFIG]
    except BaseException:
        if enabled:
            subprocess.run(["systemctl","disable",TIMER.name], check=False)
        for dest, inode in reversed(created):
            if dest.exists() and dest.lstat().st_ino == inode:
                dest.unlink()
        if new_units:
            subprocess.run(["systemctl","daemon-reload"], check=False)
        raise


APT = Path("/etc/apt")


def gh_files(arch):
    key = APT / "keyrings/githubcli-archive-keyring.gpg"
    source = APT / "sources.list.d/github-cli.list"
    pins = APT / "preferences.d/labctl-github-cli"
    entries = {
        key: None,
        pins: b'Package: gh\nPin: origin "cli.github.com"\nPin-Priority: 500\n\n'
              b'Package: *\nPin: origin "cli.github.com"\nPin-Priority: -1\n',
        source: f"deb [arch={arch} signed-by={key}] https://cli.github.com/packages stable main\n".encode(),
    }
    for other in [APT/"sources.list", *source.parent.glob("*.list"), *source.parent.glob("*.sources")]:
        if other != source and other.is_file() and b"cli.github.com" in other.read_bytes():
            raise SystemExit(f"Review existing GitHub CLI source {other}")
    missing = {}
    for path, data in entries.items():
        for item in (path.parent, path):
            require(not item.is_symlink(), f"Unsafe path {item}")
            if item.exists():
                st = item.stat()
                require(st.st_uid == os.geteuid() and not st.st_mode & 0o022, f"Review permissions on {item}")
        if path.exists():
            require(path.is_file() and path.stat().st_mode & 4, f"Review {path}")
            actual = path.read_bytes()
            require((hashlib.sha256(actual).hexdigest() == GITHUB_CLI_KEYRING_DIGEST if data is None
                     else actual == data), f"Review existing {path}")
        else:
            missing[path] = data
    return source, missing


def setup_gh(dry_run):
    source, missing = gh_files(read("dpkg", "--print-architecture"))
    if not missing and gh_ready():
        print("GitHub CLI and APT source ready")
        return
    if dry_run:
        for path in missing:
            print("Would create", path)
        print("Would refresh GitHub CLI repository and install gh through APT")
        return
    created = []
    previous = os.umask(0o022)
    try:
        for path, data in missing.items():
            if data is None:
                url = "https://cli.github.com/packages/githubcli-archive-keyring.gpg"
                with urllib.request.urlopen(url, timeout=30) as response:
                    data = response.read(1024 * 1024)
                require(hashlib.sha256(data).hexdigest() == GITHUB_CLI_KEYRING_DIGEST,
                        "GitHub CLI keyring changed. Check upstream before proceeding.")
            path.parent.mkdir(exist_ok=True)
            with tempfile.TemporaryDirectory(dir=path.parent) as tmp:
                staged = Path(tmp)/path.name
                staged.write_bytes(data)
                staged.chmod(0o644)
                os.link(staged, path)
                created.append((path, staged.stat().st_ino))
        apt = ["/usr/bin/apt-get", "-o", f"Dir::Etc::sourcelist={source}",
               "-o", "Dir::Etc::sourceparts=-"]
        subprocess.run([*apt, "update", "--no-list-cleanup", "--error-on=any"], check=True)
        subprocess.run([*apt, "install", "--no-install-recommends", "--no-remove", "-y", "gh"], check=True)
    except BaseException:
        for path, inode in reversed(created):
            if path.exists() and path.lstat().st_ino == inode:
                path.unlink()
        raise
    finally:
        os.umask(previous)
    require(gh_ready(), "Installed GitHub CLI lacks required attestation options")


def main(argv=None, *, verified=None):
    parser = argparse.ArgumentParser()
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--rollback", action="store_true")
    mode.add_argument("--init", action="store_true", help="provision missing site files and boot units")
    parser.add_argument("--with-gh", action="store_true", help="configure GitHub's APT source and install gh")
    parser.add_argument("--dry-run", action="store_true")
    # A running v1.0.1 self-updater still has its original bootstrap loaded.
    modern = hasattr(bootstrap, "output_options")
    if modern:
        bootstrap.output_options(parser)
    else:
        parser.set_defaults(verbose=False)
    args = parser.parse_args(argv)
    if not verified and not args.rollback:
        from bootstrap import entry
        sys.exit(entry(local=True))
    if verified and args.rollback:
        parser.error("Unexpected verified release options")
    if args.with_gh and args.rollback:
        parser.error("--with-gh cannot be used with rollback")
    require(os.geteuid() == 0, "Run on Proxmox as root")
    os.umask(0o077)
    for name in ("git","tar","tmux","unshare","setpriv","systemctl","pvesh","ssh-keygen","diff"):
        require(shutil.which(name), "Missing " + name)
    if args.init:
        require(Path("/etc/pve/local").is_dir() and Path("/run/systemd/system").is_dir(),
                "Fresh installs require Proxmox VE with systemd")
    else:
        require(CONFIG.is_file(), "Missing site inventory. Use --init on a new host.")
    require(not BASE.is_symlink() and not RELEASES.is_symlink(), "Unexpected release directory link")
    with contextlib.ExitStack() as stack:
        if args.rollback:
            target = release(PREVIOUS)
            require(target, "No previous release")
            current = release(CURRENT)
            label = release_label(target)
            before = release_label(current) if current else None
            if before == label:
                before, label = current.name[:12], target.name[:12]
            bootstrap.heading(label, before)
            with bootstrap.progress("Validating rollback", "Validation passed"):
                validate(target)
            if not bootstrap.confirm("Roll back", str(target) if args.verbose else "",
                                     False, args.dry_run, verbose=args.verbose):
                sys.exit("Cancelled")
        else:
            if not args.dry_run:
                RELEASES.mkdir(parents=True, exist_ok=True)
            stage = Path(stack.enter_context(tempfile.TemporaryDirectory(
                dir="/tmp" if args.dry_run else RELEASES)))
            if modern:
                with bootstrap.progress("Validating installation", "Validation passed",
                                        verbose=args.verbose):
                    source = build(stage, verified, verbose=args.verbose)
            else:
                print("  Validating installation...", flush=True)
                source = build(stage, verified, verbose=True)
            target = RELEASES/source.name
        if args.dry_run:
            if args.init:
                for dest, _, _ in initial_files(source):
                    print("Would create", dest)
            if args.with_gh:
                setup_gh(True)
            if args.verbose:
                print("  Validated", target)
            return
        lock = stack.enter_context(LOCK.open("a"))
        fcntl.flock(lock,fcntl.LOCK_EX | fcntl.LOCK_NB)
        new_release = None
        if args.rollback:
            require(target == release(PREVIOUS), "Rollback target changed")
        else:
            require(release(CURRENT) == verified[2], "Active release changed during verification")
            if target.exists():
                require(not target.is_symlink(), "Unexpected release link")
                subprocess.run(["diff","-qr","--no-dereference",source,target],check=True)
            else:
                source.rename(target)
                new_release = target
        if args.with_gh:
            if args.init:
                initial_files(target)
            check_idle(target)
            setup_gh(False)
        created = stack.enter_context(initialize(target)) if args.init else []
        target_label = release_label(target) if modern else None
        activate(target, new_release=new_release, created=created)
        if modern:
            action = "Rolled back to" if args.rollback else "Installed" if args.init else "Updated to"
            bootstrap.success(f"{action} {target_label}")
        if args.verbose or not modern:
            print("  Active", target)


if __name__ == "__main__":
    main()
