#!/usr/bin/python3 -IB
"""Install a published Labctl release on Proxmox VE."""
import argparse
from contextlib import contextmanager
import hashlib
import importlib.util
import shutil
import sys
from http.client import HTTPException
import json
import os
from pathlib import Path
import re
import subprocess
import tarfile
import tempfile
import urllib.request
import zlib
from urllib.parse import urlsplit

UPSTREAM = "N8WM/labctl"
CURRENT = Path("/opt/labctl/current")
STABLE = re.compile(r"v(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)")


def version(tag):
    match = STABLE.fullmatch(tag)
    if not match or len(tag) > 64:
        raise ValueError("Expected a stable vMAJOR.MINOR.PATCH tag")
    return tuple(map(int, match.groups()))


def validate_repo(repo):
    if not re.fullmatch(r"[A-Za-z0-9_-]+/[A-Za-z0-9_-][A-Za-z0-9_.-]*", repo):
        raise ValueError("Expected a GitHub OWNER/REPO")


def output_options(parser):
    parser.add_argument("-v", "--verbose", action="store_true",
                        help="show verification details, paths and test counts")


def options(parser):
    output_options(parser)
    parser.add_argument("--repo", default=UPSTREAM, metavar="OWNER/REPO")
    parser.add_argument("--tag", help="stable vMAJOR.MINOR.PATCH (default: latest stable)")
    parser.add_argument("--dry-run", action="store_true", help="validate without switching")


# Published SHA-256 of the public GitHub CLI APT signing keyring.
GITHUB_CLI_KEYRING_DIGEST = "6084d5d7bd8e288441e0e94fc6275570895da18e6751f70f057485dc2d1a811b"


def gh_ready():
    if not Path("/usr/bin/gh").is_file():
        return False
    help_text = subprocess.run(["/usr/bin/gh", "attestation", "verify", "--help"],
                               text=True, capture_output=True, timeout=15, check=False,
                               env=environment("/nonexistent")).stdout
    return all(flag in help_text for flag in ("--bundle", "--signer-workflow", "--source-ref",
                                              "--source-digest", "--deny-self-hosted-runners"))


MIB = 1024 * 1024


class ReleaseRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        url = urlsplit(newurl)
        if url.scheme != "https" or url.netloc not in (
                "github.com", "release-assets.githubusercontent.com", "objects.githubusercontent.com"):
            raise ValueError("Unexpected release download redirect")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def fetch(url, limit):
    with urllib.request.build_opener(ReleaseRedirect()).open(url, timeout=30) as response:
        try:
            data = response.read(limit + 1)
        except HTTPException as exc:
            raise ValueError("Incomplete GitHub download") from exc
        size = response.headers.get("Content-Length")
        if not data or len(data) > limit or (size and len(data) != int(size)):
            raise ValueError("Invalid or incomplete release download")
        return data


def release_tag(repo, requested):
    if requested is not None:
        version(requested)
    endpoint = "latest" if requested is None else "tags/" + requested
    info = json.loads(fetch(f"https://api.github.com/repos/{repo}/releases/{endpoint}", 2*MIB))
    if (not isinstance(info, dict) or info.get("draft") is not False
            or info.get("prerelease") is not False or not info.get("published_at")
            or not isinstance(info.get("tag_name"), str)):
        raise ValueError("Expected a published stable GitHub release")
    tag = info["tag_name"]
    version(tag)
    if requested is not None and requested != tag:
        raise ValueError("Unexpected release tag")
    return tag


def revision(repo, tag, env):
    ref = "refs/tags/" + tag
    peeled = ref + "^{}"
    output = subprocess.check_output(
        ["/usr/bin/git", "ls-remote", "--exit-code", "https://github.com/" + repo + ".git",
         ref, peeled], text=True, env=env, timeout=60, stdin=subprocess.DEVNULL)
    refs = {name: oid for oid, name in (line.split() for line in output.splitlines())}
    commit = refs.get(peeled, refs.get(ref, ""))
    if ref not in refs or not re.fullmatch("[0-9a-f]{40}", commit):
        raise ValueError("Cannot resolve release tag")
    return commit


def verify(archive, bundle, repo, tag, commit, env, gh, *, verbose=False):
    command = [
        gh, "attestation", "verify", str(archive), "--bundle", str(bundle),
        "--repo", repo, "--signer-workflow", repo + "/.github/workflows/release.yml",
        "--source-ref", "refs/tags/" + tag, "--source-digest", commit,
        "--deny-self-hosted-runners", "--predicate-type", "https://slsa.dev/provenance/v1",
    ]
    try:
        subprocess.run(command, check=True, env=env, timeout=120,
                       stdin=subprocess.DEVNULL, capture_output=not verbose)
    except subprocess.CalledProcessError as exc:
        detail = exc.stderr or exc.stdout or b""
        message = detail[-2000:].decode(errors="replace").strip()
        raise ValueError("Release verification failed" + ("\n" + message if message else "")) from exc
    except subprocess.TimeoutExpired as exc:
        raise ValueError("Release verification timed out") from exc


def unpack(archive, tag):
    prefix = "labctl-" + (tag or "local")
    destination = archive.parent / "unpacked"
    destination.mkdir(mode=0o700)
    seen = set()
    total = 0
    try:
        with tarfile.open(archive, "r:gz") as tar:
            for item in tar:
                parts = item.name.split("/")
                total += item.size
                if (parts[0] != prefix or any(p in ("", ".", "..") for p in parts)
                        or not (item.isfile() or item.isdir()) or item.name in seen
                        or len(seen) >= 4096 or item.size < 0 or total > 64*MIB):
                    raise ValueError("Unsafe or oversized release entry")
                seen.add(item.name)
                tar.extract(item, destination, filter="data")
    except (tarfile.TarError, EOFError, zlib.error) as exc:
        raise ValueError("Invalid release archive") from exc
    source = destination / prefix
    if tag and (source / "VERSION").read_text().strip() != tag:
        raise ValueError("Archive VERSION does not match release tag")
    return source



def checked(data, expected):
    if hashlib.sha256(data).hexdigest() != expected:
        raise ValueError("Download checksum mismatch")
    return data


def temporary_gh(work, env):
    """Use GitHub's signed Debian index without touching APT state."""
    base = "https://cli.github.com/packages/"
    dist = base + "dists/stable/"
    key = work / "keyring.gpg"
    key.write_bytes(checked(fetch(base + "githubcli-archive-keyring.gpg", MIB),
                            GITHUB_CLI_KEYRING_DIGEST))
    signed = work / "InRelease"
    signed.write_bytes(fetch(dist + signed.name, MIB))
    release = work / "Release"
    if Path("/usr/bin/sqv").is_file():
        command = ["/usr/bin/sqv", "--keyring", key, "--cleartext", "--output", release, signed]
    elif Path("/usr/bin/gpgv").is_file():
        command = ["/usr/bin/gpgv", "--keyring", key, "--output", release, signed]
    else:
        raise ValueError("Install sqv or gpgv to authenticate the temporary GitHub CLI")
    subprocess.run(command, check=True, timeout=30, env=env, stdout=subprocess.DEVNULL)
    arch = subprocess.check_output(["/usr/bin/dpkg", "--print-architecture"],
                                   env=env, text=True, timeout=10).strip()
    path = f"main/binary-{arch}/Packages"
    match = re.search(r"^ ([a-f0-9]{64}) +\d+ " + re.escape(path) + "$",
                      release.read_text(), re.M)
    if not match:
        raise ValueError("Missing signed GitHub CLI index for " + arch)
    index = checked(fetch(dist + path, 4*MIB), match[1]).decode()
    for entry in index.split("\n\n"):
        fields = dict(line.split(": ", 1) for line in entry.splitlines()
                      if ": " in line and not line.startswith(" "))
        if fields.get("Package") != "gh" or fields.get("Architecture") != arch:
            continue
        filename = fields.get("Filename", "")
        if not re.fullmatch(r"pool/[a-zA-Z0-9./_+~-]+\.deb", filename) or ".." in filename:
            raise ValueError("Unexpected GitHub CLI package path")
        deb = work / "gh.deb"
        deb.write_bytes(checked(fetch(base + filename, 64*MIB), fields.get("SHA256")))
        subprocess.run(["/usr/bin/dpkg-deb", "-x", deb, work/"tools"],
                       check=True, timeout=60, env=env)
        return str(work/"tools/usr/bin/gh")
    raise ValueError("No GitHub CLI package for " + arch)


def environment(work):
    return dict(PATH="/usr/sbin:/usr/bin:/sbin:/bin", HOME=str(work), LC_ALL="C.UTF-8",
                GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL="/dev/null",
                GIT_TERMINAL_PROMPT="0", GIT_ALLOW_PROTOCOL="https",
                GH_NO_UPDATE_NOTIFIER="1", GH_PROMPT_DISABLED="1")


def preflight():
    if sys.version_info < (3, 11) or not hasattr(tarfile, "data_filter"):
        raise ValueError("Use a patched system Python 3.11 or newer with tarfile.data_filter")
    if not Path("/usr/bin/pvesh").is_file() or not Path("/run/systemd/system").is_dir():
        raise ValueError("Run Labctl setup on a Proxmox VE host")
    missing = [tool for tool in ("git", "tar", "tmux", "diff", "setpriv", "unshare",
                                 "systemctl", "ssh-keygen", "dpkg", "dpkg-deb")
               if not shutil.which(tool, path="/usr/sbin:/usr/bin:/sbin:/bin")]
    if missing:
        raise ValueError("Missing prerequisites: " + ", ".join(missing))


def previous_release(tag, commit):
    previous = CURRENT.resolve(strict=True) if CURRENT.is_symlink() else None
    installed = None
    if previous and tag and (previous/"VERSION").is_file():
        installed = (previous/"VERSION").read_text().strip()
        if version(tag) < version(installed):
            raise ValueError("Refusing downgrade. Use local rollback.")
        if installed == tag and previous.name != commit:
            raise ValueError("Installed release tag now points to a different commit")
    return previous, installed


def styled(text, code):
    # The curl bootstrap must work before any Labctl modules are available.
    if (sys.stdout.isatty() and os.environ.get("TERM", "") not in ("", "dumb")
            and not os.environ.get("NO_COLOR")):
        return f"\033[{code}m{text}\033[0m"
    return text


@contextmanager
def progress(message, done=None, *, verbose=False):
    live = not verbose and sys.stdout.isatty() and os.environ.get("TERM", "") not in ("", "dumb")
    if live or verbose or not done:
        print(f"  {message}...", end="" if live else "\n", flush=True)
    try:
        yield
    finally:
        if live:
            print("\r\033[2K", end="", flush=True)
    if done:
        success(done)


def success(message):
    mark = styled("✓", "32") if sys.stdout.isatty() else "OK"
    print(f"  {mark} {message}", flush=True)


def heading(target, previous=None):
    transition = f"{previous} → {target}" if previous and previous != target else target
    print("  Labctl  " + styled(transition, "1"), flush=True)


def confirm(action, label, with_gh, dry_run, *, verbose=False):
    if label:
        print(f"  Source       {label}")
    if verbose:
        print("  Destination  /opt/labctl")
    if action == "Install":
        print("  Setup        Add missing inventory, host health check and startup units")
    if with_gh:
        print("  Dependency   Configure GitHub CLI APT source and install gh if needed")
    if dry_run:
        print("  Dry run      No activation or package changes", flush=True)
        return True
    if os.geteuid():
        if not os.access("/usr/bin/sudo", os.X_OK):
            raise ValueError("sudo is unavailable. Run the reviewed installer from a root shell.")
        print("  Access       sudo for system changes")
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        raise ValueError("Use an interactive terminal to confirm, or pass --dry-run")
    try:
        return input(f"\n  {action} Labctl? [y/N] ").strip().lower() in ("y", "yes")
    except EOFError:
        return False


def stage(source, commit, previous, flags):
    # Only the authenticated archive (or an explicitly trusted local commit)
    # supplies installer code. All paths here belong to the privileged worker.
    spec = importlib.util.spec_from_file_location("labctl_install", source/"scripts/install.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    # A current curl bootstrap can install an older published package.
    if "--verbose" in flags and not getattr(module, "SUPPORTS_VERBOSE", False):
        flags = [flag for flag in flags if flag != "--verbose"]
    module.main(flags, verified=(source, commit, previous))


def authenticate(work, env, repo, tag, commit, archive, bundle, *, verbose=False):
    gh = "/usr/bin/gh" if gh_ready() else temporary_gh(work, env)
    verify(archive, bundle, repo, tag, commit, env, gh, verbose=verbose)
    if revision(repo, tag, env) != commit:
        raise ValueError("Release tag moved during verification")


# Pass a snapshot of the reviewed bootstrap, never a writable script path.
# sudo uses its controlling terminal for authentication. stdin is data only.
LOADER = """import sys, hashlib
code = sys.stdin.buffer.read(int(sys.argv[1]))
if hashlib.sha256(code).hexdigest() != sys.argv[2]:
    sys.exit("Installer handoff changed")
ns = {"__name__": "labctl_handoff"}
exec(compile(code, "<reviewed bootstrap>", "exec"), ns)
sys.exit(ns["receive"](sys.stdin.buffer, sys.argv[3]))
"""


def elevate(code, plan, data, proof):
    command = ["/usr/bin/sudo", "--", "/usr/bin/python3", "-IB", "-c", LOADER,
               str(len(code)), hashlib.sha256(code).hexdigest(), json.dumps(plan)]
    return subprocess.run(command, input=code + data + proof, cwd="/").returncode


def receive(stream, description):
    if os.geteuid():
        raise SystemExit("Administrator access required")
    os.umask(0o077)
    plan = json.loads(description)
    try:
        with tempfile.TemporaryDirectory(dir="/tmp", prefix="labctl-admin-") as tmp:
            work = Path(tmp)
            os.environ.clear()
            os.environ.update(environment(work))
            preflight()
            if not 0 < plan["size"] <= 16*MIB:
                raise ValueError("Invalid archive size")
            data = stream.read(plan["size"])
            proof = stream.read(2*MIB + 1)
            if len(proof) > 2*MIB:
                raise ValueError("Oversized release evidence")
            checked(data, plan["sha256"])
            checked(proof, plan["proof"])
            tag, commit = plan["tag"], plan["commit"]
            if tag is not None:
                validate_repo(plan["repo"])
                version(tag)
            previous, _ = previous_release(tag, commit)
            archive, bundle = files(work, tag, data, proof)
            if tag:
                repo = plan["repo"]
                if release_tag(repo, tag) != tag:
                    raise ValueError("Release changed during installation")
                verbose = "--verbose" in plan["flags"]
                with progress("Rechecking release as root", verbose=verbose):
                    authenticate(work, environment(work), repo, tag, commit, archive, bundle,
                                 verbose=verbose)
            stage(unpack(archive, tag), commit, previous, plan["flags"])
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        raise SystemExit(f"Labctl installation failed: {exc}") from exc
    return 0


def files(work, tag, data, proof):
    archive = work / f"labctl-{tag or 'local'}.tar.gz"
    bundle = work / (archive.name + ".json")
    archive.write_bytes(data)
    bundle.write_bytes(proof)
    return archive, bundle


def update(args, *, initial=False, local=False):
    preflight()
    user = os.geteuid() != 0
    code = Path(__file__).read_bytes() if user else None
    flags = ["--init"] if initial else []
    verbose = getattr(args, "verbose", False)
    if verbose:
        flags.append("--verbose")
    if args.dry_run:
        flags.append("--dry-run")
    with tempfile.TemporaryDirectory(dir="/tmp", prefix="labctl-release-") as tmp:
        work = Path(tmp)
        env = environment(work)
        if local:
            if subprocess.check_output(["git", "status", "--porcelain"]):
                raise ValueError("Commit or set aside local changes first")
            commit = subprocess.check_output(["git", "rev-parse", "--verify", "HEAD"], text=True).strip()
            data = subprocess.check_output(["git", "archive", "--format=tar.gz",
                                            "--prefix=labctl-local/", commit])
            repo, tag, proof = None, None, b""
            with_gh = args.with_gh
            label = "Local commit " + (commit if verbose else commit[:12])
        else:
            repo = args.repo
            validate_repo(repo)
            tag = release_tag(repo, args.tag)
            commit = revision(repo, tag, env)
            label = f"{repo} ({commit})" if verbose else ""
        previous = installed = None
        if not user or (tag and not initial):
            previous, installed = previous_release(tag, commit)
        if tag:
            if not initial and installed == tag:
                # previous_release already checked the release directory against the tag commit.
                if (previous/"REVISION").read_text().strip() != commit:
                    raise ValueError("Invalid installed release revision")
                print("  Up to date.")
                return 0
            with_gh = not gh_ready()
            heading(tag, installed)
            if repo != UPSTREAM:
                print(f"  Repository   {repo}", flush=True)
                label = commit if verbose else ""
            base = f"https://github.com/{repo}/releases/download/{tag}/labctl-{tag}.tar.gz"
            with progress("Downloading release", "Downloaded", verbose=verbose):
                data = fetch(base, 16*MIB)
                proof = fetch(base + ".json", 2*MIB)
        else:
            heading("Local build")
        archive, bundle = files(work, tag, data, proof)
        if tag:
            with progress("Verifying release", "Release verified", verbose=verbose):
                authenticate(work, env, repo, tag, commit, archive, bundle, verbose=verbose)
            print(f"  Release notes  https://github.com/{repo}/releases/tag/{tag}")
        source = unpack(archive, tag)
        if with_gh:
            flags.append("--with-gh")
        if not confirm("Install" if initial else "Update", label, with_gh, args.dry_run, verbose=verbose):
            print("  Cancelled.")
            return 1
        if user:
            if args.dry_run:
                print("  Preview complete. Run as root for host validation and isolated tests.")
                return 0
            plan = dict(repo=repo, tag=tag, commit=commit, flags=flags, size=len(data),
                        sha256=hashlib.sha256(data).hexdigest(), proof=hashlib.sha256(proof).hexdigest())
            return elevate(code, plan, data, proof)
        stage(source, commit, previous, flags)
    return 0


def entry(local=False):
    parser = argparse.ArgumentParser(allow_abbrev=False, description=__doc__)
    if local:
        output_options(parser)
        parser.add_argument("--init", action="store_true", help="initialize missing site files")
        parser.add_argument("--with-gh", action="store_true", help="configure GitHub CLI through APT")
        parser.add_argument("--dry-run", action="store_true")
    else:
        options(parser)
    args = parser.parse_args()
    try:
        return update(args, initial=not local or args.init, local=local)
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        sys.exit(f"Labctl installation failed: {exc}")


if __name__ == "__main__":
    sys.exit(entry())
