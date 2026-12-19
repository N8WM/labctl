# Source inside the wrapper's existing maintenance lock, in update mode only.
# Replace only the apt-get update step. Normal invocation stays independent.
if (( $# == 0 )); then
  apt_command -o APT::Update::Error-Mode=any update
elif [[ $# == 2 && "$1" == --prepared && "$2" =~ ^[a-f0-9]{64}$ ]]; then
  /usr/local/lib/homelab-updater/guest_prepare.py consume "$2" || exit 1
  shift 2
else
  echo 'Invalid preparation arguments.' >&2
  exit 2
fi
