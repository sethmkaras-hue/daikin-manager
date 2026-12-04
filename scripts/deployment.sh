#!/usr/bin/env bash
# Shared functions for the root-run deployment commands.
repo=/home/admin/daikin-manager
env_file=$repo/.env
backup_root=/var/backups/daikin-manager
units=(daikin-controller.service daikin-health.service daikin-web.service)

require_deployment() {
  [[ $EUID == 0 ]] || { echo 'Run with sudo.' >&2; exit 1; }
  [[ $(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P) == "$repo" ]] ||
    { echo "Run this script from $repo." >&2; exit 1; }
  for tool in git systemctl systemd-run setfacl flock runuser; do command -v "$tool" >/dev/null; done
  id admin >/dev/null
  if [[ -n $(repo_git ls-files -- .env .venv) ]]; then
    echo 'The repository must not track .env or .venv.' >&2
    exit 1
  fi
  python3 -c 'import sys, venv; assert sys.version_info >= (3, 11)'
  exec 9>/run/lock/daikin-manager-deploy.lock
  flock -n 9 || { echo 'Another Daikin Manager deployment is running.' >&2; exit 1; }
}

as_admin() {
  runuser -u admin -- "$@"
}

repo_git() {
  as_admin git -C "$repo" "$@"
}

run_app() {
  local checkout=$1 configuration=$2
  shift 2
  systemd-run --quiet --wait --collect --pipe -p User=daikin -p Group=daikin \
    -p UMask=0027 -p "EnvironmentFile=$configuration" -p "WorkingDirectory=$checkout" \
    "$checkout/.venv/bin/python" -m "$@"
}

prepare_environment() {
  local source=$1
  if [[ -L $env_file || ( -e $env_file && ! -f $env_file ) ]]; then
    echo "$env_file must be a regular file." >&2
    return 1
  fi
  if [[ ! -e $env_file ]]; then
    install -o root -g root -m 0600 "$source" "$env_file"
  fi
  chown root:root "$env_file"
  chmod 0600 "$env_file"
  setfacl -b "$env_file"
}

prepare_checkout() {
  id daikin >/dev/null 2>&1 || useradd --system --home-dir /var/lib/daikin --shell /usr/sbin/nologin daikin
  install -d -m 0750 -o daikin -g daikin /var/lib/daikin
  # Only the checkout is visible in the services' protected home namespace.
  setfacl -m u:daikin:--x /home/admin
  setfacl -m u:daikin:r-x "$repo"
  as_admin python3 -m venv "$repo/.venv"
  as_admin "$repo/.venv/bin/python" -m pip install --disable-pip-version-check --no-input -r "$repo/requirements.txt"
  local directory
  for directory in daikin static templates .venv; do
    find "$repo/$directory" \( -type f -o -type d \) -exec setfacl -m u:daikin:r-X {} +
  done
  run_app "$repo" "$env_file" daikin.database
  run_app "$repo" "$env_file" daikin.configure
}

activate_checkout() {
  local unit started effective
  for unit in "${units[@]}"; do
    install -m 0644 "$repo/systemd/$unit" "/etc/systemd/system/$unit"
  done
  systemctl daemon-reload
  systemctl enable "${units[@]}"
  for unit in "${units[@]}"; do
    effective=$(systemctl show --value -p WorkingDirectory "$unit")
    [[ $effective == "$repo" ]] || { echo "Unexpected WorkingDirectory for $unit: $effective" >&2; return 1; }
    effective=$(systemctl show --value -p ExecStart "$unit")
    [[ $effective == *"$repo/.venv/bin/python"* ]] || { echo "Unexpected ExecStart for $unit." >&2; return 1; }
    effective=$(systemctl show --value -p EnvironmentFiles "$unit")
    [[ $effective == "$env_file (ignore_errors=no)" ]] ||
      { echo "Unexpected EnvironmentFile for $unit. Check its systemd drop-ins." >&2; return 1; }
  done
  started=$(date +%s)
  systemctl restart "${units[@]}"
  for unit in "${units[@]}"; do systemctl --no-pager is-active "$unit"; done
  run_app "$repo" "$env_file" daikin.configure --verify-running --started-after "$started"
  for unit in "${units[@]}"; do systemctl --no-pager is-active "$unit"; done
}

create_backup() {
  local kind=$1 configuration=$2 unit
  install -d -o root -g root -m 0700 "$backup_root"
  backup_dir=$(mktemp -d "$backup_root/$kind-$(date -u +%Y%m%dT%H%M%SZ)-XXXXXXXX")
  install -m 0600 "$configuration" "$backup_dir/.env"
  repo_git rev-parse HEAD > "$backup_dir/commit"
  mkdir "$backup_dir/units"
  for unit in "${units[@]}"; do
    cp -p "/etc/systemd/system/$unit" "$backup_dir/units/$unit"
  done
  echo "Deployment backup: $backup_dir"
}

backup_database() {
  local checkout=$1 configuration=$2 scratch
  scratch=$(mktemp -d /var/lib/daikin/deploy-backup.XXXXXXXX)
  chown daikin:daikin "$scratch"
  if run_app "$checkout" "$configuration" daikin.maintenance backup "$scratch/monitor.sqlite"; then
    install -m 0600 "$scratch/monitor.sqlite" "$backup_dir/monitor.sqlite"
    rm -f "$scratch/monitor.sqlite"
    rmdir "$scratch"
    return
  fi
  rmdir "$scratch" || true
  echo 'Could not back up the active database. Deployment stopped.' >&2
  return 1
}

restore_units() {
  local unit
  for unit in "${units[@]}"; do
    install -m 0644 "$backup_dir/units/$unit" "/etc/systemd/system/$unit" || return
  done
  systemctl daemon-reload && systemctl restart "${units[@]}"
}

require_clean_checkout() {
  local changes
  changes=$(repo_git status --porcelain --untracked-files=all)
  if [[ -n $changes ]]; then
    echo 'The repository has local changes. Commit or move them before updating.' >&2
    printf '%s\n' "$changes" >&2
    return 1
  fi
}
