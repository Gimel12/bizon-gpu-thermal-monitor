#!/bin/bash
# Install or upgrade the BIZON GPU thermal dashboard on a Linux systemd host.
set -euo pipefail
export PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin

fail() { printf '%s\n' "$*" >&2; exit 1; }
[[ $# == 0 ]] || fail 'Usage: sudo ./install.sh'
[[ $(uname -s) == Linux ]] || fail 'Run this installer on the Linux GPU host.'
[[ $(id -u) == 0 ]] || fail 'Run the installer with sudo.'
[[ -d /run/systemd/system ]] && command -v systemctl >/dev/null || fail 'systemd must be running on this host.'
command -v flock >/dev/null || fail 'Install the util-linux flock utility.'
[[ -x /usr/bin/python3 ]] || fail 'Install the system Python 3 interpreter at /usr/bin/python3.'
/usr/bin/python3 -I -c 'import sys; sys.exit(sys.version_info < (3, 8))' || fail 'Python 3.8 or newer is required.'
command -v nvidia-smi >/dev/null || fail 'Install the NVIDIA Linux driver and its nvidia-smi utility.'
gpu_list=$(nvidia-smi -L) || fail 'nvidia-smi -L failed. Check the installed NVIDIA driver.'
[[ $gpu_list == *"UUID: GPU-"* ]] || fail 'nvidia-smi -L found no NVIDIA GPU.'

source_dir=$(cd -- "$(dirname -- "$0")" && pwd -P)
app_dir=/opt/bizon-gpu-thermals
unit_dir=/usr/local/lib/systemd/system
collector=bizon-gpu-thermals-collector.service
web=bizon-gpu-thermals-web.service
app_files=(collector.py gpu_temps.py server.py public/index.html public/styles.css public/app.js)
for item in "${app_files[@]}" "units/$collector" "units/$web"; do
    [[ -r "$source_dir/$item" ]] || fail "Missing package file: $item"
done
/usr/bin/python3 -I - "$source_dir" <<'PY'
from pathlib import Path
import sys
for name in ("collector.py", "gpu_temps.py", "server.py"):
    source = Path(sys.argv[1]) / name
    compile(source.read_bytes(), str(source), "exec")
PY

exec 9>/run/bizon-gpu-thermals-install.lock
flock 9
install -d -m 0755 -o root -g root "$app_dir" "$app_dir/public" "$unit_dir"
restart_pending=/run/bizon-gpu-thermals-install.pending
staged_file=''
trap 'if [[ -n $staged_file ]]; then rm -f -- "$staged_file"; fi' EXIT
copy_owned_file() {
    local source=$1 target=$2
    if [[ -f "$target" && ! -L "$target" ]] &&
        cmp -s -- "$source" "$target" && [[ $(stat -c '%u:%g:%a' -- "$target") == 0:0:644 ]]; then
        return
    fi
    staged_file=$(mktemp -- "${target}.install.XXXXXX")
    install -m 0644 -o root -g root -- "$source" "$staged_file"
    touch "$restart_pending"
    mv -fT -- "$staged_file" "$target"
    staged_file=''
}
for item in "${app_files[@]}"; do
    copy_owned_file "$source_dir/$item" "$app_dir/$item"
done
for unit in "$collector" "$web"; do
    copy_owned_file "$source_dir/units/$unit" "$unit_dir/$unit"
done

systemctl daemon-reload
systemctl enable "$collector" "$web"
if [[ -e "$restart_pending" ]]; then
    systemctl restart "$collector" "$web"
else
    systemctl start "$collector" "$web"
fi
systemctl is-active --quiet "$collector"
systemctl is-active --quiet "$web"

# Read the effective listener, including any administrator's systemd drop-in.
/usr/bin/python3 -I - "$(systemctl show "$web" --property=MainPID --value)" <<'PY'
import json
from pathlib import Path
import sys
import time
import urllib.request

args = (Path("/proc") / sys.argv[1] / "cmdline").read_bytes().decode().split("\0")
host = args[args.index("--bind") + 1]
port = int(args[args.index("--port") + 1])
url = f"http://{'127.0.0.1' if host == '0.0.0.0' else host}:{port}"
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
deadline = time.monotonic() + 25
detail = "Waiting for the first GPU sample."
while time.monotonic() < deadline:
    try:
        with opener.open(url + "/api/telemetry", timeout=2) as response:
            history = json.load(response)["history"]
        if history:
            sample = history[-1]
            if sample["gpus"] and abs(time.time() - sample["ts"]) < 10:
                print(f"Dashboard verified at {url}/ — {len(sample['gpus'])} GPU(s) reporting.")
                if sample.get("error"):
                    print(sample["error"])
                break
            detail = sample.get("error") or "No fresh GPU readings yet."
    except (OSError, ValueError, KeyError) as error:
        detail = str(error)
    time.sleep(1)
else:
    sys.exit(f"Dashboard verification failed. {detail}\n"
             "Inspect the service logs with sudo journalctl -u bizon-gpu-thermals-collector "
             "-u bizon-gpu-thermals-web -n 50 --no-pager")
PY
rm -f -- "$restart_pending"
