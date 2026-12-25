#!/bin/sh
# unlist container entrypoint.
#
# Started as root (the default), the container takes ownership of the data
# directory so SQLite can write to a mounted host dataset, then drops to
# PUID:PGID. Defaults are 1000:1000; on TrueNAS SCALE use PUID=568 PGID=568
# (the built-in "apps" user) or match the owner of your dataset.
#
# Started as a non-root user (compose `user:` or `docker run --user`), it runs
# the command as-is and expects the data directory to be writable already.
set -eu

DATA_DIR="${UNLIST_DATA_DIR:-/data}"
PUID="${PUID:-1000}"
PGID="${PGID:-1000}"

if [ "$(id -u)" = "0" ]; then
    mkdir -p "$DATA_DIR"
    if ! chown -R "$PUID:$PGID" "$DATA_DIR" 2>/dev/null; then
        echo "unlist: warning: could not chown $DATA_DIR to $PUID:$PGID — continuing" >&2
    fi
    if [ "$PUID" = "0" ]; then
        exec "$@"
    fi
    # setpriv (util-linux) is installed in the image. --clear-groups keeps the
    # process to a single primary group, which is what a mounted dataset needs.
    exec setpriv --reuid="$PUID" --regid="$PGID" --clear-groups env HOME="$DATA_DIR" "$@"
fi

exec "$@"
