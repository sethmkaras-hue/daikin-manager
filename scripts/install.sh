#!/usr/bin/env bash
set -euo pipefail
[[ $EUID == 0 ]] || { echo 'Run with sudo'; exit 1; }
command -v systemctl >/dev/null
command -v rsync >/dev/null
python3 -c 'import sys, venv; assert sys.version_info >= (3,11)'
source_dir=$(cd -- "$(dirname -- "$0")/.." && pwd)
id daikin >/dev/null 2>&1 || useradd --system --home-dir /var/lib/daikin --shell /usr/sbin/nologin daikin
install -d -m 0755 /opt/daikin/releases
install -d -m 0750 -o daikin -g daikin /var/lib/daikin
install -d -m 0700 /etc/daikin
if [[ ! -e /etc/daikin/monitor.env ]]; then
  install -m 0600 "$source_dir/.env.example" /etc/daikin/monitor.env
fi
chown root:root /etc/daikin/monitor.env
chmod 0600 /etc/daikin/monitor.env
release=$(mktemp -d /opt/daikin/releases/release.XXXXXXXX)
chmod 0755 "$release"
rsync -a --exclude=.git --exclude=.venv --exclude=__pycache__ --exclude=.pytest_cache --exclude='*.sqlite*' --exclude='.env*' \
  "$source_dir/" "$release/"
chmod 0755 "$release"
python3 -m venv "$release/.venv"
"$release/.venv/bin/python" -m pip install --disable-pip-version-check --no-input -r "$release/requirements.txt"
systemd-run --quiet --wait --collect --pipe -p User=daikin -p Group=daikin \
  -p UMask=0027 -p EnvironmentFile=/etc/daikin/monitor.env -p WorkingDirectory="$release" \
  "$release/.venv/bin/python" -m daikin.database
units=(daikin-controller.service daikin-health.service daikin-web.service)
previous=$(readlink /opt/daikin/current || true)
if [[ -n $previous ]]; then ln -sfn "$previous" /opt/daikin/previous; fi
ln -sfn "$release" /opt/daikin/.next
mv -Tf /opt/daikin/.next /opt/daikin/current
for unit in "${units[@]}"; do
  install -m 0644 "$release/systemd/$unit" "/etc/systemd/system/$unit"
done
systemctl daemon-reload
systemctl enable "${units[@]}"
if systemd-run --quiet --wait --collect --pipe -p User=daikin \
  -p EnvironmentFile=/etc/daikin/monitor.env -p WorkingDirectory="$release" \
  "$release/.venv/bin/python" -m daikin.configure; then
  systemctl restart "${units[@]}"
  systemctl --no-pager is-active "${units[@]}"
else
  echo 'Installed. Complete /etc/daikin/monitor.env and start the services manually.'
fi
