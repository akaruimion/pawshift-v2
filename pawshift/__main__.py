"""Command-line entry point for PawShift V2."""

import argparse
from contextlib import closing
import json
from pathlib import Path

from . import pawjournal, pawmemory, pawmonitor, pawtalk


def main():
    parser = argparse.ArgumentParser(description="PawShift V2 local video analysis")
    parser.add_argument("--db", type=Path, default=pawmemory.DATABASE)
    commands = parser.add_subparsers(dest="command", required=True)
    profile = commands.add_parser("profile", help="Create or retrieve a real dog profile")
    profile.add_argument("dog_id")
    profile.add_argument("name")
    process = commands.add_parser("process", help="Analyze and save a video")
    process.add_argument("video", type=Path)
    process.add_argument("--dog", required=True)
    process.add_argument("--origin", choices=pawmemory.ORIGINS[:2], default=pawmemory.ORIGINS[0])
    process.add_argument("--context", choices=pawmemory.CONTEXTS, default="unknown")
    process.add_argument("--camera", default="")
    process.add_argument("--recorded-at", help="Verified ISO start time including its UTC offset")
    process.add_argument("--timezone", default="America/New_York")
    process.add_argument("--out", type=Path, default=Path("outputs"))
    recordings = commands.add_parser("recordings", help="List saved recordings for a dog")
    recordings.add_argument("--dog", required=True)
    show = commands.add_parser("show", help="Read a saved recording summary")
    show.add_argument("--dog", required=True)
    show.add_argument("recording_id")
    ask = commands.add_parser("ask", help="Ask about stored observations, or start a conversation")
    ask.add_argument("--dog", required=True)
    ask.add_argument("recording_id")
    ask.add_argument("question", nargs="?")
    args = parser.parse_args()
    try:
        if args.command == "process":
            result, added = pawmonitor.run_monitoring(
                args.video, args.dog, database=args.db, origin=args.origin, context=args.context,
                camera=args.camera, recorded_at=args.recorded_at, timezone=args.timezone,
                progress=lambda index, count: print(f"Analyzing window {index}/{count}", flush=True),
            )
            paths = pawmonitor.export_result(result, args.out)
            print("Saved new analysis." if added else "Exact duplicate. Reused saved analysis and metadata.")
            print(f"Recording ID · {result['recording']['recording_id']}")
            print(f"Structured observations · {paths[0]}")
            print(f"Summary · {paths[1]}\n")
            print(pawjournal.markdown(result))
            return
        with closing(pawmemory.connect(args.db)) as connection:
            if args.command == "profile":
                print(pawmemory.create_dog(connection, args.dog_id, args.name)["dog_id"])
            elif args.command == "recordings":
                print(json.dumps(pawmemory.list_recordings(connection, args.dog), ensure_ascii=False, indent=2))
            elif args.command == "show":
                print(pawjournal.markdown(pawmemory.load(connection, args.dog, args.recording_id)))
            elif args.question:
                print(json.dumps(pawtalk.answer(connection, args.dog, args.recording_id, args.question),
                                 ensure_ascii=False, indent=2))
            else:
                previous = None
                while True:
                    try:
                        question = input("PawTalk> ").strip()
                    except (EOFError, KeyboardInterrupt):
                        break
                    if question.casefold() in {"exit", "quit"}:
                        break
                    if question:
                        previous = pawtalk.answer(connection, args.dog, args.recording_id, question, previous)
                        print(previous["answer"])
                        for item in previous["citations"]:
                            print(f"  {item['source']} · {item['offset']}")
    except pawmonitor.AnalysisError as error:
        if args.command == "process":
            failure = args.out / "last_inference_failure.json"
            pawmonitor.atomic_write(failure, json.dumps(error.windows, ensure_ascii=False, indent=2) + "\n")
            print(f"Sampling diagnostics · {failure}")
        parser.exit(1, f"PawShift could not finish. {error}\n")
    except (OSError, ValueError) as error:
        parser.exit(1, f"PawShift could not finish. {error}\n")


if __name__ == "__main__":
    main()
