#!/bin/bash
# Host work only. The calling coordinator owns the maintenance lock.
set -euo pipefail
export PATH=/usr/sbin:/usr/bin:/sbin:/bin
export DEBIAN_FRONTEND=noninteractive
# Package maintenance
apt_command() {
  apt-get -o DPkg::Lock::Timeout=120 "$@"
}

check_packages() {
  local audit
  audit="$(dpkg --audit)"
  if [[ -n "$audit" ]]; then
    printf 'ERROR: incomplete package state:\n%s\n' "$audit" >&2
    return 1
  fi
  apt_command check
}

case "${1:-}" in
  --prepared) ;;
  "") apt_command -o APT::Update::Error-Mode=any update ;;
  *) exit 2 ;;
esac
apt_command -s --no-remove dist-upgrade
apt_command --no-remove dist-upgrade -y
check_packages
apt_command autoremove -y
check_packages
# End package maintenance
