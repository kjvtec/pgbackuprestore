"""PgTool - small GUI for PostgreSQL backup (from AWS/any server), restore (to THIS machine),
managing local databases and comparing AWS vs local data.

Tabs
  1 Backup  : pg_dump from a remote server (e.g. Aurora) to a local file. Read-only on the source.
  2 Restore : pg_restore a custom-format dump into the LOCAL PostgreSQL only.
  3 Local DB: list / delete databases on the LOCAL PostgreSQL only.
  4 Compare : compare table list, column counts and exact row counts: AWS vs local (read-only both sides).
Top bar     : detects PostgreSQL client tools and can download + install them (winget).
All write operations refuse any host other than this machine, so AWS can never be modified.

Start here; the code is in the pgtool folder.
"""
from pgtool.app import App

if __name__ == "__main__":
    App().mainloop()
