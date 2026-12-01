
import json
import time
from pathlib import Path

from ollama import chat
from pydantic import ValidationError


# ==========================================
# SHARED CONFIGURATION
# ==========================================

BASE_DIR = Path(__file__).resolve().parent

MODEL = "qwen3-vl:4b-instruct-q4_K_M"

PATTERN_FILE = BASE_DIR / "data" / "pattern_report.json"

MAX_ATTEMPTS = 3

SCENARIOS = [
    "normal_day_test",
    "unusual_day_test"
]


# ==========================================
# LOAD BEHAVIORAL PATTERN REPORT
# ==========================================

def load_pattern_report():

    if not PATTERN_FILE.is_file():
        raise FileNotFoundError(PATTERN_FILE)

    return json.loads(
        PATTERN_FILE.read_text(encoding="utf-8")
    )


# ==========================================
# HISTORICAL CONTEXT RETRIEVAL
# ==========================================

def build_context(report, scenario):

    result = report[scenario]

    return {
        "dog_profile": report["dog_profile"],
        "data_origin": report["data_origin"],
        "monitoring_context": report["monitoring_context"],
        "monitoring_date": report["test_date"],

        "historical_days":
            report["baseline"]["historical_days"],

        "historical_observations":
            report["baseline"]["historical_observations"],

        "historical_baseline":
            report["baseline"]["distribution"],

        "current_distribution":
            result["current_observations"]["distribution"],

        "current_sample_count":
            result["current_observations"]["valid_samples"],

        "coverage_percent":
            result["current_observations"]["coverage_percent"],

        "comparisons": result["comparisons"],

        "detected_anomalies": result["anomalies"],

        "anomaly_count": result["anomaly_count"],

        "overall_status": result["overall_status"],

        "deviation_threshold_pp":
            report["deviation_threshold_pp"],

        "limitations": report["limitations"]
    }


# ==========================================
# SHARED LOCAL MODEL INFERENCE
# ==========================================

def generate_structured(
    system_prompt,
    user_prompt,
    schema,
    experiment_name,
    max_tokens=768
):

    total_start = time.perf_counter()

    last_error = None

    for attempt in range(1, MAX_ATTEMPTS + 1):

        print(f"Inference attempt {attempt}/{MAX_ATTEMPTS}")

        start = time.perf_counter()

        response = None

        try:

            response = chat(
                model=MODEL,
                messages=[
                    {
                        "role": "system",
                        "content": system_prompt
                    },
                    {
                        "role": "user",
                        "content": user_prompt
                    }
                ],
                format=schema.model_json_schema(),
                options={
                    "temperature": 0 if attempt == 1 else 0.2,
                    "num_ctx": 4096,
                    "num_predict": max_tokens,
                    "repeat_penalty": 1.1
                },
                keep_alive="10m"
            )

            elapsed = time.perf_counter() - start

            print(f"Inference latency: {elapsed:.2f}s")
            print(f"Stop reason: {response.done_reason}")
            print(f"Generated tokens: {response.eval_count}")

            validated = schema.model_validate_json(
                response.message.content
            )

            print("JSON validation successful.")

            return {
                "status": "success",
                "generated": validated.model_dump(),
                "inference_seconds": round(elapsed, 2),
                "total_seconds": round(
                    time.perf_counter() - total_start, 2
                ),
                "generated_tokens": response.eval_count,
                "stop_reason": response.done_reason,
                "attempts": attempt
            }

        except ValidationError as error:

            last_error = str(error)

            print("Invalid structured response.")

            error_dir = BASE_DIR / "experiments" / "errors"
            error_dir.mkdir(parents=True, exist_ok=True)

            error_file = error_dir / (
                f"{experiment_name}_{time.time_ns()}.txt"
            )

            error_file.write_text(
                response.message.content or "",
                encoding="utf-8"
            )

        except Exception as error:

            last_error = str(error)

            print(f"Inference error: {error}")

        if attempt < MAX_ATTEMPTS:
            print("Retrying inference...")

    return {
        "status": "failed",
        "generated": None,
        "attempts": MAX_ATTEMPTS,
        "total_seconds": round(
            time.perf_counter() - total_start, 2
        ),
        "error": last_error
    }


# ==========================================
# SAVE STRUCTURED OUTPUT
# ==========================================

def save_json(output_path, data):

    output_path.parent.mkdir(
        parents=True,
        exist_ok=True
    )

    output_path.write_text(
        json.dumps(data, indent=2, ensure_ascii=False),
        encoding="utf-8"
    )

    print(f"\nResults saved to: {output_path}")
