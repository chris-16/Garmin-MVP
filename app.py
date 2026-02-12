import os
import time
import uuid
import traceback
import logging
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

from flask import Flask, request, jsonify, render_template
from flask_cors import CORS
from garminconnect import Garmin
from garminconnect import (
    GarminConnectAuthenticationError,
    GarminConnectTooManyRequestsError,
    GarminConnectConnectionError,
)

# Serve templates from ./templates and static files from ./static
app = Flask(__name__, template_folder="templates", static_folder="static")

# =========================
# Logging
# =========================
LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO").upper()
logging.basicConfig(level=LOG_LEVEL, format="%(asctime)s %(levelname)s %(message)s")
app.logger.setLevel(LOG_LEVEL)

# =========================
# Helpers
# =========================

def iso_date(days_ago: int = 0) -> str:
    return (datetime.now().date() - timedelta(days=days_ago)).isoformat()

def parse_yyyy_mm_dd(v: Optional[str], name: str, default: Optional[str] = None) -> Optional[str]:
    if v is None:
        return default
    s = str(v).strip()
    if not s:
        return default
    try:
        datetime.strptime(s, "%Y-%m-%d")
        return s
    except ValueError:
        raise ValueError(f"{name} must be in format 'YYYY-MM-DD', got: {s}")

def safe_get(d: Dict[str, Any], key: str, default=None):
    return d.get(key, default) if isinstance(d, dict) else default

def trim_activity(a: Dict[str, Any]) -> Dict[str, Any]:
    """
    Normalize Garmin's large activity summary object into a stable, frontend-friendly shape.
    """
    activity_type = safe_get(a, "activityType", {}) or {}
    hr_zones = {
        "z1": safe_get(a, "hrTimeInZone_1"),
        "z2": safe_get(a, "hrTimeInZone_2"),
        "z3": safe_get(a, "hrTimeInZone_3"),
        "z4": safe_get(a, "hrTimeInZone_4"),
        "z5": safe_get(a, "hrTimeInZone_5"),
    }

    exercise_sets = safe_get(a, "summarizedExerciseSets")
    if isinstance(exercise_sets, list):
        exercise_sets = [
            {
                "category": s.get("category"),
                "subCategory": s.get("subCategory"),
                "sets": s.get("sets"),
                "reps": s.get("reps"),
                "maxWeight": s.get("maxWeight"),
                "volume": s.get("volume"),
                "durationMs": s.get("duration"),
            }
            for s in exercise_sets
            if isinstance(s, dict)
        ]
    else:
        exercise_sets = None

    return {
        "id": safe_get(a, "activityId"),
        "uuid": safe_get(a, "activityUUID"),
        "name": safe_get(a, "activityName"),
        "type": {
            "key": safe_get(activity_type, "typeKey"),
            "id": safe_get(activity_type, "typeId"),
            "parentTypeId": safe_get(activity_type, "parentTypeId"),
        },
        "times": {
            "startLocal": safe_get(a, "startTimeLocal"),
            "startGMT": safe_get(a, "startTimeGMT"),
            "endGMT": safe_get(a, "endTimeGMT"),
            "beginTimestamp": safe_get(a, "beginTimestamp"),
        },
        "stats": {
            "durationSec": safe_get(a, "duration"),
            "elapsedDurationSec": safe_get(a, "elapsedDuration"),
            "movingDurationSec": safe_get(a, "movingDuration"),
            "distanceM": safe_get(a, "distance"),
            "calories": safe_get(a, "calories"),
            "bmrCalories": safe_get(a, "bmrCalories"),
            "steps": safe_get(a, "steps"),
            "avgSpeed": safe_get(a, "averageSpeed"),
        },
        "heartRate": {
            "avg": safe_get(a, "averageHR"),
            "max": safe_get(a, "maxHR"),
            "zonesSec": hr_zones,
        },
        "training": {
            "trainingLoad": safe_get(a, "activityTrainingLoad"),
            "trainingEffectLabel": safe_get(a, "trainingEffectLabel"),
            "aerobicTE": safe_get(a, "aerobicTrainingEffect"),
            "anaerobicTE": safe_get(a, "anaerobicTrainingEffect"),
            "aerobicMessage": safe_get(a, "aerobicTrainingEffectMessage"),
            "anaerobicMessage": safe_get(a, "anaerobicTrainingEffectMessage"),
        },
        "recovery": {
            "bodyBatteryDelta": safe_get(a, "differenceBodyBattery"),
            "avgStress": safe_get(a, "avgStress"),
            "startStress": safe_get(a, "startStress"),
            "endStress": safe_get(a, "endStress"),
            "stressDelta": safe_get(a, "differenceStress"),
            "avgRespirationRate": safe_get(a, "avgRespirationRate"),
            "maxRespirationRate": safe_get(a, "maxRespirationRate"),
            "minRespirationRate": safe_get(a, "minRespirationRate"),
        },
        "intensityMinutes": {
            "moderate": safe_get(a, "moderateIntensityMinutes"),
            "vigorous": safe_get(a, "vigorousIntensityMinutes"),
        },
        "strengthSummary": {
            "activeSets": safe_get(a, "activeSets"),
            "totalSets": safe_get(a, "totalSets"),
            "totalReps": safe_get(a, "totalReps"),
            "exerciseSets": exercise_sets,
        } if (safe_get(a, "activeSets") is not None or exercise_sets) else None,
        "flags": {
            "hasPolyline": safe_get(a, "hasPolyline"),
            "hasSplits": safe_get(a, "hasSplits"),
            "manualActivity": safe_get(a, "manualActivity"),
            "favorite": safe_get(a, "favorite"),
        },
    }

def detect_origin() -> Optional[str]:
    origin = request.headers.get("Origin")
    if origin:
        return origin
    ref = request.headers.get("Referer")
    if ref and "://" in ref:
        parts = ref.split("/")
        if len(parts) >= 3:
            return parts[0] + "//" + parts[2]
    return None

def call_method(
    api: Any,
    method_name: str,
    *args,
    unsupported: Optional[List[str]] = None,
    missing: Optional[List[str]] = None,
    raw: Optional[Dict[str, Any]] = None,
) -> Any:
    """
    Safely call a Garmin API method by name.
    - If method doesn't exist: record in `unsupported` and return None.
    - If method exists but throws: record in `missing` and return None.
    - If raw dict provided: store the returned payload under raw[method_name].
    """
    fn = getattr(api, method_name, None)
    if fn is None or not callable(fn):
        if unsupported is not None:
            unsupported.append(method_name)
        return None

    try:
        result = fn(*args)
        if raw is not None:
            raw[method_name] = result
        return result
    except Exception as e:
        app.logger.warning("Method failed: %s(%s) -> %r", method_name, args, e)
        if missing is not None:
            missing.append(method_name)
        return None

def normalize_categories(cats: Any) -> List[str]:
    """
    Accept:
      - ["sleep_recovery", "activity_training"]
      - "sleep_recovery,activity_training"
      - None => default to ["sleep_recovery", "activity_training"]
    """
    if cats is None:
        return ["sleep_recovery", "activity_training"]
    if isinstance(cats, str):
        return [c.strip() for c in cats.split(",") if c.strip()]
    if isinstance(cats, list):
        return [str(c).strip() for c in cats if str(c).strip()]
    return ["sleep_recovery", "activity_training"]

def parse_activity_ids(payload: Dict[str, Any]) -> List[int]:
    out: List[int] = []
    v = payload.get("activity_ids")
    if isinstance(v, list):
        for x in v:
            try:
                out.append(int(x))
            except Exception:
                continue
    v2 = payload.get("activity_id")
    if v2 is not None:
        try:
            out.append(int(v2))
        except Exception:
            pass
    # de-dupe preserving order
    seen = set()
    deduped = []
    for x in out:
        if x not in seen:
            seen.add(x)
            deduped.append(x)
    return deduped

# =========================
# CORS
# =========================
CORS_ORIGIN = os.getenv("CORS_ORIGIN", "*").strip()
if CORS_ORIGIN == "*":
    CORS(app, resources={r"/api/*": {"origins": "*"}})
else:
    CORS(app, resources={r"/api/*": {"origins": CORS_ORIGIN}})

# =========================
# Request logging middleware
# =========================
@app.before_request
def _log_request_start():
    request._rid = str(uuid.uuid4())[:8]
    request._t0 = time.time()
    app.logger.info("[%s] -> %s %s (Origin=%s)", request._rid, request.method, request.path, request.headers.get("Origin"))

@app.after_request
def _log_request_end(resp):
    dt = int((time.time() - getattr(request, "_t0", time.time())) * 1000)
    rid = getattr(request, "_rid", "--------")
    app.logger.info("[%s] <- %s %s (%s) %dms", rid, request.method, request.path, resp.status_code, dt)
    resp.headers["X-Request-Id"] = rid
    resp.headers["X-Service"] = "garmin-mvp"
    return resp

# =========================
# Modular category fetchers
# =========================

def fetch_sleep_recovery(api: Any, date: str, unsupported: List[str], missing: List[str], raw_out: Optional[Dict[str, Any]]):
    raw_local = {} if raw_out is not None else None

    sleep = call_method(api, "get_sleep_data", date, unsupported=unsupported, missing=missing, raw=raw_local)
    hrv = call_method(api, "get_hrv_data", date, unsupported=unsupported, missing=missing, raw=raw_local)
    body_battery = call_method(api, "get_body_battery", date, unsupported=unsupported, missing=missing, raw=raw_local)
    stress = call_method(api, "get_stress_data", date, unsupported=unsupported, missing=missing, raw=raw_local)

    # Not all versions/accounts support this
    training_readiness = call_method(api, "get_training_readiness", unsupported=unsupported, missing=missing, raw=raw_local)

    if raw_out is not None and raw_local is not None:
        raw_out["sleep_recovery"] = raw_local

    return {
        "date": date,
        "sleep": sleep,
        "hrv_data": hrv,
        "body_battery": body_battery,
        "stress": stress,
        "training_readiness": training_readiness,
    }

def fetch_health_biometrics(api: Any, date: str, unsupported: List[str], missing: List[str], raw_out: Optional[Dict[str, Any]]):
    raw_local = {} if raw_out is not None else None

    heart_rates = call_method(api, "get_heart_rates", date, unsupported=unsupported, missing=missing, raw=raw_local)
    respiration = call_method(api, "get_respiration_data", date, unsupported=unsupported, missing=missing, raw=raw_local)
    spo2 = call_method(api, "get_spo2_data", date, unsupported=unsupported, missing=missing, raw=raw_local)
    resting_hr = call_method(api, "get_resting_heart_rate", date, unsupported=unsupported, missing=missing, raw=raw_local)
    stats = call_method(api, "get_stats", date, unsupported=unsupported, missing=missing, raw=raw_local)

    if raw_out is not None and raw_local is not None:
        raw_out["health_biometrics"] = raw_local

    return {
        "date": date,
        "heart_rates": heart_rates,
        "respiration": respiration,
        "spo2": spo2,
        "resting_heart_rate": resting_hr,
        "stats": stats,
    }

def fetch_activity_training(
    api: Any,
    start_date: str,
    end_date: str,
    activity_ids: List[int],
    include_details: bool,
    details_limit: int,
    unsupported: List[str],
    missing: List[str],
    raw_out: Optional[Dict[str, Any]],
):
    raw_local: Optional[Dict[str, Any]] = {} if raw_out is not None else None

    # List activities (range)
    activities = call_method(api, "get_activities_by_date", start_date, end_date, unsupported=unsupported, missing=missing, raw=raw_local)
    if activities is None:
        activities = []

    trimmed = [trim_activity(a) for a in activities if isinstance(a, dict)]

    # Training metrics (not date-scoped in some libs)
    vo2max = call_method(api, "get_vo2max", unsupported=unsupported, missing=missing, raw=raw_local)
    training_status = call_method(api, "get_training_status", unsupported=unsupported, missing=missing, raw=raw_local)
    recovery_time = call_method(api, "get_recovery_time_data", unsupported=unsupported, missing=missing, raw=raw_local)

    # If include_details is requested but no activity_ids provided,
    # default to most recent activities from the range.
    if include_details and not activity_ids and trimmed:
        cap = max(0, min(int(details_limit or 20), 50))
        activity_ids = [a["id"] for a in trimmed if a.get("id")][:cap]

    # Optional details (by IDs)
    details: Dict[str, Any] = {}
    if include_details and activity_ids:
        cap = max(0, min(int(details_limit or 20), 50))
        ids = activity_ids[:cap]
        for act_id in ids:
            d = call_method(api, "get_activity_details", act_id, unsupported=unsupported, missing=missing, raw=None)
            if raw_local is not None:
                raw_local.setdefault("get_activity_details", {})
                raw_local["get_activity_details"][str(act_id)] = d
            if d is not None:
                details[str(act_id)] = d

    if raw_out is not None and raw_local is not None:
        raw_out["activity_training"] = raw_local

    return {
        "range": {"start_date": start_date, "end_date": end_date},
        "activities": {
            "count": len(trimmed),
            "summary": trimmed,
            "details": details if include_details else None,
            "details_activity_ids": activity_ids if include_details else [],
        },
        "vo2max": vo2max,
        "training_status": training_status,
        "recovery_time": recovery_time,
    }

# =========================
# Routes
# =========================

@app.get("/")
def home():
    return render_template("index.html")

@app.get("/health")
def health():
    return jsonify({"status": "ok"})

@app.get("/meta")
def meta():
    return jsonify({
        "service": "garmin-mvp",
        "cors_origin": CORS_ORIGIN,
        "detected_origin": detect_origin(),
        "endpoints": ["/", "/health", "/meta", "/api/sync", "/api/fetch"],
        "categories": ["sleep_recovery", "activity_training", "health_biometrics"],
        "static": "/static/*",
    })

@app.post("/api/fetch")
def fetch():
    rid = getattr(request, "_rid", "--------")
    data = request.get_json(silent=True) or {}

    email = data.get("email")
    password = data.get("password")

    # Control flags
    categories = normalize_categories(data.get("categories"))
    raw_flag = bool(data.get("raw", False))
    include_details = bool(data.get("include_details", False))
    details_limit = int(data.get("details_limit", 20))

    # Date inputs
    today = datetime.now().date().isoformat()
    date = parse_yyyy_mm_dd(data.get("date"), "date", default=today)

    # Range inputs for activities
    days_back = data.get("days_back", None)
    if days_back is not None:
        days_back = int(days_back)
    default_start = (datetime.now().date() - timedelta(days=int(days_back or 14))).isoformat()

    start_date = parse_yyyy_mm_dd(data.get("start_date"), "start_date", default=default_start)
    end_date = parse_yyyy_mm_dd(data.get("end_date"), "end_date", default=today)

    # Validate range ordering
    if start_date and end_date:
        sd = datetime.strptime(start_date, "%Y-%m-%d").date()
        ed = datetime.strptime(end_date, "%Y-%m-%d").date()
        if sd > ed:
            return jsonify({"success": False, "error": "start_date must be <= end_date"}), 400

    # Optional activity ids for details
    activity_ids = parse_activity_ids(data)

    app.logger.info("[%s] /api/fetch payload: %s", rid, {
        "email_present": bool(email),
        "categories": categories,
        "date": date,
        "start_date": start_date,
        "end_date": end_date,
        "include_details": include_details,
        "details_limit": details_limit,
        "activity_ids_count": len(activity_ids),
        "raw": raw_flag,
    })

    if not email or not password:
        return jsonify({"success": False, "error": "Missing email or password"}), 400

    try:
        api = Garmin(email, password)
        api.login()

        unsupported: List[str] = []
        missing: List[str] = []
        raw_out: Optional[Dict[str, Any]] = {} if raw_flag else None

        out: Dict[str, Any] = {}

        if "sleep_recovery" in categories:
            out["sleep_recovery"] = fetch_sleep_recovery(api, date, unsupported, missing, raw_out)

        if "health_biometrics" in categories:
            out["health_biometrics"] = fetch_health_biometrics(api, date, unsupported, missing, raw_out)

        if "activity_training" in categories or "activities" in categories:
            out["activity_training"] = fetch_activity_training(
                api=api,
                start_date=start_date,
                end_date=end_date,
                activity_ids=activity_ids,
                include_details=include_details,
                details_limit=details_limit,
                unsupported=unsupported,
                missing=missing,
                raw_out=raw_out,
            )

        notes: List[str] = []
        if "get_hrv_data" in missing:
            notes.append("HRV is device/account dependent. If Garmin returns no HRV for the chosen date, hrv_data will be null/empty.")
        if "get_training_readiness" in unsupported:
            notes.append("Training Readiness method may not exist in this garminconnect version/account.")

        resp: Dict[str, Any] = {
            "success": True,
            "request": {
                "categories": categories,
                "date": date,
                "start_date": start_date,
                "end_date": end_date,
                "days_back": days_back,
                "include_details": include_details,
                "details_limit": details_limit,
                "activity_ids": activity_ids,
                "raw": raw_flag,
            },
            "data": out,
            "meta": {
                "request_id": rid,
                "missing": missing,
                "unsupported": unsupported,
                "cors_origin": CORS_ORIGIN,
                "notes": notes,
            },
        }

        if raw_flag:
            resp["raw"] = raw_out

        return jsonify(resp)

    except GarminConnectAuthenticationError:
        return jsonify({"success": False, "error": "Invalid credentials"}), 401
    except GarminConnectTooManyRequestsError:
        return jsonify({"success": False, "error": "Rate limited by Garmin"}), 429
    except GarminConnectConnectionError:
        return jsonify({"success": False, "error": "Garmin unreachable"}), 503
    except ValueError as ve:
        return jsonify({"success": False, "error": str(ve)}), 400
    except Exception as e:
        tb = traceback.format_exc()
        app.logger.error("[%s] Unexpected error: %r\n%s", rid, e, tb)
        return jsonify({"success": False, "error": "Unexpected error", "detail": repr(e), "request_id": rid}), 500

@app.post("/api/sync")
def sync():
    """
    Backwards-compatible endpoint (original spec).
    """
    rid = getattr(request, "_rid", "--------")
    data = request.get_json(silent=True) or {}

    email = data.get("email")
    password = data.get("password")
    days_back = int(data.get("days_back", 14))
    include_details = bool(data.get("include_details", False))
    details_limit = int(data.get("details_limit", 20))

    if not email or not password:
        return jsonify({"success": False, "error": "Missing email or password"}), 400

    try:
        api = Garmin(email, password)
        api.login()

        today = datetime.now().date().isoformat()
        start_date = (datetime.now().date() - timedelta(days=days_back)).isoformat()
        end_date = today

        unsupported: List[str] = []
        missing: List[str] = []

        sleep_recovery = fetch_sleep_recovery(api, today, unsupported, missing, raw_out=None)

        activity_training = fetch_activity_training(
            api=api,
            start_date=start_date,
            end_date=end_date,
            activity_ids=parse_activity_ids(data),
            include_details=include_details,
            details_limit=details_limit,
            unsupported=unsupported,
            missing=missing,
            raw_out=None,
        )

        return jsonify({
            "success": True,
            "range": {"days_back": days_back, "start": start_date, "end": end_date},
            "sleep_recovery": {
                "sleep": sleep_recovery.get("sleep"),
                "stress": sleep_recovery.get("stress"),
                "body_battery": sleep_recovery.get("body_battery"),
                "hrv_sleep": sleep_recovery.get("hrv_data"),
            },
            "activities": {
                "count": activity_training["activities"]["count"],
                "summary": activity_training["activities"]["summary"],
                "details": activity_training["activities"]["details"],
            },
            "meta": {
                "request_id": rid,
                "missing_metrics": missing,
                "unsupported": unsupported,
                "cors_origin": CORS_ORIGIN,
                "notes": "Use /api/fetch for category-based modular fetches and raw mode.",
            },
        })

    except GarminConnectAuthenticationError:
        return jsonify({"success": False, "error": "Invalid credentials"}), 401
    except GarminConnectTooManyRequestsError:
        return jsonify({"success": False, "error": "Rate limited by Garmin"}), 429
    except GarminConnectConnectionError:
        return jsonify({"success": False, "error": "Garmin unreachable"}), 503
    except Exception as e:
        tb = traceback.format_exc()
        app.logger.error("[%s] Unexpected error: %r\n%s", rid, e, tb)
        return jsonify({"success": False, "error": "Unexpected error", "detail": repr(e), "request_id": rid}), 500

if __name__ == "__main__":
    port = int(os.getenv("PORT", "8080"))
    app.run(host="0.0.0.0", port=port)
