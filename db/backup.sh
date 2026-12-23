#!/bin/sh
# Dump the database once a day. An unfinished dump never replaces a good one.
# Restore into an empty database: pg_restore --exit-on-error -d <url> <file>
set -u

while true; do
  file="/backups/tomato-$(date +%a).dump"
  if pg_dump -Fc -h postgres -U tomato_owner -f "$file.part" tomato; then
    mv "$file.part" "$file"
    echo "saved $file"
  else
    echo "backup failed, keeping the previous $file" >&2
  fi
  sleep 86400
done
