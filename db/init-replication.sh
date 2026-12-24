#!/bin/bash
# Allow streaming replication from any Docker-network host.
echo "host replication replicator all md5" >> "$PGDATA/pg_hba.conf"
pg_ctl reload
