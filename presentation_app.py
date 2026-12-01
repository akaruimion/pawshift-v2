"""PawShift's local classroom dashboard, backed by the real monitoring pipeline."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager, closing
from datetime import datetime
from hashlib import sha256
import logging
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from threading import BoundedSemaphore, Lock
from time import perf_counter
from uuid import uuid4
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.responses import FileResponse, JSONResponse, Response
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from pawshift import pawalert, pawjournal, pawmemory, pawmonitor, pawpattern, pawtalk

ROOT = Path(__file__).resolve().parent
UI = ROOT / "presentation_ui"
FORMATS = {".mp4", ".mov", ".avi", ".webm"}
MAX_UPLOAD = 400 * 1024 * 1024
LOGGER = logging.getLogger("pawshift.presentation")
TITLE = {"bowl_interaction": "At the bowl", "surface_scratching": "Scratching a surface",
         "entrance_attention": "Watching the entrance", "window_attention": "At the window",
         "other": "Visible activity", "unknown": "Activity unclear"}


def shown_time(stamp, seconds, zone):
    if stamp:
        result = datetime.fromisoformat(stamp).astimezone(ZoneInfo(zone))
        if result.date().isoformat() != stamp[:10]:
            return result.strftime("%b %d, %I:%M:%S %p").replace(", 0", ", ")
        return result.strftime("%I:%M:%S %p").lstrip("0")
    whole = int(seconds)
    hours, remainder = divmod(whole, 3600)
    minutes, second = divmod(remainder, 60)
    return f"{hours:02}:{minutes:02}:{second:02}" if hours else f"{minutes:02}:{second:02}"


def selected_report(result, example):
    if not example:
        return result
    if not re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", example):
        raise ValueError("Choose a valid time for the example routine.")
    recording, events, dog = (result[key] for key in ("recording", "events", "dog"))
    comparison = pawpattern.compare_example(recording, events, example)
    alerts = pawalert.alerts_for(recording, dog, events, comparison)
    report = pawjournal.make_report(dog, recording, result["coverage"], events, comparison, alerts)
    return {**result, "comparison": comparison, "alerts": alerts, "report": report}


def viewer(result, evidence_windows):
    recording, dog, comparison = (result[key] for key in ("recording", "dog", "comparison"))
    report = result["report"]
    events = {event["event_no"]: event for event in result["events"]}
    decisions = {item["event_no"]: item["status"] for item in comparison["comparisons"]}
    alerts = {number: alert for alert in result["alerts"] for number in alert["event_numbers"]}
    timeline = []
    for number, event in events.items():
        alert = alerts.get(number)
        if alert and alert["event_numbers"][0] != number:
            continue
        activity = event["activity"]
        status = ("unusual" if alert else "routine" if decisions.get(number) == "consistent_with_history"
                  else "unclear" if activity == "unknown" or event["strength"] == "limited" else "observed")
        key = (activity, event["region"], event["location"].casefold(), status)
        if (not alert and timeline and timeline[-1]["key"] == key
                and event["start_seconds"] - timeline[-1]["last"] <= 8):
            timeline[-1]["last"] = event["end_seconds"]
            note = event["description"]
            if note not in timeline[-1]["details"]:
                timeline[-1]["details"].append(note)
            continue
        title = TITLE.get(activity, pawjournal.human(activity).capitalize())
        if activity == "surface_scratching" and event["region"] == "feeding_area":
            title = "Scratching near the feeding area"
        timeline.append({"key": key, "last": event["end_seconds"], "status": status, "title": title,
                        "time": shown_time(event["observed_at"], event["start_seconds"], recording["timezone"]),
                        "details": [event["description"]], "objects": [pawjournal.human(item) for item in event["objects"]],
                        "location": event["location"]})
    alerts_for_view = []
    for alert in result["alerts"]:
        # The card uses the first available contact sheet from the consolidated event.
        window = next((events[number]["window_no"] for number in alert["event_numbers"]
                       if events[number]["window_no"] in evidence_windows), None)
        image = f"/api/recordings/{dog['dog_id']}/{recording['recording_id']}/evidence/{window}" if window else None
        alerts_for_view.append({
            "time": shown_time(alert["observed_at"], alert["first_sample_seconds"], recording["timezone"]),
            "title": ("Scratching near the feeding area"
                      if alert["activity"] == "surface_scratching" and alert["region"] == "feeding_area"
                      else TITLE.get(alert["activity"], pawjournal.human(alert["activity"]).capitalize())),
            "description": " ".join(dict.fromkeys(alert["observed_events"])),
            "why": alert["why"], "hypothesis": alert["hypothesis"], "action": alert["suggested_action"],
            "image": image,
        })
    comparable = comparison["status"] != "insufficient_history"
    covered = result["coverage"]
    time_note = ("Times reflect the verified recording clock." if recording["recorded_at"]
                 else "Times are measured from the start of the clip.")
    count = covered["analyzed_windows"]
    coverage = f"{count} sampled {'moment' if count == 1 else 'moments'} · {pawjournal.offset(covered['duration_seconds'])} recording. "
    coverage += "Activity between samples may be missed. " + time_note
    return {
        "dog": dog["name"], "dog_id": dog["dog_id"], "recording_id": recording["recording_id"],
        "file": recording["source_video"], "coverage": coverage, "example": comparison.get("example_time"),
        "reason": comparison["reason"], "observed": sum(item["key"][0] != "unknown" for item in timeline),
        "routine": sum(item["status"] == "routine" for item in timeline) if comparable else None,
        "unusual": len(alerts_for_view) if comparable else None,
        "timeline": [{key: value for key, value in item.items() if key not in {"key", "last"}} for item in timeline],
        "alerts": alerts_for_view, "summary": report["summary"] if result["events"] else
        "A dog could not be identified in the sampled moments.",
        "recommendations": list(dict.fromkeys([*report["recommendations"], report["tomorrow"]])),
        "journal_title": "Daily journal" if covered["duration_seconds"] >= 4 * 3600 and recording["recorded_at"]
        else "Recording journal",
    }


def make_app(database=pawmemory.DATABASE, staging=ROOT / "data" / "presentation_uploads",
             reports=ROOT / "examples" / "presentation", monitor=pawmonitor.run_monitoring):
    jobs, lock = {}, Lock()
    slots = BoundedSemaphore(3)

    @asynccontextmanager
    async def lifespan(application):
        with ThreadPoolExecutor(max_workers=1, thread_name_prefix="pawshift") as pool:
            application.state.pool = pool
            yield

    def update(job_id, **values):
        with lock:
            jobs[job_id].update(values)

    def work(job_id, directory, path, dog_id, metadata):
        started = perf_counter()
        try:
            result, fresh = monitor(
                path, dog_id, database=database, save_evidence=True, **metadata,
                progress=lambda index, count: update(
                    job_id, message="Understanding activities…", progress=18 + round(66 * (index - 1) / count)
                ),
                finishing=lambda: update(job_id, message="Comparing with the usual routine…", progress=88),
            )
            update(job_id, message="Preparing your dog's report…", progress=94)
            try:
                pawmonitor.export_result(result, reports)
            except OSError:
                LOGGER.exception("Could not export the saved recording")
            update(job_id, state="complete", progress=100, dog_id=dog_id,
                   recording_id=result["recording"]["recording_id"], fresh=fresh,
                   seconds=round(perf_counter() - started, 3))
        except pawmonitor.AnalysisError:
            LOGGER.exception("Local inference failed")
            update(job_id, state="failed", message="The recording could not be analyzed. Check that Ollama is running and try again.")
        except ValueError as error:
            message = str(error)
            if message.startswith(("OpenCV", "Video lacks", "No video frames", "Unable to encode")):
                message = "This recording could not be opened. Choose another video and try again."
            update(job_id, state="failed", message=message)
        except Exception:
            LOGGER.exception("Recording processing failed")
            update(job_id, state="failed", message="The recording could not be processed. Try again or choose another video.")
        finally:
            try:
                directory.cleanup()
            finally:
                slots.release()

    async def upload(request):
        origin_header = request.headers.get("origin")
        expected = f"{request.url.scheme}://{request.url.netloc}"
        if origin_header and origin_header != expected:
            return error("Open the PawShift dashboard to analyze a recording.", 403)
        q = request.query_params
        name = q.get("name", "").strip()
        filename = Path(q.get("file", "")).name
        suffix = Path(filename).suffix.lower()
        if len(filename) > 160:
            filename = filename[:160 - len(suffix)] + suffix
        if suffix not in FORMATS:
            return error("Choose an MP4, MOV, AVI or WebM video.")
        size = request.headers.get("content-length")
        if size and (not size.isdigit() or int(size) > MAX_UPLOAD):
            return error("Choose a video up to 400 MB.", 413)
        if not slots.acquire(blocking=False):
            return error("PawShift is already reviewing recordings. Try again shortly.", 409)
        directory = None
        scheduled = False
        try:
            provenance = q.get("source", "real_owned_video")
            if provenance not in pawmemory.ORIGINS[:2]:
                raise ValueError("Choose a valid recording source.")
            timestamp, zone = q.get("recorded_at", ""), q.get("zone", "America/New_York")
            if timestamp:
                try:
                    if "T" not in timestamp:
                        raise ValueError("Start time is required")
                    naive = datetime.fromisoformat(timestamp)
                except ValueError as exc:
                    raise ValueError("Choose a valid recording date and local time.") from exc
                tz = ZoneInfo(zone)
                if naive.tzinfo is not None or naive.replace(tzinfo=tz).utcoffset() != naive.replace(tzinfo=tz, fold=1).utcoffset():
                    raise ValueError("Choose a local recording time outside the clock-change hour.")
                timestamp = naive.replace(tzinfo=tz).isoformat()
            context, camera = q.get("context", "unknown"), q.get("camera", "")
            if context not in pawmemory.CONTEXTS or len(camera) > 80:
                raise ValueError("Choose a monitoring context and use a short camera name.")
            with closing(pawmemory.connect(database)) as connection:
                if q.get("dog"):
                    dog = pawmemory.get_dog(connection, q["dog"])
                    if dog["profile_kind"] != "real":
                        raise ValueError("Choose a profile for real footage.")
                else:
                    if not 1 <= len(name) <= 80:
                        raise ValueError("Enter your dog's name or choose a saved profile.")
                    normalized = sha256(name.casefold().encode()).hexdigest()[:22]
                    dog_id = f"presentation-{normalized}"
                    existing = next((item for item in pawmemory.list_dogs(connection) if item["dog_id"] == dog_id), None)
                    dog = existing or pawmemory.create_dog(connection, dog_id, name)
            staging.mkdir(parents=True, exist_ok=True)
            directory = TemporaryDirectory(dir=staging)
            path = Path(directory.name) / f"upload{suffix}"
            count = 0
            with path.open("wb") as stream:
                async for chunk in request.stream():
                    count += len(chunk)
                    if count > MAX_UPLOAD:
                        return error("Choose a video up to 400 MB.", 413)
                    stream.write(chunk)
            if not count:
                raise ValueError("The file is empty. Please choose another recording.")
            job_id = uuid4().hex
            with lock:
                for key in [key for key, job in jobs.items() if job["state"] != "working"][:-24]:
                    jobs.pop(key)
                jobs[job_id] = {"state": "working", "progress": 7, "message": "Reviewing your dog's recording…"}
            metadata = dict(origin=provenance, context=context, camera=camera, recorded_at=timestamp or None,
                            timezone=zone, source_name=filename)
            request.app.state.pool.submit(work, job_id, directory, path, dog["dog_id"], metadata)
            scheduled = True
            return JSONResponse({"job": job_id}, status_code=202)
        except ZoneInfoNotFoundError:
            return error("Choose a valid recording time zone.")
        except ValueError as exc:
            return error(str(exc))
        finally:
            if not scheduled:
                try:
                    if directory:
                        directory.cleanup()
                finally:
                    slots.release()

    def profiles(_request):
        with closing(pawmemory.connect(database)) as connection:
            dogs = pawmemory.list_dogs(connection)
        return JSONResponse([{"id": dog["dog_id"], "name": dog["name"]} for dog in dogs if dog["profile_kind"] == "real"])

    def job(request):
        with lock:
            data = jobs.get(request.path_params["job"])
            return JSONResponse(data.copy()) if data else error("The analysis session ended. Try the recording again.", 404)

    def saved(request):
        dog, record = request.path_params["dog"], request.path_params["record"]
        try:
            with closing(pawmemory.connect(database)) as connection:
                result = selected_report(pawmemory.load(connection, dog, record), request.query_params.get("example"))
                if request.url.path.endswith("/report"):
                    return Response(pawjournal.markdown(result), media_type="text/markdown",
                                    headers={"Content-Disposition": "attachment; filename=pawshift-report.md"})
                return JSONResponse(viewer(result, pawmemory.evidence_windows(connection, record)))
        except ValueError as exc:
            return error(str(exc), 404)

    def evidence(request):
        params = request.path_params
        with closing(pawmemory.connect(database)) as connection:
            image = pawmemory.evidence_image(connection, params["dog"], params["record"], params["window"])
        return Response(image, media_type="image/jpeg", headers={"Cache-Control": "private, no-store"}) if image else error("Evidence unavailable", 404)

    async def ask(request):
        try:
            body = await request.json()
            question = str(body.get("question", "")).strip()
            if not question or len(question) > 600:
                return error("Enter a question of up to 600 characters.")
            previous = body.get("previous")
            if previous is not None and not isinstance(previous, dict):
                return error("Please ask your question again.")
            dog, record = request.path_params["dog"], request.path_params["record"]
            with closing(pawmemory.connect(database)) as connection:
                result = selected_report(pawmemory.load(connection, dog, record), body.get("example"))
                return JSONResponse(pawtalk.answer(connection, dog, record, question, previous,
                                                   selected_result=result))
        except (ValueError, AttributeError, TypeError):
            return error("The question could not be answered. Try asking about this recording.")

    return Starlette(
        routes=[
            Route("/", lambda _: FileResponse(UI / "index.html")),
            Route("/api/profiles", profiles),
            Route("/api/analyze", upload, methods=["POST"]),
            Route("/api/jobs/{job}", job),
            Route("/api/recordings/{dog}/{record}", saved),
            Route("/api/recordings/{dog}/{record}/report", saved),
            Route("/api/recordings/{dog}/{record}/evidence/{window:int}", evidence),
            Route("/api/recordings/{dog}/{record}/ask", ask, methods=["POST"]),
            Mount("/assets", app=StaticFiles(directory=UI)),
        ],
        lifespan=lifespan,
        middleware=[Middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost", "testserver"])],
    )


def error(message, status=400):
    return JSONResponse({"error": message}, status_code=status)


def main():
    import uvicorn

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--db", type=Path, default=pawmemory.DATABASE)
    parser.add_argument("--reports", type=Path, default=ROOT / "examples" / "presentation")
    args = parser.parse_args()
    uvicorn.run(make_app(database=args.db, reports=args.reports), host="127.0.0.1", port=args.port, access_log=False)


if __name__ == "__main__":
    main()
