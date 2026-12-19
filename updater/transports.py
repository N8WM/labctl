"""Bounded command transport for preflights. Guest output stays private."""
import json
import shlex
import subprocess


class TransportError(Exception):
    pass


def command(guest, argv, timeout):
    if guest.transport == "lxc":
        return ["/usr/sbin/pct", "exec", str(guest.id), "--", *argv]
    if guest.transport == "ssh":
        return ["/usr/bin/ssh", "-nT", "-oBatchMode=yes", "-oStrictHostKeyChecking=yes",
                "-oUpdateHostKeys=no", "-oConnectTimeout=10", "-oConnectionAttempts=1",
                "-oServerAliveInterval=15", "-oServerAliveCountMax=3",
                f"{guest.user}@{guest.address}", shlex.join(argv)]
    if guest.transport == "qga":
        return ["/usr/sbin/qm", "guest", "exec", str(guest.id),
                "--timeout", str(timeout), "--", *argv]
    raise ValueError("Unsupported transport")


def run(guest, argv, timeout):
    proc = subprocess.run(command(guest, argv, timeout), stdin=subprocess.DEVNULL,
                          capture_output=True, timeout=timeout + 10)
    return result(guest, proc)[0]


def result(guest, proc):
    if guest.transport == "ssh" and proc.returncode == 255:
        raise TransportError("SSH connection or authentication failed")
    if guest.transport != "qga":
        return proc.returncode, proc.stdout
    if proc.returncode:
        raise TransportError("Guest agent request failed")
    try:
        reply = json.loads(proc.stdout)
    except (UnicodeError, ValueError):
        raise TransportError("Invalid guest agent response") from None
    if (not isinstance(reply, dict) or reply.get("exited") != 1 or reply.get("signal")
            or reply.get("out-truncated") or reply.get("err-truncated")
            or type(reply.get("exitcode")) is not int or not 0 <= reply["exitcode"] <= 255):
        raise TransportError("Guest agent did not confirm completion")
    output = reply.get("out-data", "")
    if not isinstance(output, str):
        raise TransportError("Invalid agent output")
    return reply["exitcode"], output.encode()
