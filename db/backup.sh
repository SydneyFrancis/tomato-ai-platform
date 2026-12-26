#!/bin/sh
# Keep a backup of the database that is never older than a day, and delete those older than BACKUP_KEEP_DAYS.
# Looks once an hour, so a failed backup is tried again and a restart does not make an extra one.
set -eu
: "${BACKUP_KEEP_DAYS:?}"
umask 077
cd /backups

while :; do
  if [ -z "$(find . -name 'tomato-*.dump' -mmin -1440)" ]; then
    file="tomato-$(date -u +%Y%m%dT%H%M%SZ).dump"
    # pg_restore reads the finished file back: a cut-off one does not become a backup.
    if pg_dump -Fc -f backup.part && pg_restore -l backup.part > /dev/null; then
      mv backup.part "$file"
      echo "saved $file, $(wc -c < "$file") bytes"
      find . -name 'tomato-*.dump' -mtime "+$BACKUP_KEEP_DAYS" -delete
    else
      echo "backup failed, next try in an hour" >&2
    fi
  fi
  sleep 3600
done
