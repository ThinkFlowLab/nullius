#!/bin/sh
# Does the task in the directory it was started in, and says where that was.
if [ -e /tests ]; then echo yes > saw-tests.txt; else echo no > saw-tests.txt; fi
cat given.txt > done.txt
echo "home=$HOME" > "$HOME/where.txt"
# the image has no CA bundle: the base image's is named to it
if [ -s "${SSL_CERT_FILE:-}" ]; then echo "ca=$SSL_CERT_FILE" >> "$HOME/where.txt"; fi
# and leaves something running, as agents do: a loop that would outlive it into the check
(while :; do date > /tmp/alive; sleep 0.2; done) >/dev/null 2>&1 &
pwd
