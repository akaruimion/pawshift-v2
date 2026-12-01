"""SQLite persistence for the contextual pipeline."""

from contextlib import closing
import hashlib
import json
from pathlib import Path
import re
import sqlite3

from . import pawalert, pawjournal

DATABASE = Path(__file__).resolve().parents[1] / "data" / "pawshift.db"
ORIGINS = ("real_owned_video", "real_public_video", "simulated")
CONTEXTS = ("unknown", "alone_verified", "human_present_reported")

SCHEMA = """
CREATE TABLE IF NOT EXISTS v2_dogs (
    dog_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    profile_kind TEXT NOT NULL CHECK (profile_kind IN ('real','simulated'))
);
CREATE TABLE IF NOT EXISTS v2_recordings (
    recording_id TEXT PRIMARY KEY,
    dog_id TEXT NOT NULL REFERENCES v2_dogs(dog_id),
    video_hash TEXT NOT NULL,
    source_video TEXT NOT NULL,
    origin TEXT NOT NULL,
    context TEXT NOT NULL,
    camera TEXT NOT NULL,
    recorded_at TEXT,
    ended_at TEXT,
    timezone TEXT,
    imported_at TEXT NOT NULL,
    model TEXT NOT NULL,
    adaptation TEXT NOT NULL,
    analysis TEXT NOT NULL,
    UNIQUE(video_hash)
);
CREATE INDEX IF NOT EXISTS v2_recordings_history
ON v2_recordings(dog_id, origin, context, camera, timezone, recorded_at);
CREATE TABLE IF NOT EXISTS v2_events (
    recording_id TEXT NOT NULL REFERENCES v2_recordings(recording_id),
    event_no INTEGER NOT NULL,
    offset_seconds REAL NOT NULL,
    observed_at TEXT,
    activity TEXT NOT NULL,
    region TEXT NOT NULL,
    payload TEXT NOT NULL,
    PRIMARY KEY(recording_id, event_no)
);
CREATE TABLE IF NOT EXISTS v2_evidence (
    recording_id TEXT NOT NULL REFERENCES v2_recordings(recording_id),
    window_no INTEGER NOT NULL,
    image BLOB NOT NULL,
    PRIMARY KEY(recording_id, window_no)
);
"""


def connect(path=DATABASE):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path, timeout=30)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys=ON")
    try:
        connection.executescript(SCHEMA)
    except BaseException:
        connection.close()
        raise
    return connection


def sha256_file(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def create_dog(connection, dog_id, name, kind="real"):
    name = name.strip()
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,63}", dog_id) or not 1 <= len(name) <= 80:
        raise ValueError("Provide a name and a profile ID using lowercase letters, numbers, underscores or hyphens.")
    with connection:
        connection.execute("INSERT OR IGNORE INTO v2_dogs VALUES (?, ?, ?)", (dog_id, name, kind))
        dog = get_dog(connection, dog_id)
        if dog["name"] != name or dog["profile_kind"] != kind:
            raise ValueError("That profile ID already belongs to another profile. Select it or choose a different ID.")
    return dog


def get_dog(connection, dog_id):
    dog = connection.execute("SELECT * FROM v2_dogs WHERE dog_id=?", (dog_id,)).fetchone()
    if dog is None:
        raise ValueError(f"No dog profile has the ID {dog_id!r}.")
    return dict(dog)


def list_dogs(connection):
    return [dict(row) for row in connection.execute("SELECT * FROM v2_dogs ORDER BY name, dog_id")]


def existing_import(connection, video_hash, dog_id, origin):
    row = connection.execute(
        "SELECT recording_id, dog_id, origin FROM v2_recordings WHERE video_hash=?", (video_hash,)
    ).fetchone()
    if row and (row["dog_id"] != dog_id or row["origin"] != origin):
        raise ValueError("This exact video was already imported under a different dog or source type.")
    return row["recording_id"] if row else None


def store(connection, recording, result, evidence=()):
    """Call inside the same transaction as the historical comparison."""
    payload = json.dumps(result, ensure_ascii=False)
    connection.execute(
        """INSERT INTO v2_recordings VALUES (
           :recording_id, :dog_id, :video_hash, :source_video, :origin, :context, :camera,
           :recorded_at, :ended_at, :timezone, :imported_at, :model, :adaptation, :analysis
        )""", {**recording, "analysis": payload},
    )
    connection.executemany(
        "INSERT INTO v2_events VALUES (?, ?, ?, ?, ?, ?, ?)",
        [(recording["recording_id"], event["event_no"], event["start_seconds"],
          event["observed_at"], event["activity"], event["region"],
          json.dumps(event, ensure_ascii=False)) for event in result["events"]],
    )
    connection.executemany(
        "INSERT INTO v2_evidence VALUES (?, ?, ?)",
        [(recording["recording_id"], window_no, image) for window_no, image in evidence],
    )


def evidence_windows(connection, recording_id):
    return {row[0] for row in connection.execute(
        "SELECT window_no FROM v2_evidence WHERE recording_id=?", (recording_id,)
    )}


def evidence_image(connection, dog_id, recording_id, window_no):
    row = connection.execute(
        """SELECT image FROM v2_evidence JOIN v2_recordings USING (recording_id)
           WHERE dog_id=? AND recording_id=? AND window_no=?""",
        (dog_id, recording_id, window_no),
    ).fetchone()
    return row[0] if row else None


def load(connection, dog_id, recording_id):
    row = connection.execute(
        "SELECT analysis FROM v2_recordings WHERE recording_id=? AND dog_id=?", (recording_id, dog_id),
    ).fetchone()
    if row is None:
        raise ValueError("Recording was not found for this dog.")
    result = json.loads(row["analysis"])
    dog, recording = result["dog"], result["recording"]
    events, comparison = result["events"], result["comparison"]
    result["alerts"] = pawalert.alerts_for(recording, dog, events, comparison)
    result["report"] = pawjournal.make_report(dog, recording, result["coverage"], events,
                                              comparison, result["alerts"])
    return result


def list_recordings(connection, dog_id, limit=100):
    rows = connection.execute(
        """SELECT recording_id, source_video, origin, recorded_at, imported_at
        FROM v2_recordings WHERE dog_id=? ORDER BY imported_at DESC LIMIT ?""", (dog_id, limit)
    )
    return [dict(row) for row in rows]


def history(connection, recording):
    rows = connection.execute(
        """SELECT e.payload FROM v2_recordings r JOIN v2_events e USING (recording_id)
        WHERE r.dog_id=:dog_id AND r.origin=:origin AND r.context=:context AND r.camera=:camera
          AND r.timezone=:timezone AND r.model=:model AND r.adaptation=:adaptation
          AND r.ended_at <= :recorded_at AND r.recording_id <> :recording_id
          AND e.observed_at IS NOT NULL
        ORDER BY e.observed_at, r.recording_id, e.event_no""", recording,
    )
    return [json.loads(row["payload"]) for row in rows]


def read_result(dog_id, recording_id, database=DATABASE):
    with closing(connect(database)) as connection:
        return load(connection, dog_id, recording_id)
