"""Standalone advisory APT simulation. No installs, list refreshes or binary cache writes."""
import json
import os
import subprocess
import sys

LIMIT = 24


def operation_rows(output):
    # Only accept paired APT simulation operations. No human summary parsing.
    installed, configured = {}, {}
    for line in output.splitlines():
        fields = line.split()
        if len(fields) < 3 or fields[0] not in ("Inst", "Conf"):
            raise ValueError("Unexpected APT operation")
        kind, name, *args = fields
        if kind == "Inst" and args[0].startswith("[") and args[0].endswith("]"):
            args.pop(0)
        if not args or not args[0].startswith("("):
            raise ValueError("No package version")
        table = installed if kind == "Inst" else configured
        if name in table:
            raise ValueError("Duplicate operation")
        table[name] = args[0][1:].rstrip(")")
    if installed != configured:
        raise ValueError("Unpaired APT operations")
    return installed


def estimate(operations, cache, compare):
    added, upgraded, size = [], 0, 0
    for name, version in operations.items():
        package = cache[name]
        matches = [v for v in package.version_list if v.ver_str == version]
        if len(matches) != 1 or matches[0].size <= 0:
            raise ValueError("Ambiguous archive")
        if package.current_ver is None:
            added.append(name)
        elif compare(version, package.current_ver.ver_str) > 0:
            upgraded += 1
        else:
            raise ValueError("Unexpected reinstall or downgrade")
        size += matches[0].size
    return dict(upgraded=upgraded, added=len(added), names=sorted(added)[:LIMIT],
                archive_bytes=size)


def simulate(host, *, detailed=False):
    import apt_pkg as apt
    apt.init()
    args = ["/usr/bin/apt-get", "--simulate", "--no-remove", "-qq",
            "-o", "APT::Get::Show-User-Simulation-Note=false"]
    for key in ("Dir::Cache::pkgcache", "Dir::Cache::srcpkgcache"):
        apt.config.set(key, "")
        args.extend(["-o", key + "="])
    args.extend(["dist-upgrade"] if host else ["--with-new-pkgs", "upgrade"])
    result = subprocess.run(args, stdin=subprocess.DEVNULL, capture_output=True,
                            env={**os.environ, "LC_ALL":"C"}, timeout=45)
    if result.returncode:
        return {"error":"simulation_failed"}
    if result.stderr.strip():
        return {"error":"simulation_warning"}
    operations = operation_rows(result.stdout.decode())
    cache = apt.Cache(None)
    if all(f.not_source for f in cache.file_list):
        return {"error":"no_indexes"}
    result = estimate(operations, cache, apt.version_compare)
    return (result, operations) if detailed else result


if __name__ == "__main__":
    try:
        if sys.argv[1:] not in (["host"], ["guest"]):
            raise ValueError("Missing role")
        print(json.dumps(simulate(sys.argv[1] == "host")))
    except ImportError:
        print('{"error":"missing_python_apt"}')
    except Exception:
        print('{"error":"unverified"}')
