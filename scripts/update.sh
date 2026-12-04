#!/usr/bin/env bash
set -euo pipefail

# The Git updater already refreshed the configuration in its checkout.
local_config=false
legacy_defaults=false
case "${1:-}" in
  --local-config) local_config=true ;;
  "") ;;
  *) echo "Usage: update.sh [--local-config]" >&2; exit 1 ;;
esac
if [ "${2:-}" = "--legacy-defaults" ] && [ "${local_config}" = true ]; then
  legacy_defaults=true
fi

REPO_OWNER="${MAGLANE_REPO_OWNER:-${MAGPIE_REPO_OWNER:-maglane-io}}"
REPO_NAME="${MAGLANE_REPO_NAME:-${MAGPIE_REPO_NAME:-maglane}}"
REPO_REF="${MAGLANE_REPO_REF:-${MAGPIE_REPO_REF:-master}}"
if [[ "${REPO_REF}" == refs/* ]]; then
  REPO_REF_PATH="${REPO_REF}"
else
  REPO_REF_PATH="refs/heads/${REPO_REF}"
fi

INSTALL_DIR="${MAGLANE_INSTALL_DIR:-${MAGPIE_INSTALL_DIR:-}}"
if [ -z "${INSTALL_DIR}" ]; then
  INSTALL_DIR=maglane
  if [ ! -d maglane ] && [ -d magpie ]; then
    INSTALL_DIR=magpie
  fi
fi
COMPOSE_URL="${MAGLANE_COMPOSE_URL:-${MAGPIE_COMPOSE_URL:-https://raw.githubusercontent.com/${REPO_OWNER}/${REPO_NAME}/${REPO_REF_PATH}/docker-compose.yml}}"
ENV_EXAMPLE_URL="${MAGLANE_ENV_EXAMPLE_URL:-${MAGPIE_ENV_EXAMPLE_URL:-https://raw.githubusercontent.com/${REPO_OWNER}/${REPO_NAME}/${REPO_REF_PATH}/.env.example}}"
PRODUCTION_COMPOSE_URL="${MAGLANE_PRODUCTION_COMPOSE_URL:-${MAGPIE_PRODUCTION_COMPOSE_URL:-https://raw.githubusercontent.com/${REPO_OWNER}/${REPO_NAME}/${REPO_REF_PATH}/docker-compose.production.yml}}"

if [[ -z "${INSTALL_DIR}" || "${INSTALL_DIR}" == "/" ]]; then
  echo "MAGLANE_INSTALL_DIR must not be empty or '/'." >&2
  exit 1
fi

if [ ! -d "${INSTALL_DIR}" ]; then
  echo "Install directory not found: ${INSTALL_DIR}" >&2
  echo "Run the installer first or set MAGLANE_INSTALL_DIR." >&2
  exit 1
fi

if ! command -v docker >/dev/null 2>&1; then
  echo "Docker is required but was not found in PATH." >&2
  exit 1
fi

docker_cmd=(docker)
docker_needs_sudo=0

docker_err=""
if ! "${docker_cmd[@]}" info >/dev/null 2>&1; then
  docker_err="$("${docker_cmd[@]}" info 2>&1 || true)"
  if printf '%s' "${docker_err}" | grep -qi "permission denied" && [ "$(id -u)" -ne 0 ] && command -v sudo >/dev/null 2>&1; then
    echo "Docker socket requires elevated permissions; trying sudo..." >&2
    if sudo -n docker info >/dev/null 2>&1; then
      docker_cmd=(sudo docker)
      docker_needs_sudo=1
      docker_err=""
    else
      echo "Sudo is required for Docker; you may be prompted for your password." >&2
      if sudo docker info >/dev/null; then
        docker_cmd=(sudo docker)
        docker_needs_sudo=1
        docker_err=""
      else
        docker_err="$(sudo docker info 2>&1 || true)"
      fi
    fi
  fi
fi

if ! "${docker_cmd[@]}" info >/dev/null 2>&1; then
  err="${docker_err:-$("${docker_cmd[@]}" info 2>&1 || true)}"
  echo "Docker daemon not reachable from this shell." >&2
  if [ -n "${err}" ]; then
    echo >&2
    echo "Docker output:" >&2
    echo "${err}" >&2
  fi
  echo >&2
  if printf '%s' "${err}" | grep -qi "permission denied"; then
    echo "Tip (Linux): your user may not have access to the Docker socket." >&2
    echo "  - Try: sudo usermod -aG docker \"$USER\"  (then log out/in, or run: newgrp docker)" >&2
    echo "  - If you rerun with sudo, pipe bash through sudo (common gotcha):" >&2
    echo "      curl ... | sudo bash" >&2
    echo "    (NOT: sudo curl ... | bash  — that still runs bash as your user)" >&2
  else
    echo "Tip:" >&2
    echo "  - Ensure Docker Desktop/Engine is running" >&2
    echo "  - Check: docker context show && docker context ls" >&2
  fi
  exit 1
fi

if "${docker_cmd[@]}" compose version >/dev/null 2>&1; then
  compose_cmd=("${docker_cmd[@]}" compose)
elif command -v docker-compose >/dev/null 2>&1; then
  if [ "${docker_needs_sudo}" = "1" ]; then
    compose_cmd=(sudo docker-compose)
  else
    compose_cmd=(docker-compose)
  fi
else
  echo "Docker Compose is required but was not found. Install Docker Desktop or docker-compose." >&2
  exit 1
fi

download() {
  local url="$1"
  local dest="$2"

  if command -v curl >/dev/null 2>&1; then
    if ! curl -fsSL "${url}" -o "${dest}"; then
      echo "Download failed: ${url}" >&2
      return 1
    fi
  elif command -v wget >/dev/null 2>&1; then
    if ! wget -qO "${dest}" "${url}"; then
      echo "Download failed: ${url}" >&2
      return 1
    fi
  else
    echo "Need curl or wget to download files." >&2
    exit 1
  fi
}

cd "${INSTALL_DIR}"

dotenv_has_key() {
  local bom=$'\xef\xbb\xbf'
  [ -f .env ] && grep -Eq "^(${bom})?[[:space:]]*(export[[:space:]]+)?$1[[:space:]]*([:=]|#|$)" .env
}

dotenv_value() {
  [ -f .env ] || return 0
  awk -v key="$1" '
    NR == 1 { sub(/^\357\273\277/, "") }
    $0 ~ "^[[:space:]]*(export[[:space:]]+)?" key "[[:space:]]*([:=]|#|$)" {
      value = $0
      sub("^[[:space:]]*(export[[:space:]]+)?" key "[[:space:]]*", "", value)
      if (value !~ /^[:=]/) { value = ""; next }
      sub(/^[:=][[:space:]]*/, "", value)
      quote = substr(value, 1, 1)
      if (quote == "\"" || quote == sprintf("%c", 39)) {
        value = substr(value, 2)
        sub(quote ".*$", "", value)
      } else {
        sub(/[[:space:]]+#.*$/, "", value)
        sub(/[[:space:]]+$/, "", value)
      }
    }
    END { print value }
  ' .env
}

required_secrets=("PROXY_ENCRYPTION_KEY")

if [ -f .env ]; then
  for secret_name in "${required_secrets[@]}"; do
    env_fallback="${!secret_name-}"
    if ! dotenv_has_key "${secret_name}" && [ -z "${env_fallback}" ]; then
      echo "Missing ${secret_name} in ${INSTALL_DIR}/.env" >&2
      echo "Add ${secret_name} to .env or export ${secret_name} and rerun." >&2
      exit 1
    fi
  done
else
  missing=()
  for secret_name in "${required_secrets[@]}"; do
    if [ -z "${!secret_name-}" ]; then
      missing+=("${secret_name}")
    fi
  done

  if [ "${#missing[@]}" -gt 0 ]; then
    echo "Missing ${INSTALL_DIR}/.env (required secrets: ${missing[*]})." >&2
    echo "Restore it or export ${missing[*]} and rerun." >&2
    exit 1
  fi
fi

# Discover independently of Compose's inferred project name: an overlay may
# supply name:, or the original deployment may have used -p. Match containers
# by their recorded working directory or this installation's base file.
install_path="$(pwd -P)"
# Check the old base file before refreshing it, including stacks whose
# containers have been removed.
if [ "${install_path##*/}" = magpie ] ||
   { [ -f docker-compose.yml ] && grep -Eq '^[[:space:]]*container_name:[[:space:]]*magpie_backend([[:space:]]|$)' docker-compose.yml; }; then
  legacy_defaults=true
fi
compose_update_cmd=("${compose_cmd[@]}")
backend_ids="$("${docker_cmd[@]}" ps -a -q --filter label=com.docker.compose.service=backend)"
selected_files=""
selected_project=""
selected_directory=""
for backend_id in ${backend_ids}; do
  metadata="$("${docker_cmd[@]}" inspect --format '{{index .Config.Labels "com.docker.compose.project.config_files"}}{{println}}{{index .Config.Labels "com.docker.compose.project"}}{{println}}{{index .Config.Labels "com.docker.compose.project.working_dir"}}{{println}}{{index .Config.Labels "com.docker.compose.oneoff"}}{{println}}{{.Name}}' "${backend_id}")"
  {
    IFS= read -r files
    IFS= read -r project
    IFS= read -r directory
    IFS= read -r oneoff
    IFS= read -r container_name
  } <<<"${metadata}"
  case "${oneoff}" in True|true) continue ;; esac

  belongs_to_install=false
  if [ -d "${directory}" ] && [ "$(cd "${directory}" && pwd -P)" = "${install_path}" ]; then
    belongs_to_install=true
  fi
  if [ -n "${files}" ]; then
    IFS=',' read -r -a candidate_files <<<"${files}"
    for file in "${candidate_files[@]}"; do
      if [ "${file}" = "${install_path}/docker-compose.yml" ] || [ "${file}" -ef "${install_path}/docker-compose.yml" ]; then
        belongs_to_install=true
      fi
    done
  fi
  if [ "${belongs_to_install}" = false ]; then
    continue
  fi

  if [ -z "${files}" ] || [ "${files}" = "<no value>" ] || [ -z "${project}" ] || [ "${project}" = "<no value>" ] || [ ! -d "${directory}" ]; then
    echo "Cannot determine the existing backend's Compose project and files. Update aborted." >&2
    exit 1
  fi
  if [ -n "${selected_files}" ] && { [ "${selected_files}" != "${files}" ] || [ "${selected_project}" != "${project}" ] || [ "${selected_directory}" != "${directory}" ]; }; then
    echo "Multiple Compose configurations match this installation. Update aborted." >&2
    exit 1
  fi
  selected_files="${files}"
  selected_project="${project}"
  selected_directory="${directory}"
  if [ "${container_name}" = "/magpie_backend" ]; then
    legacy_defaults=true
  fi
done

if [ -n "${selected_files}" ]; then
  compose_update_cmd+=(-p "${selected_project}" --project-directory "${selected_directory}")
  IFS=',' read -r -a files <<<"${selected_files}"
  for file in "${files[@]}"; do
    file="${file%$'\r'}"
    if [ ! -f "${file}" ]; then
      echo "Existing Compose file is missing: ${file}. Update aborted." >&2
      exit 1
    fi
    compose_update_cmd+=(-f "${file}")
  done
  echo "Preserving Compose project ${selected_project} and files: ${selected_files}"
fi

if [ "${legacy_defaults}" = true ]; then
  pins=()
  if ! dotenv_has_key DB_NAME; then
    pins+=(DB_NAME=magpie)
  fi
  if ! dotenv_has_key DB_USERNAME; then
    pins+=(DB_USERNAME=magpie_user)
  fi
  if [ "$(dotenv_value REDIS_MODE | tr '[:upper:]' '[:lower:]')" = sentinel ] && ! dotenv_has_key REDIS_MASTER_NAME; then
    pins+=(REDIS_MASTER_NAME=magpie-master)
  fi
  if [ -n "${pins[*]:-}" ]; then
    (
      umask 077
      {
        if [ -s .env ] && [ -n "$(tail -c 1 .env)" ]; then
          printf '\n'
        fi
        printf '%s\n' "${pins[@]}"
      } >> .env
    )
    printf 'Added %s to .env to preserve the existing deployment.\n' "${pins[@]}"
  fi
fi

warn_legacy_image() {
  local old_key="$1" old_image="$2" new_key="$3" new_image="$4"
  if [ "$(dotenv_value "${old_key}")" = "${old_image}" ] &&
     [ -z "${!new_key-}" ] && [ -z "$(dotenv_value "${new_key}")" ]; then
    echo "Warning: .env sets ${old_key}=${old_image}. To switch images, set ${new_key}=${new_image} in .env and rerun the update." >&2
  fi
}

warn_legacy_image MAGPIE_BACKEND_IMAGE kuuchen/magpie-backend MAGLANE_BACKEND_IMAGE maglane/backend
warn_legacy_image MAGPIE_FRONTEND_IMAGE kuuchen/magpie-frontend MAGLANE_FRONTEND_IMAGE maglane/frontend

if [ "${local_config}" = false ]; then
  tmp_compose="docker-compose.yml.new.$$"
  echo "Downloading latest docker-compose.yml..."
  download "${COMPOSE_URL}" "${tmp_compose}"

  if [ -f docker-compose.yml ]; then
    cp -f docker-compose.yml "docker-compose.yml.bak"
  fi
  mv -f "${tmp_compose}" docker-compose.yml

  echo "Downloading production Compose configuration..."
  download "${PRODUCTION_COMPOSE_URL}" "docker-compose.production.yml.new.$$"
  mv -f "docker-compose.production.yml.new.$$" docker-compose.production.yml

  echo "Refreshing .env.example (optional)..."
  download "${ENV_EXAMPLE_URL}" ".env.example" || true
fi

"${compose_update_cmd[@]}" config --quiet

echo "Pulling images..."
"${compose_update_cmd[@]}" pull

echo "Migration safety: confirm you have coordinated PostgreSQL and Redis backups."
echo "Workspace migrations change resource ownership columns; rollback requires those backups."
echo "Stopping backend for database migration..."
"${compose_update_cmd[@]}" stop backend

echo "Running database migration..."
"${compose_update_cmd[@]}" run --rm backend --migrate-only

echo "Applying update..."
up_args=(up -d)
if [ "${local_config}" = true ]; then
  up_args+=(--remove-orphans)
fi
"${compose_update_cmd[@]}" "${up_args[@]}"

echo "Done."
