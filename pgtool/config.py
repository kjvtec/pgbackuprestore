"""Constants and default values. The only file that holds environment specific values."""
import os
import re
import subprocess


NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
LOCAL_HOSTS = ("localhost", "127.0.0.1", "::1")
IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
HOME = os.path.expanduser("~")
FOLDER_FILE = os.path.join(HOME, ".pgbackuprestore_folders.txt")   # folders that backups were saved to
PROTECTED_DBS = {"postgres", "template0", "template1", "rdsadmin"}
SEP = "\x1f"


# AWS servers offered by the two backup tabs
DEFAULT_AWS_HOST = ""   # e.g. your-cluster.cluster-xxxxxxxx.<region>.rds.amazonaws.com
SIT_HOST = ""   # server of the "Backup SIT" tab
BACKUP_USER = ""
BACKUP_DB = "mydb"


# defaults for the database created on this machine by Restore
LOCAL_DB_USER = "appuser"
LOCAL_DB_PASSWORD = ""
LOCAL_DB = "mydb"


# the two backup sources; the key is the prefix of that tab's variables
ENVS = {"b": {"name": "DEV", "color": "#1565c0"},
        "s": {"name": "SIT", "color": "#c62828"}}


COMPARE_SQL = """
select n.nspname, c.relname,
  (select count(*) from pg_attribute a where a.attrelid = c.oid and a.attnum > 0 and not a.attisdropped),
  (xpath('/row/c/text()', query_to_xml(format('select count(*) as c from %I.%I', n.nspname, c.relname),
                                       false, true, '')))[1]::text
from pg_class c join pg_namespace n on n.oid = c.relnamespace
where c.relkind in ('r', 'p')
  and n.nspname not in ('pg_catalog', 'information_schema')
  and n.nspname !~ '^pg_(toast|temp)'
order by 1, 2
"""
