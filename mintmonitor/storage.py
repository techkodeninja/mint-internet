"""SQLite history. Per-operation connections allow concurrent polling and HTTP readers."""
import json
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path

class Storage:
    def __init__(self, path):
        self.path = path
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript("""
            CREATE TABLE IF NOT EXISTS samples (
              id INTEGER PRIMARY KEY, connection TEXT NOT NULL, ts REAL NOT NULL,
              data TEXT NOT NULL);
            CREATE INDEX IF NOT EXISTS sample_lookup ON samples(connection, ts DESC);
            CREATE INDEX IF NOT EXISTS sample_retention ON samples(ts);
            CREATE TABLE IF NOT EXISTS events (
              id INTEGER PRIMARY KEY, connection TEXT NOT NULL, ts REAL NOT NULL,
              kind TEXT NOT NULL, message TEXT NOT NULL);
            CREATE INDEX IF NOT EXISTS event_lookup ON events(connection, ts DESC);
            CREATE TABLE IF NOT EXISTS speeds (
              id INTEGER PRIMARY KEY, connection TEXT NOT NULL, ts REAL NOT NULL, data TEXT NOT NULL);
            CREATE INDEX IF NOT EXISTS speed_lookup ON speeds(connection, ts DESC);
            CREATE TABLE IF NOT EXISTS speed_settings (connection TEXT PRIMARY KEY, data TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS ddns (connection TEXT NOT NULL,target TEXT NOT NULL,ip TEXT NOT NULL,ts REAL NOT NULL,ok INTEGER NOT NULL,PRIMARY KEY(connection,target));
            """)

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def record(self, table, connection, data, ts=None):
        if table not in ("samples", "speeds"):
            raise ValueError("unknown table")
        with self.connect() as db:
            db.execute(f"INSERT INTO {table}(connection,ts,data) VALUES(?,?,?)",
                       (connection, time.time() if ts is None else ts, json.dumps(data, allow_nan=False)))

    def series(self, table, connection, since=0, limit=1000):
        if table not in ("samples", "speeds"):
            raise ValueError("unknown table")
        with self.connect() as db:
            rows = db.execute(f"SELECT ts,data FROM {table} WHERE connection=? AND ts>=? "
                              "ORDER BY ts DESC,id DESC LIMIT ?", (connection, since, limit)).fetchall()
        return [{"ts": row["ts"], **json.loads(row["data"])} for row in reversed(rows)]

    def latest(self, table, connection):
        rows = self.series(table, connection, limit=1)
        return rows[0] if rows else None

    def uptime(self, connection, since):
        with self.connect() as db:
            row = db.execute("SELECT COUNT(*) AS n, AVG(CASE WHEN json_extract(data,'$.online') "
                             "THEN 1.0 ELSE 0.0 END) AS fraction FROM samples WHERE connection=? AND ts>=?",
                             (connection, since)).fetchone()
        return {"samples": row["n"], "percent": round(row["fraction"] * 100, 2) if row["n"] else None}

    def event(self, connection, kind, message, ts=None):
        with self.connect() as db:
            db.execute("INSERT INTO events(connection,ts,kind,message) VALUES(?,?,?,?)",
                       (connection, time.time() if ts is None else ts, kind, message))

    def events(self, connection, limit=100):
        with self.connect() as db:
            rows = db.execute("SELECT ts,kind,message FROM events WHERE connection=? ORDER BY ts DESC,id DESC LIMIT ?",
                              (connection, limit)).fetchall()
        return [dict(row) for row in rows]

    def prune(self, retention_days):
        cutoff = time.time() - retention_days * 86400
        with self.connect() as db:
            for table in ("samples", "events", "speeds"):
                db.execute(f"DELETE FROM {table} WHERE ts<?", (cutoff,))

    def last_ip(self, connection):
        with self.connect() as db:
            row = db.execute("SELECT json_extract(data,'$.public_ip') AS ip FROM samples "
                             "WHERE connection=? AND json_extract(data,'$.public_ip') IS NOT NULL "
                             "ORDER BY ts DESC,id DESC LIMIT 1", (connection,)).fetchone()
        return row["ip"] if row else None


    def ddns(self,connection,target):
        with self.connect() as db:
            row=db.execute("SELECT ip,ts,ok FROM ddns WHERE connection=? AND target=?",(connection,target)).fetchone()
        return dict(row) if row else None

    def record_ddns(self,connection,target,ip,ok):
        with self.connect() as db:
            db.execute("INSERT INTO ddns(connection,target,ip,ts,ok) VALUES(?,?,?,?,?) "
                       "ON CONFLICT(connection,target) DO UPDATE SET ip=excluded.ip,ts=excluded.ts,ok=excluded.ok",
                       (connection,target,ip,time.time(),int(ok)))

    def speed_settings(self, connection):
        with self.connect() as db:
            row = db.execute("SELECT data FROM speed_settings WHERE connection=?",(connection,)).fetchone()
        return json.loads(row["data"]) if row else None

    def save_speed_settings(self, connection, data):
        with self.connect() as db:
            db.execute("INSERT INTO speed_settings(connection,data) VALUES(?,?) ON CONFLICT(connection) DO UPDATE SET data=excluded.data",
                       (connection,json.dumps(data,allow_nan=False)))
