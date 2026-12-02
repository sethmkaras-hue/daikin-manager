"""Operator backup and offline restore commands."""
import argparse
import os
import sqlite3
import tempfile
from pathlib import Path

from .config import data_dir
from .database import backup, initialize, lock


def restore(source):
    destination = data_dir() / "monitor.sqlite"
    # Run with all three units stopped. Opening WAL files during replacement is unsafe.
    with lock("controller"), lock("health"), lock("control"):
        with tempfile.NamedTemporaryFile(dir=data_dir(), delete=False) as file:
            temporary = Path(file.name)
        try:
            origin = sqlite3.connect(source.resolve().as_uri() + "?mode=ro", uri=True)
            target = sqlite3.connect(temporary)
            try:
                if origin.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                    raise ValueError("Invalid backup database")
                if origin.execute("PRAGMA user_version").fetchone()[0] != 1:
                    raise ValueError("Unsupported backup schema")
                origin.backup(target)
                target.execute("PRAGMA journal_mode=DELETE")
                # A restored database must be explicitly re-armed.
                target.execute("UPDATE state SET value=json_set(value,'$.enabled',json('false')) WHERE key='settings'")
                target.execute("DELETE FROM state WHERE key IN ('controller_running','failsafe','controller_heartbeat')")
                target.execute("UPDATE faults SET resolved=unixepoch() WHERE code='failsafe' AND resolved IS NULL")
                target.commit()
            finally:
                target.close()
                origin.close()
            if destination.exists():
                backup(destination.with_name("before-restore-" + temporary.name + ".sqlite"))
            for suffix in ("-wal", "-shm"):
                destination.with_name(destination.name + suffix).unlink(missing_ok=True)
            os.replace(temporary, destination)
        finally:
            temporary.unlink(missing_ok=True)
    initialize()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=("backup", "restore"))
    parser.add_argument("path", type=Path)
    args = parser.parse_args()
    (backup if args.operation == "backup" else restore)(args.path)
