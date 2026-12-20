#!/bin/bash
# Parse the entire launcher before doing any work from a pipe.
if [[ -n ${BASH_SOURCE[0]:-} ]]; then
    set -euo pipefail
    cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")"
    exec /usr/bin/python3 -IB scripts/install.py "$@"
else
    set -euo pipefail
    umask 077
    url=https://raw.githubusercontent.com/N8WM/labctl/main/bootstrap.py
    digest=57919afa566a4d5dfd3b89cbf77660099cd2465a8afcea3708b132bf66c1a4e1
    case " $* " in
        *" --dry-run "*|*" --help "*|*" -h "*) exec </dev/null ;;
        *)
            if [[ ! -t 1 ]] || ! { exec 3</dev/tty; } 2>/dev/null; then
                echo "Run in an interactive terminal or use bash -s -- --dry-run." >&2
                exit 1
            fi
            exec <&3 3<&-
            ;;
    esac
    work=$(mktemp -d /tmp/labctl-bootstrap.XXXXXXXX)
    trap 'rm -rf -- "$work"' EXIT
    cd "$work"
    curl -q -fsSL --proto '=https' --proto-redir '=https' --max-time 60 "$url" -o bootstrap.py
    if ! printf '%s  bootstrap.py\n' "$digest" | sha256sum --check --status -; then
        echo "Labctl installer checksum mismatch. No installer was run." >&2
        exit 1
    fi
    /usr/bin/python3 -IB bootstrap.py "$@"
    exit 0
fi
