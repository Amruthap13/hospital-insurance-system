#!/bin/bash
# Row count of every application table plus a checksum of the document storage, for backup/restore verification.
export MSYS_NO_PATHCONV=1
docker exec carebridge-p10test-db-1 sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -At -c "
select table_name, (xpath('"'"'/row/c/text()'"'"', query_to_xml(format('"'"'select count(*) as c from %I'"'"', table_name), false, true, '"'"''"'"')))[1]::text
from information_schema.tables where table_schema = '"'"'public'"'"' and table_type = '"'"'BASE TABLE'"'"' order by 1"'
echo "storage: $(docker exec carebridge-p10test-backend-1 sh -c 'cd /app/storage && find . -type f | sort | xargs -r sha256sum | sha256sum | cut -c1-16; find . -type f | wc -l')" | tr '\n' ' '; echo
