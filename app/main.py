import asyncio
import json
import math
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional, List, Dict, Any

from fastapi import FastAPI, HTTPException, Query, Body, Request, Path as ApiPath
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, StreamingResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, field_validator

from .database import init_db, get_db, _parse_utc_iso, _fetch_latest_valid_row
from .simulator import (
    seed_initial_data,
    step_simulation,
    compute_trend_arrow,
    calculate_iob_cob,
    sync_smart_device,
)
from .analytics import (
    compute_glycemic_metrics,
    predict_glucose_ml,
    detect_multimodal_anomalies,
    compute_endocrinology_report,
    compute_cohort_dashboard,
    build_therapeutic_decision_support,
    apply_live_patient_report,
)
from .ollama_client import (
    DEFAULT_MODEL,
    list_ollama_models,
    build_patient_context,
    stream_ollama_chat,
    generate_anomaly_checkin,
    generate_doctor_recommendations,
    stream_doctor_chat,
)

SIM_INTERVAL_SECONDS = 30
STATIC_DIR = Path(__file__).resolve().parent / "static"
SQLITE_INT64_MIN = -9223372036854775808
SQLITE_INT64_MAX = 9223372036854775807

_last_tick_at: datetime = datetime.now(timezone.utc)


async def _cgm_ingestion_loop() -> None:
    """Background worker simulating real-time CGM sensor ingestion every 30 seconds."""
    global _last_tick_at
    while True:
        await asyncio.sleep(SIM_INTERVAL_SECONDS)
        try:
            res = step_simulation(force=False)
            if res is not None:
                _last_tick_at = datetime.now(timezone.utc)
        except Exception as exc:
            print(f"[CGM Simulator] Errore tick 30s: {exc}")


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    seed_initial_data(days=14)
    task = asyncio.create_task(_cgm_ingestion_loop())
    try:
        yield
    finally:
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass


app = FastAPI(title="GlucoPulse CGM & Metabolic AI", version="1.0.0", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


def _sanitize_validation_value(val: Any) -> Any:
    """Recursively convert non-finite floats and non-JSON-serializable objects into safe strings."""
    if isinstance(val, float):
        return str(val) if not math.isfinite(val) else val
    if isinstance(val, dict):
        return {str(k): _sanitize_validation_value(v) for k, v in val.items()}
    if isinstance(val, (list, tuple)):
        return [_sanitize_validation_value(v) for v in val]
    if isinstance(val, bytes):
        return val.decode("utf-8", errors="replace")
    if isinstance(val, Exception):
        return str(val)
    if val is None or isinstance(val, (str, int, bool)):
        return val
    return repr(val)


@app.exception_handler(RequestValidationError)
async def validation_exception_handler(request: Request, exc: RequestValidationError):
    return JSONResponse(status_code=422, content={"detail": _sanitize_validation_value(exc.errors())})


# --- Validation & Sync Helpers ---


def _parse_iso_utc(ts_str: Any) -> datetime:
    """Parse an ISO-8601 timestamp string into a UTC-aware datetime (microseconds stripped), or raise 422."""
    if not isinstance(ts_str, str):
        raise HTTPException(status_code=422, detail=f"Timestamp ISO-8601 non valido: {ts_str!r}")
    s = ts_str.strip()
    if not s:
        raise HTTPException(status_code=422, detail="Timestamp ISO-8601 vuoto")
    if s.endswith(("Z", "z")):
        s = s[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        else:
            dt = dt.astimezone(timezone.utc)
    except (ValueError, TypeError, OverflowError):
        raise HTTPException(status_code=422, detail=f"Timestamp ISO-8601 non valido: {ts_str!r}")
    dt = dt.replace(microsecond=0)
    if not (1970 <= dt.year <= 2100):
        raise HTTPException(status_code=422, detail=f"Timestamp ISO-8601 fuori intervallo: {ts_str!r}")
    return dt


def _parse_nightscout_timestamp(item: Dict[str, Any]) -> datetime:
    """Parse Nightscout dateString (ISO-8601) or numeric date (epoch ms/s) into UTC datetime, or raise 422."""
    if item.get("dateString") is not None:
        return _parse_iso_utc(item["dateString"])
    if item.get("date") is not None:
        d = item["date"]
        if isinstance(d, bool) or not isinstance(d, (int, float)):
            raise HTTPException(status_code=422, detail=f"Timestamp epoch 'date' non valido: {d!r}")
        try:
            val = float(d)
        except (ValueError, TypeError, OverflowError):
            raise HTTPException(status_code=422, detail=f"Timestamp epoch 'date' fuori intervallo: {d!r}")
        if not math.isfinite(val) or val <= 0:
            raise HTTPException(status_code=422, detail=f"Timestamp epoch 'date' non valido: {d!r}")
        sec = val / 1000.0 if val >= 1e11 else val
        try:
            dt = datetime.fromtimestamp(sec, tz=timezone.utc).replace(microsecond=0)
        except (ValueError, OverflowError, OSError):
            raise HTTPException(status_code=422, detail=f"Timestamp epoch 'date' fuori intervallo: {d!r}")
        if not (1970 <= dt.year <= 2100):
            raise HTTPException(status_code=422, detail=f"Timestamp epoch 'date' fuori intervallo: {d!r}")
        return dt
    return datetime.now(timezone.utc).replace(microsecond=0)


def _validate_target_range(low: Optional[int], high: Optional[int]) -> None:
    """Ensure target_low < target_high or raise HTTP 422."""
    if low is not None and high is not None and low >= high:
        raise HTTPException(status_code=422, detail="target_low deve essere strettamente inferiore a target_high")


def _parse_patient_row(row: Any) -> Dict[str, Any]:
    """Convert a hospital_patients sqlite3.Row to dict with parsed alerts list."""
    p = dict(row)
    try:
        p["alerts"] = json.loads(p.get("alerts_json") or "[]")
    except Exception:
        p["alerts"] = []
    return p


def _sync_live_hospital_patient_vitals(conn: Any) -> None:
    """Sync latest wearable vitals onto the live hospital_patients row (is_live_patient = 1)."""
    lv = _fetch_latest_valid_row(
        conn, "vitals", "heart_rate, hrv, spo2, systolic_bp, diastolic_bp"
    )
    if lv:
        conn.execute(
            "UPDATE hospital_patients SET hr = ?, hrv = ?, spo2 = ?, bp_sys = ?, bp_dia = ? "
            "WHERE is_live_patient = 1",
            (lv["heart_rate"], lv["hrv"], lv["spo2"], lv["systolic_bp"], lv["diastolic_bp"]),
        )


# --- Pydantic Schemas ---


def _reject_bool_value(v: Any) -> Any:
    if isinstance(v, bool):
        raise ValueError("Valore booleano non consentito per campo numerico")
    return v


class IngestReadingRequest(BaseModel):
    glucose: Optional[float] = Field(default=None, ge=20, le=600, allow_inf_nan=False)
    source: str = "manual_sensor"

    @field_validator("glucose", mode="before")
    @classmethod
    def _reject_bool_and_non_finite_glucose(cls, v: Any) -> Any:
        if isinstance(v, bool):
            raise ValueError("glucose deve essere numerico, non booleano")
        if isinstance(v, (int, float)):
            try:
                num = float(v)
            except OverflowError:
                raise ValueError("glucose fuori intervallo numerico")
            if not math.isfinite(num):
                raise ValueError("glucose deve essere un numero finito")
        return v

    @field_validator("source")
    @classmethod
    def _strip_non_empty_source(cls, v: str) -> str:
        s = v.strip()
        if not s:
            raise ValueError("Il campo 'source' non può essere vuoto")
        return s


class EventCreateRequest(BaseModel):
    event_type: str = Field(..., pattern="^(meal|insulin|exercise)$")
    title: str = Field(..., min_length=1, max_length=120)
    carbs: float = Field(default=0.0, ge=0, le=500, allow_inf_nan=False)
    glycemic_index: str = Field(default="medium", pattern="^(low|medium|high)$")
    insulin_units: float = Field(default=0.0, ge=0, le=100, allow_inf_nan=False)
    insulin_type: str = Field(default="rapid", pattern="^(rapid|basal)$")
    duration_min: int = Field(default=0, ge=0, le=600)
    intensity: str = Field(default="moderate", pattern="^(light|moderate|vigorous)$")
    notes: str = ""
    timestamp: Optional[str] = None

    @field_validator("carbs", "insulin_units", "duration_min", mode="before")
    @classmethod
    def _reject_bool_numeric(cls, v: Any) -> Any:
        return _reject_bool_value(v)

    @field_validator("title")
    @classmethod
    def _strip_non_empty_title(cls, v: str) -> str:
        s = v.strip()
        if not s:
            raise ValueError("Il campo 'title' non può essere vuoto")
        return s


class VitalsCreateRequest(BaseModel):
    heart_rate: int = Field(..., ge=30, le=220)
    hrv: int = Field(..., ge=5, le=200)
    systolic_bp: int = Field(..., ge=70, le=240)
    diastolic_bp: int = Field(..., ge=40, le=140)
    spo2: float = Field(..., ge=70.0, le=100.0, allow_inf_nan=False)
    body_temp: float = Field(..., ge=34.0, le=42.0, allow_inf_nan=False)
    steps: int = Field(default=0, ge=0, le=100000)
    sleep_score: int = Field(default=80, ge=0, le=100)

    @field_validator(
        "heart_rate",
        "hrv",
        "systolic_bp",
        "diastolic_bp",
        "spo2",
        "body_temp",
        "steps",
        "sleep_score",
        mode="before",
    )
    @classmethod
    def _reject_bool_numeric(cls, v: Any) -> Any:
        return _reject_bool_value(v)


class ProfileUpdateRequest(BaseModel):
    name: Optional[str] = None
    age: Optional[int] = Field(default=None, ge=1, le=120)
    diabetes_type: Optional[str] = None
    target_low: Optional[int] = Field(default=None, ge=50, le=120)
    target_high: Optional[int] = Field(default=None, ge=120, le=300)
    carb_ratio: Optional[float] = Field(default=None, ge=1, le=50, allow_inf_nan=False)
    isf: Optional[float] = Field(default=None, ge=5, le=200, allow_inf_nan=False)
    basal_units: Optional[float] = Field(default=None, ge=0, le=150, allow_inf_nan=False)
    unit: Optional[str] = Field(default=None, pattern="^(mg/dL|mmol/L)$")
    simulation_paused: Optional[bool] = None
    simulation_scenario: Optional[str] = Field(
        default=None,
        pattern="^(normal|post_meal_spike|hypo_risk|dawn_phenomenon|exercise_drop)$",
    )

    @field_validator("age", "target_low", "target_high", "carb_ratio", "isf", "basal_units", mode="before")
    @classmethod
    def _reject_bool_numeric(cls, v: Any) -> Any:
        return _reject_bool_value(v)

    @field_validator("name", "diabetes_type")
    @classmethod
    def _strip_optional_non_empty(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        s = v.strip()
        if not s:
            raise ValueError("Il campo non può essere vuoto")
        return s


class ChatRequest(BaseModel):
    model: str = Field(..., min_length=1)
    message: str = Field(..., min_length=1)

    @field_validator("model", "message")
    @classmethod
    def _strip_non_empty(cls, v: str) -> str:
        s = v.strip()
        if not s:
            raise ValueError("Il campo non può essere vuoto")
        return s


# --- Routes ---


@app.get("/")
async def serve_index():
    return FileResponse(str(STATIC_DIR / "index.html"))


@app.get("/medico")
async def serve_medico():
    return FileResponse(str(STATIC_DIR / "medico.html"))


@app.get("/api/health")
async def health():
    elapsed = (datetime.now(timezone.utc) - _last_tick_at).total_seconds()
    next_in = max(0, int(SIM_INTERVAL_SECONDS - (elapsed % SIM_INTERVAL_SECONDS)))
    return {
        "status": "ok",
        "sim_interval_seconds": SIM_INTERVAL_SECONDS,
        "next_reading_in_seconds": next_in,
    }


@app.get("/api/dashboard")
async def get_dashboard(hours: int = Query(default=24, ge=1, le=336)):
    now = datetime.now(timezone.utc)
    cutoff_dt = now - timedelta(hours=hours)
    sql_cutoff = (cutoff_dt - timedelta(hours=14)).isoformat()
    vitals_cutoff_dt = now - timedelta(hours=max(hours, 24))
    vitals_sql_cutoff = (vitals_cutoff_dt - timedelta(hours=14)).isoformat()

    with get_db() as conn:
        profile = dict(conn.execute("SELECT * FROM user_profile WHERE id = 1").fetchone())
        latest = _fetch_latest_valid_row(conn, "glucose_readings")
        raw_readings = conn.execute(
            "SELECT id, timestamp, glucose, trend_rate, trend_arrow, iob, cob, source "
            "FROM glucose_readings WHERE timestamp >= ? ORDER BY timestamp ASC, id ASC",
            (sql_cutoff,),
        ).fetchall()
        parsed_readings = []
        for r in raw_readings:
            dt = _parse_utc_iso(r["timestamp"])
            if dt is not None and dt >= cutoff_dt:
                parsed_readings.append((dt, int(r["id"]), r))
        parsed_readings.sort(key=lambda item: (item[0], item[1]))
        readings = [
            {
                "timestamp": r["timestamp"],
                "glucose": r["glucose"],
                "trend_rate": r["trend_rate"],
                "trend_arrow": r["trend_arrow"],
                "iob": r["iob"],
                "cob": r["cob"],
                "source": r["source"],
            }
            for _, _, r in parsed_readings
        ]

        raw_events = conn.execute(
            "SELECT * FROM events WHERE timestamp >= ? ORDER BY timestamp DESC, id DESC",
            (sql_cutoff,),
        ).fetchall()
        parsed_events = []
        for e in raw_events:
            dt = _parse_utc_iso(e["timestamp"])
            if dt is not None and dt >= cutoff_dt:
                parsed_events.append((dt, int(e["id"]), dict(e)))
        parsed_events.sort(key=lambda item: (item[0], item[1]), reverse=True)
        events = [e for _, _, e in parsed_events[:50]]

        latest_vital = _fetch_latest_valid_row(conn, "vitals")
        raw_vitals = conn.execute(
            "SELECT * FROM vitals WHERE timestamp >= ? ORDER BY timestamp ASC, id ASC",
            (vitals_sql_cutoff,),
        ).fetchall()
        parsed_vitals = []
        for v in raw_vitals:
            dt = _parse_utc_iso(v["timestamp"])
            if dt is not None and dt >= vitals_cutoff_dt:
                parsed_vitals.append((dt, int(v["id"]), dict(v)))
        parsed_vitals.sort(key=lambda item: (item[0], item[1]))
        vitals_history = [v for _, _, v in parsed_vitals]
        devices = [dict(d) for d in conn.execute("SELECT * FROM smart_devices ORDER BY id ASC").fetchall()]

    anomalies = detect_multimodal_anomalies()
    elapsed = (now - _last_tick_at).total_seconds()
    next_in = max(0, int(SIM_INTERVAL_SECONDS - (elapsed % SIM_INTERVAL_SECONDS)))

    return {
        "profile": profile,
        "latest_reading": latest,
        "readings": readings,
        "events": events,
        "latest_vital": latest_vital,
        "vitals_history": vitals_history,
        "devices": devices,
        "anomalies": anomalies,
        "sim_interval_seconds": SIM_INTERVAL_SECONDS,
        "next_reading_in_seconds": next_in,
    }


@app.get("/api/analytics")
async def get_analytics(days: int = Query(default=14, ge=1, le=30)):
    return await asyncio.to_thread(compute_glycemic_metrics, days)


@app.get("/api/predict")
async def get_prediction(horizon: int = Query(default=120, ge=15, le=180)):
    return await asyncio.to_thread(predict_glucose_ml, horizon)


@app.post("/api/ingest")
async def ingest_reading(payload: Optional[IngestReadingRequest] = None):
    global _last_tick_at
    if payload is None or payload.glucose is None:
        res = step_simulation(force=True)
        _last_tick_at = datetime.now(timezone.utc)
        return {"status": "simulated", "reading": res}

    now = datetime.now(timezone.utc).replace(microsecond=0)
    with get_db() as conn:
        last = _fetch_latest_valid_row(conn, "glucose_readings")
        last_dt_raw = _parse_utc_iso(last["timestamp"]) if last else None
        if last and last_dt_raw is not None:
            last_dt = last_dt_raw.replace(microsecond=0)
            if now <= last_dt_raw:
                now = last_dt + timedelta(seconds=1)
            dt_min = max(5.0, (now - last_dt).total_seconds() / 60.0)
            raw_rate = (payload.glucose - float(last["glucose"])) / dt_min
            rate = max(-4.5, min(4.5, raw_rate))
        else:
            rate = 0.0
        arrow = compute_trend_arrow(rate)
        iob, cob, _, _, _ = calculate_iob_cob(conn, now)
        conn.execute(
            "INSERT INTO glucose_readings (timestamp, glucose, trend_rate, trend_arrow, iob, cob, source) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (now.isoformat(), round(payload.glucose, 1), round(rate, 2), arrow, iob, cob, payload.source),
        )
        conn.commit()
    _last_tick_at = datetime.now(timezone.utc)
    return {
        "status": "ingested",
        "reading": {
            "timestamp": now.isoformat(),
            "glucose": round(payload.glucose, 1),
            "trend_rate": round(rate, 2),
            "trend_arrow": arrow,
            "iob": iob,
            "cob": cob,
            "source": payload.source,
        },
    }


NIGHTSCOUT_ARROW_MAP = {
    "DoubleUp": ("⇈", 3.2),
    "SingleUp": ("↑", 2.2),
    "FortyFiveUp": ("↗", 1.3),
    "Flat": ("→", 0.0),
    "FortyFiveDown": ("↘", -1.3),
    "SingleDown": ("↓", -2.2),
    "DoubleDown": ("⇊", -3.2),
}


@app.post("/api/v1/entries")
async def nightscout_ingest(payload: Any = Body(...)):
    """Nightscout-compatible REST upload endpoint (xDrip+, Juggluco, Loop, iOS)."""
    global _last_tick_at
    if isinstance(payload, dict):
        entries = [payload]
    elif isinstance(payload, list) and len(payload) > 0:
        entries = payload
    else:
        raise HTTPException(
            status_code=422,
            detail="Payload Nightscout non valido: atteso oggetto o lista non vuota di voci",
        )

    validated_entries = []
    for item in entries:
        if not isinstance(item, dict):
            raise HTTPException(status_code=422, detail="Ogni voce Nightscout deve essere un oggetto JSON")
        sgv = item.get("sgv")
        if sgv is None or isinstance(sgv, bool) or not isinstance(sgv, (int, float)):
            raise HTTPException(status_code=422, detail=f"Valore 'sgv' non valido (atteso 20..600): {sgv!r}")
        try:
            sgv_num = float(sgv)
        except (ValueError, TypeError, OverflowError):
            raise HTTPException(status_code=422, detail=f"Valore 'sgv' non valido (atteso 20..600): {sgv!r}")
        if not math.isfinite(sgv_num) or not (20.0 <= sgv_num <= 600.0):
            raise HTTPException(status_code=422, detail=f"Valore 'sgv' non valido (atteso 20..600): {sgv!r}")

        has_explicit_ts = item.get("dateString") is not None or item.get("date") is not None
        entry_dt = _parse_nightscout_timestamp(item)
        ts_iso = entry_dt.isoformat()

        raw_dir = item.get("direction")
        if raw_dir is not None and not isinstance(raw_dir, str):
            raise HTTPException(status_code=422, detail=f"Campo 'direction' non valido: {raw_dir!r}")
        direction = raw_dir.strip() if isinstance(raw_dir, str) and raw_dir.strip() else "Flat"
        arrow, default_rate = NIGHTSCOUT_ARROW_MAP.get(direction, ("→", 0.0))

        raw_dev = item.get("device")
        device = raw_dev.strip() if isinstance(raw_dev, str) and raw_dev.strip() else "nightscout_bridge"
        validated_entries.append((has_explicit_ts, ts_iso, entry_dt, round(float(sgv), 1), default_rate, arrow, device))

    ingested = 0
    with get_db() as conn:
        last = _fetch_latest_valid_row(conn, "glucose_readings", "timestamp")
        last_dt: Optional[datetime] = None
        if last and last["timestamp"]:
            parsed_last = _parse_utc_iso(last["timestamp"])
            if parsed_last is not None:
                last_dt = parsed_last.replace(microsecond=0)

        for has_explicit_ts, ts_iso, entry_dt, sgv_val, default_rate, arrow, device in validated_entries:
            if not has_explicit_ts and last_dt is not None and entry_dt <= last_dt:
                entry_dt = last_dt + timedelta(seconds=1)
                ts_iso = entry_dt.isoformat()
            if last_dt is None or entry_dt > last_dt:
                last_dt = entry_dt

            iob, cob, _, _, _ = calculate_iob_cob(conn, entry_dt)
            conn.execute(
                "INSERT INTO glucose_readings (timestamp, glucose, trend_rate, trend_arrow, iob, cob, source) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (ts_iso, sgv_val, default_rate, arrow, iob, cob, device),
            )
            ingested += 1
        conn.commit()
    if ingested > 0:
        _last_tick_at = datetime.now(timezone.utc)
    return {"status": "ok", "ingested": ingested}


@app.post("/api/events")
async def create_event(ev: EventCreateRequest):
    ts = (
        _parse_iso_utc(ev.timestamp).isoformat()
        if ev.timestamp is not None
        else datetime.now(timezone.utc).replace(microsecond=0).isoformat()
    )
    with get_db() as conn:
        cur = conn.execute(
            "INSERT INTO events (timestamp, event_type, title, carbs, glycemic_index, insulin_units, insulin_type, duration_min, intensity, notes) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                ts,
                ev.event_type,
                ev.title,
                ev.carbs,
                ev.glycemic_index,
                ev.insulin_units,
                ev.insulin_type,
                ev.duration_min,
                ev.intensity,
                ev.notes,
            ),
        )
        conn.commit()
        event_id = cur.lastrowid
    return {"status": "created", "id": event_id, "timestamp": ts}


@app.post("/api/vitals")
async def create_vitals(v: VitalsCreateRequest):
    now = datetime.now(timezone.utc).replace(microsecond=0)
    with get_db() as conn:
        last_vital = _fetch_latest_valid_row(conn, "vitals", "timestamp")
        if last_vital and last_vital["timestamp"]:
            parsed_vital = _parse_utc_iso(last_vital["timestamp"])
            if parsed_vital is not None:
                last_vital_dt = parsed_vital.replace(microsecond=0)
                if now <= parsed_vital:
                    now = last_vital_dt + timedelta(seconds=1)
        ts = now.isoformat()
        cur = conn.execute(
            "INSERT INTO vitals (timestamp, heart_rate, hrv, systolic_bp, diastolic_bp, spo2, body_temp, steps, sleep_score) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (ts, v.heart_rate, v.hrv, v.systolic_bp, v.diastolic_bp, v.spo2, v.body_temp, v.steps, v.sleep_score),
        )
        _sync_live_hospital_patient_vitals(conn)
        conn.commit()
        vital_id = cur.lastrowid
    return {"status": "created", "id": vital_id, "timestamp": ts}


@app.patch("/api/profile")
async def update_profile(payload: ProfileUpdateRequest):
    updates: Dict[str, Any] = payload.model_dump(exclude_none=True)
    if not updates:
        raise HTTPException(status_code=400, detail="Nessun campo da aggiornare")
    if "simulation_paused" in updates:
        updates["simulation_paused"] = 1 if updates["simulation_paused"] else 0

    with get_db() as conn:
        current = conn.execute("SELECT * FROM user_profile WHERE id = 1").fetchone()
        eff_low = updates.get("target_low", current["target_low"] if current else 70)
        eff_high = updates.get("target_high", current["target_high"] if current else 180)
        _validate_target_range(eff_low, eff_high)

        set_clause = ", ".join(f"{k} = ?" for k in updates.keys())
        values = list(updates.values())
        conn.execute(f"UPDATE user_profile SET {set_clause} WHERE id = 1", values)

        hp_map = {
            "name": "full_name",
            "age": "age",
            "diabetes_type": "diabetes_type",
            "target_low": "target_low",
            "target_high": "target_high",
            "carb_ratio": "carb_ratio",
            "isf": "isf",
            "basal_units": "basal_units",
        }
        hp_updates = {hp_map[k]: v for k, v in updates.items() if k in hp_map}
        if hp_updates:
            hp_set = ", ".join(f"{k} = ?" for k in hp_updates.keys())
            conn.execute(
                f"UPDATE hospital_patients SET {hp_set} WHERE is_live_patient = 1",
                list(hp_updates.values()),
            )

        conn.commit()
        profile = dict(conn.execute("SELECT * FROM user_profile WHERE id = 1").fetchone())
    return {"status": "updated", "profile": profile}


@app.get("/api/ollama/models")
async def get_ollama_models():
    return await list_ollama_models()


@app.get("/api/assistant/context")
async def get_assistant_context():
    return {"context": await asyncio.to_thread(build_patient_context)}


@app.get("/api/assistant/history")
async def get_chat_history():
    with get_db() as conn:
        rows = conn.execute(
            "SELECT id, timestamp, role, model, content FROM ("
            "SELECT id, timestamp, role, model, content FROM chat_history ORDER BY id DESC LIMIT 60"
            ") ORDER BY id ASC"
        ).fetchall()
    return {"messages": [dict(r) for r in rows]}


@app.delete("/api/assistant/history")
async def clear_chat_history():
    with get_db() as conn:
        conn.execute("DELETE FROM chat_history")
        conn.commit()
    return {"status": "cleared"}


@app.post("/api/assistant/chat/stream")
async def assistant_chat_stream(req: ChatRequest):
    user_ts = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
    with get_db() as conn:
        history_rows = conn.execute(
            "SELECT role, content FROM chat_history ORDER BY id DESC LIMIT 10"
        ).fetchall()
        history = [{"role": r["role"], "content": r["content"]} for r in reversed(history_rows)]

    async def event_generator():
        full_reply: List[str] = []
        try:
            async for sse_line in stream_ollama_chat(req.model, req.message, history):
                yield sse_line
                if sse_line.startswith("data: "):
                    try:
                        data = json.loads(sse_line[6:].strip())
                        tok = data.get("token") if isinstance(data, dict) else None
                        if isinstance(tok, str) and tok:
                            full_reply.append(tok)
                    except Exception:
                        pass
        finally:
            reply_text = "".join(full_reply).strip()
            if reply_text:
                reply_ts = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
                with get_db() as conn:
                    conn.execute(
                        "INSERT INTO chat_history (timestamp, role, model, content) VALUES (?, 'user', ?, ?)",
                        (user_ts, req.model, req.message),
                    )
                    conn.execute(
                        "INSERT INTO chat_history (timestamp, role, model, content) VALUES (?, 'assistant', ?, ?)",
                        (reply_ts, req.model, reply_text),
                    )
                    conn.commit()

    return StreamingResponse(event_generator(), media_type="text/event-stream")


# --- Smart Devices (Apple Watch, Garmin, Oura, Fitbit) ---


class DeviceSyncRequest(BaseModel):
    provider: str = Field(default="apple_watch", pattern="^(apple_watch|garmin|oura|fitbit)$")
    heart_rate: Optional[int] = Field(default=None, ge=30, le=220)
    hrv: Optional[int] = Field(default=None, ge=5, le=200)
    stress_level: Optional[int] = Field(default=None, ge=0, le=100)
    sleep_hours: Optional[float] = Field(default=None, ge=0, le=24, allow_inf_nan=False)
    deep_sleep_min: Optional[int] = Field(default=None, ge=0, le=600)
    sleep_score: Optional[int] = Field(default=None, ge=0, le=100)
    active_calories: Optional[int] = Field(default=None, ge=0, le=10000)
    steps: Optional[int] = Field(default=None, ge=0, le=100000)
    resting_hr: Optional[int] = Field(default=None, ge=30, le=140)
    workout_title: Optional[str] = None
    workout_minutes: Optional[int] = Field(default=None, ge=0, le=600)
    workout_intensity: Optional[str] = Field(default=None, pattern="^(light|moderate|vigorous)$")

    @field_validator(
        "heart_rate",
        "hrv",
        "stress_level",
        "sleep_hours",
        "deep_sleep_min",
        "sleep_score",
        "active_calories",
        "steps",
        "resting_hr",
        "workout_minutes",
        mode="before",
    )
    @classmethod
    def _reject_bool_numeric(cls, v: Any) -> Any:
        return _reject_bool_value(v)

    @field_validator("workout_title")
    @classmethod
    def _normalize_workout_title(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        s = v.strip()
        return s or None


class AnomalyAskRequest(BaseModel):
    model: str = Field(default=DEFAULT_MODEL, min_length=1)

    @field_validator("model")
    @classmethod
    def _strip_non_empty(cls, v: str) -> str:
        s = v.strip()
        if not s:
            raise ValueError("Il campo 'model' non può essere vuoto")
        return s


class AnomalyAckRequest(BaseModel):
    user_feedback: str = ""


@app.get("/api/devices")
async def list_devices():
    with get_db() as conn:
        rows = conn.execute("SELECT * FROM smart_devices ORDER BY id ASC").fetchall()
    return {"devices": [dict(r) for r in rows]}


@app.post("/api/devices/{provider}/toggle")
async def toggle_device(provider: str):
    with get_db() as conn:
        dev = conn.execute("SELECT * FROM smart_devices WHERE provider = ?", (provider,)).fetchone()
        if not dev:
            raise HTTPException(status_code=404, detail="Dispositivo non trovato")
        new_state = 0 if dev["connected"] else 1
        conn.execute("UPDATE smart_devices SET connected = ? WHERE provider = ?", (new_state, provider))
        conn.commit()
        updated = dict(conn.execute("SELECT * FROM smart_devices WHERE provider = ?", (provider,)).fetchone())
    return {"status": "updated", "device": updated}


@app.post("/api/devices/sync")
async def sync_device(req: DeviceSyncRequest):
    synced = sync_smart_device(req.provider, req.model_dump(exclude_none=True))
    with get_db() as conn:
        _sync_live_hospital_patient_vitals(conn)
        conn.commit()
    anomalies = detect_multimodal_anomalies()
    return {"status": "synced", "telemetry": synced, "anomalies": anomalies}


# --- Multimodal Anomaly Detection & Proactive LLM Check-in ---


@app.get("/api/anomalies")
async def get_anomalies():
    anomalies = detect_multimodal_anomalies()
    return {"anomalies": anomalies}


@app.post("/api/anomalies/{anomaly_id}/ask-llm")
async def ask_llm_about_anomaly(
    anomaly_id: int = ApiPath(..., ge=SQLITE_INT64_MIN, le=SQLITE_INT64_MAX),
    req: AnomalyAskRequest = Body(default_factory=AnomalyAskRequest),
):
    with get_db() as conn:
        row = conn.execute("SELECT * FROM anomalies WHERE id = ?", (anomaly_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Anomalia non trovata")
        anomaly = dict(row)

    question = await generate_anomaly_checkin(req.model, anomaly)
    now = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
    with get_db() as conn:
        conn.execute("UPDATE anomalies SET llm_question = ? WHERE id = ?", (question, anomaly_id))
        conn.execute(
            "INSERT INTO chat_history (timestamp, role, model, content) VALUES (?, 'assistant', ?, ?)",
            (now, req.model, question),
        )
        conn.commit()
    return {"status": "ok", "anomaly_id": anomaly_id, "question": question}


@app.post("/api/anomalies/{anomaly_id}/ack")
async def acknowledge_anomaly(
    anomaly_id: int = ApiPath(..., ge=SQLITE_INT64_MIN, le=SQLITE_INT64_MAX),
    req: AnomalyAckRequest = Body(default_factory=AnomalyAckRequest),
):
    with get_db() as conn:
        cur = conn.execute(
            "UPDATE anomalies SET status = 'acknowledged', user_feedback = ? WHERE id = ?",
            (req.user_feedback, anomaly_id),
        )
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="Anomalia non trovata")
        conn.commit()
    return {"status": "acknowledged", "id": anomaly_id}


# --- Endocrinology Physician Backoffice ---


class DoctorRecommendRequest(BaseModel):
    model: str = Field(default=DEFAULT_MODEL, min_length=1)
    query: Optional[str] = None
    days: int = Field(default=14, ge=1, le=30)
    save_note: bool = True
    patient_id: Optional[int] = Field(default=None, ge=SQLITE_INT64_MIN, le=SQLITE_INT64_MAX)

    @field_validator("model")
    @classmethod
    def _strip_non_empty(cls, v: str) -> str:
        s = v.strip()
        if not s:
            raise ValueError("Il campo 'model' non può essere vuoto")
        return s

    @field_validator("days", "patient_id", mode="before")
    @classmethod
    def _reject_bool_numeric(cls, v: Any) -> Any:
        return _reject_bool_value(v)


class DoctorNoteRequest(BaseModel):
    author: str = "Dr. Endocrinologo"
    category: str = "terapia"
    content: str = Field(..., min_length=2)
    patient_id: Optional[int] = Field(default=None, ge=SQLITE_INT64_MIN, le=SQLITE_INT64_MAX)

    @field_validator("author", "category")
    @classmethod
    def _strip_non_empty_meta(cls, v: str) -> str:
        s = v.strip()
        if not s:
            raise ValueError("Il campo non può essere vuoto")
        return s

    @field_validator("content")
    @classmethod
    def _strip_non_empty_content(cls, v: str) -> str:
        s = v.strip()
        if len(s) < 2:
            raise ValueError("Il campo 'content' deve contenere almeno 2 caratteri non vuoti")
        return s

    @field_validator("patient_id", mode="before")
    @classmethod
    def _reject_bool_patient_id(cls, v: Any) -> Any:
        return _reject_bool_value(v)


@app.get("/api/doctor/overview")
async def get_doctor_overview(days: int = Query(default=14, ge=1, le=30)):
    report = compute_endocrinology_report(days=days)
    with get_db() as conn:
        notes = [
            dict(n)
            for n in conn.execute(
                "SELECT * FROM doctor_notes WHERE patient_id = 1 OR patient_id IS NULL ORDER BY id DESC LIMIT 20"
            ).fetchall()
        ]
    return {"report": report, "notes": notes}


@app.post("/api/doctor/recommendations")
async def create_doctor_recommendations(req: DoctorRecommendRequest):
    with get_db() as conn:
        if req.patient_id is not None:
            row = conn.execute(
                "SELECT id FROM hospital_patients WHERE id = ?",
                (req.patient_id,),
            ).fetchone()
            if not row:
                raise HTTPException(status_code=404, detail="Paziente non trovato")
            target_patient_id: Optional[int] = int(row["id"])
        else:
            live_row = conn.execute(
                "SELECT id FROM hospital_patients WHERE is_live_patient = 1 ORDER BY id ASC LIMIT 1"
            ).fetchone()
            if not live_row:
                live_row = conn.execute(
                    "SELECT id FROM hospital_patients ORDER BY id ASC LIMIT 1"
                ).fetchone()
            target_patient_id = int(live_row["id"]) if live_row else None
            if target_patient_id is None:
                raise HTTPException(status_code=404, detail="Paziente non trovato")

    advice = await generate_doctor_recommendations(
        req.model,
        req.query,
        req.days,
        patient_id=target_patient_id,
    )
    if req.save_note and advice:
        now = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
        with get_db() as conn:
            conn.execute(
                "INSERT INTO doctor_notes (patient_id, timestamp, author, model, category, content) VALUES (?, ?, ?, ?, ?, ?)",
                (target_patient_id, now, "Consulente AI Endocrinologia", req.model, "ai_terapia", advice),
            )
            conn.commit()
    return {
        "status": "ok",
        "model": req.model,
        "recommendation": advice,
        "patient_id": target_patient_id,
    }


@app.post("/api/doctor/notes")
async def create_doctor_note(req: DoctorNoteRequest):
    now = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
    with get_db() as conn:
        if req.patient_id is not None:
            exists = conn.execute("SELECT id FROM hospital_patients WHERE id = ?", (req.patient_id,)).fetchone()
            if not exists:
                raise HTTPException(status_code=404, detail="Paziente non trovato")
        cur = conn.execute(
            "INSERT INTO doctor_notes (patient_id, timestamp, author, model, category, content) VALUES (?, ?, ?, '', ?, ?)",
            (req.patient_id, now, req.author, req.category, req.content),
        )
        conn.commit()
        note_id = cur.lastrowid
    return {"status": "created", "id": note_id, "timestamp": now, "patient_id": req.patient_id}


class DoctorChatRequest(BaseModel):
    model: str = Field(..., min_length=1)
    message: str = Field(..., min_length=1)
    scope: str = Field(default="institute", pattern="^(institute|my_patients)$")
    physician: str = "Dr.ssa Elena Conti"
    days: int = Field(default=14, ge=1, le=30)
    history: List[Dict[str, str]] = Field(default_factory=list)

    @field_validator("days", mode="before")
    @classmethod
    def _reject_bool_numeric(cls, v: Any) -> Any:
        return _reject_bool_value(v)

    @field_validator("model", "message")
    @classmethod
    def _strip_non_empty(cls, v: str) -> str:
        s = v.strip()
        if not s:
            raise ValueError("Il campo non può essere vuoto")
        return s


@app.get("/api/doctor/cohort")
async def get_doctor_cohort(
    scope: str = Query(default="institute", pattern="^(institute|my_patients)$"),
    physician: str = Query(default="Dr.ssa Elena Conti"),
    days: int = Query(default=14, ge=1, le=30),
):
    with get_db() as conn:
        _sync_live_hospital_patient_vitals(conn)
        conn.commit()
    return compute_cohort_dashboard(scope=scope, physician=physician, days=days)


@app.post("/api/doctor/chat/stream")
async def doctor_chat_stream(req: DoctorChatRequest):
    async def event_generator():
        async for sse_line in stream_doctor_chat(
            model=req.model,
            user_message=req.message,
            history=req.history,
            scope=req.scope,
            physician=req.physician,
            days=req.days,
        ):
            yield sse_line

    return StreamingResponse(event_generator(), media_type="text/event-stream")


class PatientUpdateRequest(BaseModel):
    full_name: Optional[str] = None
    age: Optional[int] = Field(default=None, ge=1, le=120)
    diabetes_type: Optional[str] = None
    physician: Optional[str] = None
    unit_ward: Optional[str] = None
    target_low: Optional[int] = Field(default=None, ge=50, le=120)
    target_high: Optional[int] = Field(default=None, ge=120, le=300)
    carb_ratio: Optional[float] = Field(default=None, ge=1, le=50, allow_inf_nan=False)
    isf: Optional[float] = Field(default=None, ge=5, le=200, allow_inf_nan=False)
    basal_units: Optional[float] = Field(default=None, ge=0, le=150, allow_inf_nan=False)
    clinical_notes: Optional[str] = None

    @field_validator("age", "target_low", "target_high", "carb_ratio", "isf", "basal_units", mode="before")
    @classmethod
    def _reject_bool_numeric(cls, v: Any) -> Any:
        return _reject_bool_value(v)

    @field_validator("full_name", "diabetes_type", "physician", "unit_ward")
    @classmethod
    def _strip_optional_non_empty(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        s = v.strip()
        if not s:
            raise ValueError("Il campo non può essere vuoto")
        return s


class LabCreateRequest(BaseModel):
    test_date: str
    test_name: str
    value: str
    unit: str
    ref_range: str = ""
    status: str = "normale"

    @field_validator("test_date", "test_name", "value", "unit", "status")
    @classmethod
    def _strip_required_non_empty(cls, v: str) -> str:
        s = v.strip()
        if not s:
            raise ValueError("Il campo non può essere vuoto")
        return s


class MedicationCreateRequest(BaseModel):
    name: str
    category: str = "insulina_rapida"
    dosage: str
    schedule: str
    notes: str = ""
    active: bool = True

    @field_validator("name", "category", "dosage", "schedule")
    @classmethod
    def _strip_required_non_empty(cls, v: str) -> str:
        s = v.strip()
        if not s:
            raise ValueError("Il campo non può essere vuoto")
        return s


class MedicationUpdateRequest(BaseModel):
    dosage: Optional[str] = None
    schedule: Optional[str] = None
    notes: Optional[str] = None
    active: Optional[bool] = None

    @field_validator("dosage", "schedule")
    @classmethod
    def _strip_optional_non_empty(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        s = v.strip()
        if not s:
            raise ValueError("Il campo non può essere vuoto")
        return s


@app.get("/api/doctor/patients/{patient_id}")
async def get_patient_record(
    patient_id: int = ApiPath(..., ge=SQLITE_INT64_MIN, le=SQLITE_INT64_MAX),
    days: int = Query(default=14, ge=1, le=30),
):
    with get_db() as conn:
        row = conn.execute("SELECT * FROM hospital_patients WHERE id = ?", (patient_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Paziente non trovato")
        patient = _parse_patient_row(row)

        labs = [
            dict(l)
            for l in conn.execute(
                "SELECT * FROM patient_labs WHERE patient_id = ? ORDER BY test_date DESC, id DESC",
                (patient_id,),
            ).fetchall()
        ]
        meds = [
            dict(m)
            for m in conn.execute(
                "SELECT * FROM patient_medications WHERE patient_id = ? ORDER BY active DESC, id ASC",
                (patient_id,),
            ).fetchall()
        ]
        if patient.get("is_live_patient") or patient_id == 1:
            notes_rows = conn.execute(
                "SELECT * FROM doctor_notes WHERE patient_id = ? OR patient_id IS NULL ORDER BY id DESC LIMIT 15",
                (patient_id,),
            ).fetchall()
        else:
            notes_rows = conn.execute(
                "SELECT * FROM doctor_notes WHERE patient_id = ? ORDER BY id DESC LIMIT 15",
                (patient_id,),
            ).fetchall()
        notes = [dict(n) for n in notes_rows]

        live_report = None
        devices = []
        latest_vital = None
        recent_events = []
        if patient.get("is_live_patient"):
            _sync_live_hospital_patient_vitals(conn)
            conn.commit()
            live_report = compute_endocrinology_report(days=days)
            devices = [dict(d) for d in conn.execute("SELECT * FROM smart_devices ORDER BY id ASC").fetchall()]
            lv = _fetch_latest_valid_row(conn, "vitals")
            latest_vital = lv
            raw_events = conn.execute("SELECT * FROM events").fetchall()
            parsed_events = []
            for e in raw_events:
                dt = _parse_utc_iso(e["timestamp"])
                if dt is not None:
                    parsed_events.append((dt, int(e["id"]), dict(e)))
            parsed_events.sort(key=lambda item: (item[0], item[1]), reverse=True)
            recent_events = [e for _, _, e in parsed_events[:15]]
            # Sync latest CGM reading, profile targets/demographics, and live KPIs/alerts into patient record
            lg = _fetch_latest_valid_row(conn, "glucose_readings", "glucose, trend_arrow")
            prof = conn.execute("SELECT * FROM user_profile WHERE id = 1").fetchone()
            apply_live_patient_report(
                patient,
                live_report=live_report,
                latest_glucose=lg,
                latest_vital=lv,
                profile=prof,
            )

    decision_support = build_therapeutic_decision_support(
        patient,
        labs,
        meds,
        live_report if (live_report and "error" not in live_report) else None,
    )

    return {
        "patient": patient,
        "labs": labs,
        "medications": meds,
        "notes": notes,
        "live_report": live_report,
        "devices": devices,
        "latest_vital": latest_vital,
        "recent_events": recent_events,
        "decision_support": decision_support,
    }


@app.patch("/api/doctor/patients/{patient_id}")
async def update_patient_record(
    req: PatientUpdateRequest,
    patient_id: int = ApiPath(..., ge=SQLITE_INT64_MIN, le=SQLITE_INT64_MAX),
):
    updates = req.model_dump(exclude_none=True)
    if not updates:
        raise HTTPException(status_code=400, detail="Nessun campo da aggiornare")

    with get_db() as conn:
        row = conn.execute("SELECT * FROM hospital_patients WHERE id = ?", (patient_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Paziente non trovato")

        eff_low = updates.get("target_low", row["target_low"])
        eff_high = updates.get("target_high", row["target_high"])
        _validate_target_range(eff_low, eff_high)

        set_clause = ", ".join(f"{k} = ?" for k in updates.keys())
        conn.execute(f"UPDATE hospital_patients SET {set_clause} WHERE id = ?", list(updates.values()) + [patient_id])

        # Sync therapy targets to user_profile if this is the live patient
        if row["is_live_patient"]:
            prof_map = {
                "full_name": "name",
                "age": "age",
                "diabetes_type": "diabetes_type",
                "target_low": "target_low",
                "target_high": "target_high",
                "carb_ratio": "carb_ratio",
                "isf": "isf",
                "basal_units": "basal_units",
            }
            prof_updates = {prof_map[k]: v for k, v in updates.items() if k in prof_map}
            if prof_updates:
                p_set = ", ".join(f"{k} = ?" for k in prof_updates.keys())
                conn.execute(f"UPDATE user_profile SET {p_set} WHERE id = 1", list(prof_updates.values()))

        conn.commit()
        updated = _parse_patient_row(
            conn.execute("SELECT * FROM hospital_patients WHERE id = ?", (patient_id,)).fetchone()
        )
    return {"status": "updated", "patient": updated}


@app.post("/api/doctor/patients/{patient_id}/labs")
async def add_patient_lab(
    req: LabCreateRequest,
    patient_id: int = ApiPath(..., ge=SQLITE_INT64_MIN, le=SQLITE_INT64_MAX),
):
    with get_db() as conn:
        exists = conn.execute("SELECT id FROM hospital_patients WHERE id = ?", (patient_id,)).fetchone()
        if not exists:
            raise HTTPException(status_code=404, detail="Paziente non trovato")
        cur = conn.execute(
            "INSERT INTO patient_labs (patient_id, test_date, test_name, value, unit, ref_range, status) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (patient_id, req.test_date, req.test_name, req.value, req.unit, req.ref_range, req.status),
        )
        conn.commit()
        lab_id = cur.lastrowid
    return {"status": "created", "id": lab_id}


@app.delete("/api/doctor/labs/{lab_id}")
async def delete_patient_lab(lab_id: int = ApiPath(..., ge=SQLITE_INT64_MIN, le=SQLITE_INT64_MAX)):
    with get_db() as conn:
        cur = conn.execute("DELETE FROM patient_labs WHERE id = ?", (lab_id,))
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="Esame di laboratorio non trovato")
        conn.commit()
    return {"status": "deleted", "id": lab_id}


@app.post("/api/doctor/patients/{patient_id}/medications")
async def add_patient_medication(
    req: MedicationCreateRequest,
    patient_id: int = ApiPath(..., ge=SQLITE_INT64_MIN, le=SQLITE_INT64_MAX),
):
    with get_db() as conn:
        exists = conn.execute("SELECT id FROM hospital_patients WHERE id = ?", (patient_id,)).fetchone()
        if not exists:
            raise HTTPException(status_code=404, detail="Paziente non trovato")
        cur = conn.execute(
            "INSERT INTO patient_medications (patient_id, name, category, dosage, schedule, notes, active) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (patient_id, req.name, req.category, req.dosage, req.schedule, req.notes, 1 if req.active else 0),
        )
        conn.commit()
        med_id = cur.lastrowid
    return {"status": "created", "id": med_id}


@app.patch("/api/doctor/medications/{med_id}")
async def update_patient_medication(
    req: MedicationUpdateRequest,
    med_id: int = ApiPath(..., ge=SQLITE_INT64_MIN, le=SQLITE_INT64_MAX),
):
    updates = req.model_dump(exclude_none=True)
    if not updates:
        raise HTTPException(status_code=400, detail="Nessun campo da aggiornare")
    if "active" in updates:
        updates["active"] = 1 if updates["active"] else 0
    set_clause = ", ".join(f"{k} = ?" for k in updates.keys())
    with get_db() as conn:
        cur = conn.execute(
            f"UPDATE patient_medications SET {set_clause} WHERE id = ?",
            list(updates.values()) + [med_id],
        )
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="Terapia farmacologica non trovata")
        conn.commit()
    return {"status": "updated", "id": med_id}


@app.delete("/api/doctor/medications/{med_id}")
async def delete_patient_medication(med_id: int = ApiPath(..., ge=SQLITE_INT64_MIN, le=SQLITE_INT64_MAX)):
    with get_db() as conn:
        cur = conn.execute("DELETE FROM patient_medications WHERE id = ?", (med_id,))
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="Terapia farmacologica non trovata")
        conn.commit()
    return {"status": "deleted", "id": med_id}
