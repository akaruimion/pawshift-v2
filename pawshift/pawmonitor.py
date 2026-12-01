"""Analyze, compare, store and report on one uploaded recording."""

from contextlib import closing
from datetime import datetime, timedelta, timezone as utc
import hashlib
import json
from pathlib import Path
from tempfile import NamedTemporaryFile
from time import perf_counter
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from . import pawalert, pawjournal, pawmemory, pawpattern, pawsense, video


class AnalysisError(ValueError):
    def __init__(self, windows):
        self.windows = windows
        first_error = next((window["error"] for window in windows if "error" in window), "No valid responses.")
        super().__init__(f"No sampled window could be analyzed. Check that the local Ollama model is running. {first_error}")


def as_utc(value):
    return value.astimezone(utc.utc).isoformat(timespec="microseconds")


def recording_metadata(dog_id, digest, name, duration, origin, context, camera,
                       recorded_at, timezone):
    if origin not in pawmemory.ORIGINS or context not in pawmemory.CONTEXTS:
        raise ValueError("Unknown footage source or monitoring context.")
    camera = camera.strip().casefold()
    if len(camera) > 80:
        raise ValueError("Use a camera label of 80 characters or fewer.")
    if recorded_at:
        try:
            stamp = datetime.fromisoformat(recorded_at)
            ZoneInfo(timezone)
        except (ValueError, TypeError, ZoneInfoNotFoundError) as exc:
            raise ValueError("Use an ISO recording time with an offset and a valid IANA time zone.") from exc
        if stamp.utcoffset() is None:
            raise ValueError("The verified start time must include a UTC offset.")
        stamp = stamp.astimezone(utc.utc)
    else:
        stamp = None
    recording_id = hashlib.sha256(f"{dog_id}:{digest}".encode()).hexdigest()
    return {
        "recording_id": recording_id, "dog_id": dog_id, "video_hash": digest,
        "source_video": name, "origin": origin, "context": context, "camera": camera,
        "recorded_at": as_utc(stamp) if stamp else None,
        "ended_at": as_utc(stamp + timedelta(seconds=duration)) if stamp else None,
        "timezone": timezone if stamp else None, "imported_at": as_utc(datetime.now(utc.utc)),
        "model": pawsense.MODEL if origin != "simulated" else "scripted_fixture",
        "adaptation": pawsense.ADAPTATION,
    }


def event_from_observation(recording, timestamps, observation, number, window_no):
    observation = pawsense.interpreted(observation)
    evidence = sorted(
        ({"frame": item["frame"], "cue": item["cue"].replace("_", " "),
          "timestamp_seconds": timestamps[item["frame"] - 1]}
         for item in observation["evidence"]), key=lambda item: item["timestamp_seconds"],
    )
    start = evidence[0]["timestamp_seconds"]
    recording_start = recording["recorded_at"]
    observed_at = as_utc(datetime.fromisoformat(recording_start) + timedelta(seconds=start)) if recording_start else None
    return {
        **observation, "recording_id": recording["recording_id"], "dog_id": recording["dog_id"],
        "origin": recording["origin"], "event_no": number, "window_no": window_no,
        "start_seconds": start, "end_seconds": evidence[-1]["timestamp_seconds"],
        "observed_at": observed_at, "evidence": evidence,
    }


def finalize(database, dog, recording, coverage, windows, events, evidence=()):
    expected_kind = "simulated" if recording["origin"] == "simulated" else "real"
    if dog["profile_kind"] != expected_kind or recording["dog_id"] != dog["dog_id"]:
        raise ValueError("Recording provenance and dog profile must agree.")
    with closing(pawmemory.connect(database)) as connection, connection:
        # Serialize the duplicate check and comparison with concurrent imports.
        connection.execute("BEGIN IMMEDIATE")
        existing = pawmemory.existing_import(connection, recording["video_hash"], dog["dog_id"], recording["origin"])
        if existing:
            return pawmemory.load(connection, dog["dog_id"], existing), False
        comparison = pawpattern.compare(recording, events, pawmemory.history(connection, recording))
        alerts = pawalert.alerts_for(recording, dog, events, comparison)
        report = pawjournal.make_report(dog, recording, coverage, events, comparison, alerts)
        result = {
            "dog": dog, "recording": recording, "coverage": coverage, "windows": windows,
            "events": events, "comparison": comparison, "alerts": alerts, "report": report,
        }
        pawmemory.store(connection, recording, result, evidence)
    return result, True


def run_monitoring(path, dog_id, *, database=pawmemory.DATABASE, origin="real_owned_video",
                   context="unknown", camera="", recorded_at=None, timezone="America/New_York",
                   source_name=None, analyzer=pawsense.analyze, progress=None,
                   save_evidence=False, finishing=None):
    started = perf_counter()
    path = Path(path)
    if origin not in pawmemory.ORIGINS[:2]:
        raise ValueError("Video imports require a real footage source.")
    if not path.is_file() or not path.stat().st_size:
        raise ValueError("Select a non-empty video file.")
    # Validate time and context before inference. Fill in the clip duration after sampling.
    digest = pawmemory.sha256_file(path)
    recording = recording_metadata(dog_id, digest, Path(source_name or path.name).name,
                                   0, origin, context, camera, recorded_at, timezone)
    with closing(pawmemory.connect(database)) as connection:
        dog = pawmemory.get_dog(connection, dog_id)
        if dog["profile_kind"] != "real":
            raise ValueError("Real footage requires a real dog profile.")
        existing = pawmemory.existing_import(connection, digest, dog_id, origin)
        if existing:
            return pawmemory.load(connection, dog_id, existing), False

    metadata, samples = video.sample(path)
    if recording["recorded_at"]:
        recording["ended_at"] = as_utc(datetime.fromisoformat(recording["recorded_at"])
                                      + timedelta(seconds=metadata["duration_seconds"]))
    windows, events = [], []
    for window_no, window in enumerate(samples, 1):
        if progress:
            progress(window_no, len(samples))
        analysis = analyzer(window)
        windows.append({"window_no": window_no, "sample_timestamps_seconds": window.timestamps,
                        "missing_frames": window.missing_frames, **analysis})
        observation = analysis.get("observation")
        if observation and observation["dog_visible"]:
            events.append(event_from_observation(recording, window.timestamps, observation, len(events) + 1, window_no))
        if (window_no == 1 and len(analysis.get("attempts", [])) == 1
                and analysis.get("error", "").startswith(("Connection", "Connect", "ReadTimeout"))):
            raise AnalysisError(windows)
    successful = [window for window in windows if window["status"] == "success"]
    if not successful:
        raise AnalysisError(windows)
    if pawmemory.sha256_file(path) != digest:
        raise ValueError("The video changed during analysis. Import the finished file again.")
    coverage = {
        **metadata, "planned_windows": len(samples), "analyzed_windows": len(successful),
        "failed_windows": len(samples) - len(successful),
        "decoded_frames": sum(len(window.timestamps) for window in samples),
        "missing_frames": sum(window.missing_frames for window in samples),
        "analyzed_frames": sum(len(window["sample_timestamps_seconds"]) for window in successful),
        "analyzed_timestamps_seconds": [window["sample_timestamps_seconds"] for window in successful],
        "elapsed_seconds": round(perf_counter() - started, 3),
    }
    if finishing:
        finishing()
    evidence = [(event["window_no"], samples[event["window_no"] - 1].image) for event in events
                if save_evidence and samples[event["window_no"] - 1].image]
    return finalize(database, dog, recording, coverage, windows, events, evidence)


def atomic_write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as stream:
        temporary = Path(stream.name)
        try:
            stream.write(value)
        except BaseException:
            stream.close()
            temporary.unlink(missing_ok=True)
            raise
    try:
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def export_result(result, directory):
    directory = Path(directory)
    stem = f"{result['dog']['dog_id']}-{result['recording']['recording_id'][:12]}"
    json_path = directory / f"{stem}.json"
    report_path = directory / f"{stem}.md"
    atomic_write(json_path, json.dumps(result, ensure_ascii=False, indent=2) + "\n")
    atomic_write(report_path, pawjournal.markdown(result))
    return json_path, report_path
