"""Read-only probe sent as source. No guest site imports or installed agent."""
import hashlib
import os
import re
import stat

BASE = "/"

MAX_ENTRIES = 512
MAX_FILE = 1024 * 1024
MAX_TOTAL = 16 * MAX_FILE
MAX_DEPTH = 32


def protected(parts):
    # A first filter only. Discovery must still check file safety and content.
    name = parts[-1].lower()
    return (parts[0] in {"dev", "proc", "sys", "run"} or
            any(p.lower() in {".git", ".gitmodules", ".gitattributes", ".gitignore", ".ssh", ".gnupg"} for p in parts) or
            name in {"shadow", "shadow-", "gshadow", "gshadow-", "id_rsa", "id_ed25519"} or
            name.startswith(".env") or name.endswith((".key", ".pem", ".p12", ".pfx", ".env")))


def screen(data):
    text = data.decode("utf-8")
    # Skip only complete calls to the standard library random token generators.
    # Keep the original bytes for transfer and reject ambiguous assignments.
    inspected = text
    if text.startswith("#!") and "python" in text.partition("\n")[0]:
        inspected = re.sub(r"= *secrets\.token_(?:bytes|hex|urlsafe)\( *[0-9]* *\)(?= *[,)]| *$)",
                           " <generated>", text, flags=re.MULTILINE)
    if "\x00" in text or re.search(
            r"""(?im)PRIVATE KEY-----|(?:password|passwd|secret|token|api[_-]?key|private[_-]?key|authorization)["']?\s*[:=]|://[^\s/]+:[^\s/]+@|gh[pousr]_[a-z0-9]{30,}|github_pat_""",
            inspected):
        raise ValueError("Review sensitive or binary file on guest")


class Limit(Exception):
    pass


def same(a, b):
    return (os.path.samestat(a, b) and a.st_ctime_ns == b.st_ctime_ns
            and a.st_size == b.st_size and a.st_mode == b.st_mode)


def digest(parent, name, before, content=None):
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
    with os.fdopen(fd, "rb", buffering=0) as stream:
        if not same(before, os.fstat(fd)):
            return None
        remaining = before.st_size
        h = hashlib.sha256()
        while remaining:
            chunk = stream.read(min(65536, remaining))
            if not chunk:
                return None
            remaining -= len(chunk)
            h.update(chunk)
            if content is not None:
                content.extend(chunk)
        if not same(before, os.fstat(fd)):
            return None
        return h.hexdigest()


def scan(root, exact, safe_directory, safe_file, content=None):
    """Walk only root. Anchor each open to its checked parent descriptor."""
    rows = {}
    count = total = 0
    flags = os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW

    def visit(parent, name, path, depth, before=None):
        nonlocal count, total
        count += 1
        if count > MAX_ENTRIES or depth > MAX_DEPTH or len(path) > 4095:
            raise Limit
        if protected(path.split("/")):
            rows[path] = ["excluded"]
            return
        try:
            if before is None:
                before = os.stat(name, dir_fd=parent, follow_symlinks=False)
            if stat.S_ISDIR(before.st_mode):
                if not safe_directory(before) or (path != root and path in exact):
                    rows[path] = ["unsafe"]
                    return
                fd = os.open(name, flags, dir_fd=parent)
                try:
                    if not same(before, os.fstat(fd)):
                        rows[path] = ["changed"]
                        return
                    children = []
                    with os.scandir(fd) as entries:
                        for item in entries:
                            if count + len(children) >= MAX_ENTRIES:
                                raise Limit
                            children.append(item.name)
                    for child in sorted(children):
                        visit(fd, child, path + "/" + child, depth + 1)
                finally:
                    os.close(fd)
            elif path == root or not safe_file(before):
                rows[path] = ["unsafe"]
                return
            else:
                total += before.st_size
                if before.st_size > MAX_FILE or total > MAX_TOTAL:
                    raise Limit
                value = digest(parent, name, before, content)
                rows[path] = (["ok", stat.S_IMODE(before.st_mode), before.st_size, value]
                              if value else ["changed"])
            if not same(before, os.stat(name, dir_fd=parent, follow_symlinks=False)):
                rows[path] = ["changed"]
        except FileNotFoundError:
            rows[path] = ["changed"]
        except OSError:
            rows[path] = ["inaccessible"]

    def inspect(path):
        parts = path.split("/")
        if len(parts) > MAX_DEPTH:
            raise Limit
        if any(protected(parts[:i]) for i in range(1, len(parts)+1)):
            rows[path] = ["excluded"]
            return
        fd = os.open(BASE, flags)
        try:
            for part in parts[:-1]:
                if not safe_directory(os.fstat(fd)):
                    rows[path] = ["unsafe"]
                    return
                child = os.open(part, flags, dir_fd=fd)
                os.close(fd)
                fd = child
            if not safe_directory(os.fstat(fd)):
                rows[path] = ["unsafe"]
                return
            before = os.stat(parts[-1], dir_fd=fd, follow_symlinks=False)
            visit(fd, parts[-1], path, 0, before)
        except FileNotFoundError:
            rows[path] = ["absent"]
        except NotADirectoryError:
            rows[path] = ["unsafe"]
        except OSError:
            rows[path] = ["inaccessible"]
        finally:
            os.close(fd)

    try:
        if content is not None:
            path, = exact
            if path == root:
                raise ValueError
            inspect(path)
            return ["done", sorted(rows.items())]
        inspect(root)
        for path in sorted(exact):
            if path.startswith(root + "/"):
                if path not in rows:
                    # A failed ancestor cannot establish absence below it.
                    parent = path.rpartition("/")[0]
                    while parent and parent not in rows:
                        parent = parent.rpartition("/")[0]
                    cause = rows.get(parent, ["absent"])[0]
                    rows[path] = ["unsafe" if cause == "ok" else cause]
            else:
                inspect(path)
        if len(rows) > MAX_ENTRIES:
            raise Limit
    except Limit:
        return ["limit", []]
    return ["done", sorted(rows.items())]


def fingerprint(rows):
    """Bind a single run to the complete set of readable files and their modes."""
    import json
    files = []
    for path, evidence in rows:
        if evidence[0] == "ok":
            files.append((path, *evidence[1:]))
        elif evidence[0] not in ("absent", "excluded"):
            return None
    return hashlib.sha256(json.dumps(sorted(files), ensure_ascii=True).encode()).hexdigest()
