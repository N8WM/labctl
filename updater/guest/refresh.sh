# Source inside the wrapper's existing maintenance lock, in update mode only.
# Replace only the apt-get update step. Normal invocation stays independent.
# VM sudo rules allow only --prepared. Normalize stdin to the LXC form.
if [[ $# == 1 && "$1" == --prepared ]]; then
  IFS= read -r -t 5 -n 65 labctl_proof || exit 2
  set -- --prepared "$labctl_proof"
  unset labctl_proof
fi
if (( $# == 0 )); then
  apt_command -o APT::Update::Error-Mode=any update
elif [[ $# == 2 && "$1" == --prepared && "$2" =~ ^[a-f0-9]{64}$ ]]; then
  /usr/local/libexec/labctl/lib/guest_prepare.py consume "$2" || exit 1
  shift 2
else
  echo 'Invalid preparation arguments.' >&2
  exit 2
fi
