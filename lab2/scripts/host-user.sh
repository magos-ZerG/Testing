# shellcheck shell=bash
# Sourced by the lab scripts: every file a test run leaves in the project belongs to the
# desktop user, never to root.
#
#   HOST_UID / HOST_GID  - the real user, also under `sudo` (SUDO_UID/SUDO_GID);
#                          containers that write into the project run with this uid:gid.
#   repair_ownership P.. - gives back files owned by someone else (e.g. left by an older run
#                          or by `sudo`). Uses a throwaway container, so no sudo is needed.

HOST_UID="${SUDO_UID:-$(id -u)}"
HOST_GID="${SUDO_GID:-$(id -g)}"
export HOST_UID HOST_GID

repair_ownership() {
  local path args=() targets=() fixed=() i=0
  for path in "$@"; do
    [[ -e "$path" ]] || continue
    if [[ -n "$(find "$path" ! -uid "$HOST_UID" -print -quit 2>/dev/null)" ]]; then
      args+=(-v "$(cd "$(dirname "$path")" && pwd)/$(basename "$path"):/fix/$i:z")
      targets+=("/fix/$i")
      fixed+=("$path")
      i=$((i + 1))
    fi
  done
  (( ${#targets[@]} )) || return 0
  echo "Restoring ownership ${HOST_UID}:${HOST_GID} of files created by root earlier: ${fixed[*]}" >&2
  docker run --rm "${args[@]}" alpine:3.21 chown -R "${HOST_UID}:${HOST_GID}" "${targets[@]}"
}

# Same for a named Docker volume that containers now use as HOST_UID (e.g. the Gradle cache).
repair_volume_ownership() {
  local volume="$1" dir="$2"
  docker run --rm -v "$volume:$dir" alpine:3.21 sh -c \
    "find '$dir' ! -user $HOST_UID -print -quit | grep -q . && chown -R $HOST_UID:$HOST_GID '$dir' || :"
}
