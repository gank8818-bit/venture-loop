#!/bin/sh
# Apple Silicon kit bootstrap. No installs, network, schedules, or account changes.
set -eu
root=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd -P)
if [ "$(/usr/bin/uname -s)" != Darwin ] || [ "$(/usr/bin/uname -m)" != arm64 ]; then
  printf '%s\n' 'Use a native Apple Silicon macOS Terminal, not a Rosetta shell.' >&2
  exit 2
fi
python=''
for candidate in python3.14 python3.13 python3.12 python3.11 python3; do
  path=$(command -v "$candidate" || true)
  case "$path" in
    /*) if "$path" -I -B -c 'import platform,sys; sys.exit(0 if sys.version_info >= (3,11) and platform.machine()=="arm64" else 1)' >/dev/null 2>&1; then
          python=$path; break
        fi ;;
  esac
done
if [ -z "$python" ]; then
  printf '%s\n' 'Install a native arm64 Python 3.11+ from your approved source, then rerun first-boot.sh.' >&2
  exit 2
fi
if [ "$#" -eq 0 ]; then set -- doctor; fi
exec "$python" -I -B "$root/acceptance/run.py" "$@"
