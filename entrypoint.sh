#!/bin/sh
# danysh all-in-one entrypoint: geo sidecar (unprivileged, loopback only)
# in the background, nginx in the foreground as PID 1's child.
su -s /bin/sh nobody -c "exec python3 /geo.py" &
exec nginx -g "daemon off;"
