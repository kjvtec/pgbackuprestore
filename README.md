# pgbackuprestore

Small Windows GUI (Python / tkinter) for PostgreSQL:

- **Backup** a remote database (e.g. AWS Aurora) with `pg_dump` — read-only on the source, shows progress %, file size and SHA-256.
- **Restore** a custom-format dump into the **local** PostgreSQL only (creates the user and database, runs `pg_restore`).
- **Local DB** tab: list and delete databases on the local server (typed confirmation, system databases protected).
- **Compare** tab: compare table list, column counts and exact row counts between the remote database and the local copy; export to CSV.
- Version checks (client tools vs server vs dump file), VPN reachability warning, and a one-click PostgreSQL install via `winget` if the tools are missing.

All write operations refuse any host other than this machine, so the remote server can never be modified.

## Requirements
- Windows, Python 3.10+ (tkinter included), PostgreSQL client tools (`psql`, `pg_dump`, `pg_restore`) — the app can install PostgreSQL for you.

## Run
```powershell
python PgRestoreUI.py
```
(or double-click `Run_PgRestoreUI.bat`)

## Code layout
`PgRestoreUI.py` starts the app; `pgtool/` holds one module per tab (backup, restore, localdb, compare), plus install, vpn, config and shared helpers.

## Build an exe
```powershell
python -m pip install pyinstaller
python -m PyInstaller --onefile --noconsole --name PgBackupRestore_v2.2 PgRestoreUI.py
```

## Notes
- No host names, users or passwords are stored in the code. Enter them in the app; passwords are never saved.
- Dump files contain real data. Do not commit them (they are in `.gitignore`).
- See `Update_Log.txt` for the version history (Thai).
