#!/bin/sh
# Staging-only unprivileged launcher. The privileged service never uses this.
[ "$#" -eq 1 ] || exit 20
case "$1" in
    probe) exec /usr/bin/python3 -I -B /usr/local/libexec/scanmeet-tls-stage-provider.py probe ;;
    renew) exec /usr/bin/python3 -I -B /usr/local/libexec/scanmeet-tls-stage-provider.py renew ;;
    *) exit 20 ;;
esac
