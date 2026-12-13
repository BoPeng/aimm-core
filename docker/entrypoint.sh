#!/bin/sh
# Start aimm as the unprivileged `aimm` user.
#
# Started as root (the default), this
#   - gives the `aimm` user the PUID/PGID you ask for (default 1000:1000), so that files in the
#     data folder belong to your user on the host,
#   - makes the data folder (/data) and aimm's installation (/opt/aimm) writable by that user,
# and then runs supervisord as `aimm`. Started as another user (`docker run --user`, `user:` in
# Compose), it runs supervisord as that user, and the data folder must be writable by it.
set -eu

DATA=/data

if [ "$(id -u)" = 0 ]; then
    PUID=${PUID:-1000}
    PGID=${PGID:-1000}
    # numbers other than 0, which would make the `aimm` user root
    for id in "$PUID" "$PGID"; do
        case "$id" in '' | *[!0-9]*) id=0 ;; esac
        if [ "$id" -eq 0 ]; then
            echo "aimm: PUID and PGID must be user and group IDs other than 0 (got $PUID:$PGID)." >&2
            exit 1
        fi
    done
    if [ "$(id -g aimm)" != "$PGID" ]; then
        groupmod -o -g "$PGID" aimm
    fi
    if [ "$(id -u aimm)" != "$PUID" ]; then
        usermod -o -u "$PUID" aimm
    fi
    # a container started without CAP_CHOWN (e.g. cap_drop: ALL) cannot do this; aimm then
    # uses a home folder in /tmp
    home=/home/aimm
    if ! chown aimm:aimm "$home"; then
        home=/tmp/aimm-home
    fi

    # aimm's installation belongs to the `aimm` user, so that the web UI can install plugins;
    # follow a new PUID/PGID (a no-op on later starts)
    for dir in /opt/aimm /opt/ms-playwright; do
        if [ -n "$(find "$dir" \( ! -uid "$PUID" -o ! -gid "$PGID" \) -print -quit)" ]; then
            chown -R -h "$PUID:$PGID" "$dir" ||
                echo "aimm: could not give $dir to user $PUID:$PGID; plugins cannot be installed." >&2
        fi
    done

    # The directory may already belong to this user while files in it do not. Inspect the
    # contents too, and only chown entries that need it.
    # Do not follow symlinks into files outside the data directory.
    if [ -n "$(find "$DATA/" \( ! -uid "$PUID" -o ! -gid "$PGID" \) -print -quit)" ]; then
        echo "aimm: giving the data folder to user $PUID:$PGID"
        if ! find "$DATA/" \( ! -uid "$PUID" -o ! -gid "$PGID" \) \
            -exec chown -h "$PUID:$PGID" {} +; then
            # NFS with root_squash, SMB and some NAS shares refuse chown but may still let
            # aimm write; stop only if it cannot
            if [ -n "$(setpriv --reuid=aimm --regid=aimm --init-groups \
                find "$DATA/" ! -writable -print -quit 2>/dev/null || echo unreadable)" ]; then
                echo "aimm: user $PUID:$PGID cannot write everything in $DATA, and its owner" \
                    "cannot be changed here. Fix its permissions on the host." >&2
                exit 1
            fi
            echo "aimm: could not change the owner of some files in $DATA;" \
                "continuing because user $PUID:$PGID can write them." >&2
        fi
    fi
    # supervisord sends aimm's output to the container log by opening /dev/fd/1 and /dev/fd/2,
    # which must belong to aimm. Without CAP_CHOWN, send the output through a pipe that aimm
    # creates (tini -g passes stop signals on to supervisord behind it).
    if chown aimm:aimm "/proc/$$/fd/1" "/proc/$$/fd/2"; then
        run='mkdir -p "$HOME" && exec "$@"'
    else
        # on stop, only supervisord acts; the shell and cat wait for it to finish
        run='mkdir -p "$HOME" && trap : TERM INT && "$@" 2>&1 | (trap "" TERM INT; exec cat)'
    fi
    # tini runs as aimm too: without CAP_KILL, root cannot signal aimm's processes
    exec setpriv --reuid=aimm --regid=aimm --init-groups env HOME="$home" \
        /usr/bin/tini -g -- sh -c "$run" aimm-entrypoint "$@"
fi

if [ ! -w "$DATA/" ]; then
    echo "aimm: user $(id -u):$(id -g) cannot write the data folder $DATA." \
        "Give it to this user on the host (chown -R $(id -u):$(id -g) <folder>)," \
        "or start the container as root and set PUID and PGID." >&2
    exit 1
fi
if [ ! -w "$HOME" ]; then
    export HOME=/tmp/aimm-home
    mkdir -p "$HOME"
fi
exec /usr/bin/tini -g -- "$@"
