import asyncio
import json
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional, List, Dict, Any

from fastapi import FastAPI, HTTPException, Query, Body
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .database import init_db, get_db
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
)
from .ollama_client import (
    list_ollama_models,
    build_patient_context,
    stream_ollama_chat,
    generate_anomaly_checkin,
    generate_doctor_recommendations,
    stream_doctor_chat,
)

SIM_INTERVAL_SECONDS = 30
STATIC_DIR = Path(__file__).resolve().parent / "static"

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


# --- Pydantic Schemas ---


class IngestReadingRequest(BaseModel):
    glucose: Optional[float] = Field(default=None, ge=20, le=600)
    source: str = "manual_sensor"


class EventCreateRequest(BaseModel):
    event_type: str = Field(..., pattern="^(meal|insulin|exercise)$")
    title: str = Field(..., min_length=1, max_length=120)
    carbs: float = Field(default=0.0, ge=0, le=500)
    glycemic_index: str = Field(default="medium", pattern="^(low|medium|high)$")
    insulin_units: float = Field(default=0.0, ge=0, le=100)
    insulin_type: str = Field(default="rapid", pattern="^(rapid|basal)$")
    duration_min: int = Field(default=0, ge=0, le=600)
    intensity: str = Field(default="moderate", pattern="^(light|moderate|vigorous)$")
    notes: str = ""
    timestamp: Optional[str] = None


class VitalsCreateRequest(BaseModel):
    heart_rate: int = Field(..., ge=30, le=220)
    hrv: int = Field(..., ge=5, le=200)
    systolic_bp: int = Field(..., ge=70, le=240)
    diastolic_bp: int = Field(..., ge=40, le=140)
    spo2: float = Field(..., ge=70.0, le=100.0)
    body_temp: float = Field(..., ge=34.0, le=42.0)
    steps: int = Field(default=0, ge=0, le=100000)
    sleep_score: int = Field(default=80, ge=0, le=100)


class ProfileUpdateRequest(BaseModel):
    name: Optional[str] = None
    age: Optional[int] = Field(default=None, ge=1, le=120)
    diabetes_type: Optional[str] = None
    target_low: Optional[int] = Field(default=None, ge=50, le=120)
    target_high: Optional[int] = Field(default=None, ge=120, le=300)
    carb_ratio: Optional[float] = Field(default=None, ge=1, le=50)
    isf: Optional[float] = Field(default=None, ge=5, le=200)
    basal_units: Optional[float] = Field(default=None, ge=0, le=150)
    unit: Optional[str] = Field(default=None, pattern="^(mg/dL|mmol/L)$")
    simulation_paused: Optional[bool] = None
    simulation_scenario: Optional[str] = Field(
        default=None,
        pattern="^(normal|post_meal_spike|hypo_risk|dawn_phenomenon|exercise_drop)$",
    )


class ChatRequest(BaseModel):
    model: str = Field(..., min_length=1)
    message: str = Field(..., min_length=1)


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
    cutoff = (now - timedelta(hours=hours)).isoformat()

    with get_db() as conn:
        profile = dict(conn.execute("SELECT * FROM user_profile WHERE id = 1").fetchone())
        latest = conn.execute("SELECT * FROM glucose_readings ORDER BY timestamp DESC LIMIT 1").fetchone()
        readings = [
            dict(r)
            for r in conn.execute(
                "SELECT timestamp, glucose, trend_rate, trend_arrow, iob, cob, source "
                "FROM glucose_readings WHERE timestamp >= ? ORDER BY timestamp ASC",
                (cutoff,),
            ).fetchall()
        ]
        events = [
            dict(e)
            for e in conn.execute(
                "SELECT * FROM events WHERE timestamp >= ? ORDER BY timestamp DESC LIMIT 50",
                (cutoff,),
            ).fetchall()
        ]
        latest_vital = conn.execute("SELECT * FROM vitals ORDER BY timestamp DESC LIMIT 1").fetchone()
        vitals_history = [
            dict(v)
            for v in conn.execute(
                "SELECT * FROM vitals WHERE timestamp >= ? ORDER BY timestamp ASC",
                ((now - timedelta(hours=max(hours, 24))).isoformat(),),
            ).fetchall()
        ]
        devices = [dict(d) for d in conn.execute("SELECT * FROM smart_devices ORDER BY id ASC").fetchall()]

    anomalies = detect_multimodal_anomalies()
    elapsed = (now - _last_tick_at).total_seconds()
    next_in = max(0, int(SIM_INTERVAL_SECONDS - (elapsed % SIM_INTERVAL_SECONDS)))

    return {
        "profile": profile,
        "latest_reading": dict(latest) if latest else None,
        "readings": readings,
        "events": events,
        "latest_vital": dict(latest_vital) if latest_vital else None,
        "vitals_history": vitals_history,
        "devices": devices,
        "anomalies": anomalies,
        "sim_interval_seconds": SIM_INTERVAL_SECONDS,
        "next_reading_in_seconds": next_in,
    }


@app.get("/api/analytics")
async def get_analytics(days: int = Query(default=14, ge=1, le=30)):
    return compute_glycemic_metrics(days=days)


@app.get("/api/predict")
async def get_prediction(horizon: int = Query(default=120, ge=15, le=180)):
    return predict_glucose_ml(horizon_minutes=horizon)


@app.post("/api/ingest")
async def ingest_reading(payload: Optional[IngestReadingRequest] = None):
    global _last_tick_at
    if payload is None or payload.glucose is None:
        res = step_simulation(force=True)
        _last_tick_at = datetime.now(timezone.utc)
        return {"status": "simulated", "reading": res}

    now = datetime.now(timezone.utc).replace(microsecond=0)
    with get_db() as conn:
        last = conn.execute("SELECT * FROM glucose_readings ORDER BY timestamp DESC LIMIT 1").fetchone()
        if last:
            last_dt = datetime.fromisoformat(last["timestamp"])
            dt_min = max(0.5, (now - last_dt).total_seconds() / 60.0)
            rate = (payload.glucose - float(last["glucose"])) / dt_min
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
    _last_tick_at = now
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
    entries = payload if isinstance(payload, list) else [payload]
    ingested = 0
    with get_db() as conn:
        for item in entries:
            if not isinstance(item, dict):
                continue
            sgv = item.get("sgv")
            if sgv is None:
                continue
            ts = item.get("dateString") or datetime.now(timezone.utc).replace(microsecond=0).isoformat()
            direction = item.get("direction", "Flat")
            arrow, default_rate = NIGHTSCOUT_ARROW_MAP.get(direction, ("→", 0.0))
            device = item.get("device", "nightscout_bridge")
            now_dt = datetime.now(timezone.utc)
            iob, cob, _, _, _ = calculate_iob_cob(conn, now_dt)
            conn.execute(
                "INSERT INTO glucose_readings (timestamp, glucose, trend_rate, trend_arrow, iob, cob, source) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (str(ts), round(float(sgv), 1), default_rate, arrow, iob, cob, str(device)),
            )
            ingested += 1
        conn.commit()
    if ingested > 0:
        _last_tick_at = datetime.now(timezone.utc)
    return {"status": "ok", "ingested": ingested}


@app.post("/api/events")
async def create_event(ev: EventCreateRequest):
    ts = ev.timestamp or datetime.now(timezone.utc).replace(microsecond=0).isoformat()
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
    ts = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
    with get_db() as conn:
        cur = conn.execute(
            "INSERT INTO vitals (timestamp, heart_rate, hrv, systolic_bp, diastolic_bp, spo2, body_temp, steps, sleep_score) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (ts, v.heart_rate, v.hrv, v.systolic_bp, v.diastolic_bp, v.spo2, v.body_temp, v.steps, v.sleep_score),
        )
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

    set_clause = ", ".join(f"{k} = ?" for k in updates.keys())
    values = list(updates.values())
    with get_db() as conn:
        conn.execute(f"UPDATE user_profile SET {set_clause} WHERE id = 1", values)
        conn.commit()
        profile = dict(conn.execute("SELECT * FROM user_profile WHERE id = 1").fetchone())
    return {"status": "updated", "profile": profile}


@app.get("/api/ollama/models")
async def get_ollama_models():
    return await list_ollama_models()


@app.get("/api/assistant/context")
async def get_assistant_context():
    return {"context": build_patient_context()}


@app.get("/api/assistant/history")
async def get_chat_history():
    with get_db() as conn:
        rows = conn.execute(
            "SELECT id, timestamp, role, model, content FROM chat_history ORDER BY id ASC LIMIT 60"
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
    now = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
    with get_db() as conn:
        history_rows = conn.execute(
            "SELECT role, content FROM chat_history ORDER BY id DESC LIMIT 10"
        ).fetchall()
        history = [{"role": r["role"], "content": r["content"]} for r in reversed(history_rows)]
        conn.execute(
            "INSERT INTO chat_history (timestamp, role, model, content) VALUES (?, 'user', ?, ?)",
            (now, req.model, req.message),
        )
        conn.commit()

    async def event_generator():
        full_reply: List[str] = []
        async for sse_line in stream_ollama_chat(req.model, req.message, history):
            yield sse_line
            if sse_line.startswith("data: "):
                try:
                    data = json.loads(sse_line[6:].strip())
                    if data.get("token"):
                        full_reply.append(data["token"])
                except Exception:
                    pass
        reply_text = "".join(full_reply).strip()
        if reply_text:
            reply_ts = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
            with get_db() as conn:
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
    sleep_hours: Optional[float] = Field(default=None, ge=0, le=24)
    deep_sleep_min: Optional[int] = Field(default=None, ge=0, le=600)
    sleep_score: Optional[int] = Field(default=None, ge=0, le=100)
    active_calories: Optional[int] = Field(default=None, ge=0, le=10000)
    steps: Optional[int] = Field(default=None, ge=0, le=100000)
    resting_hr: Optional[int] = Field(default=None, ge=30, le=140)
    workout_title: Optional[str] = None
    workout_minutes: Optional[int] = None
    workout_intensity: Optional[str] = None


class AnomalyAskRequest(BaseModel):
    model: str = Field(default="gemma4:31b-cloud")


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
    anomalies = detect_multimodal_anomalies()
    return {"status": "synced", "telemetry": synced, "anomalies": anomalies}


# --- Multimodal Anomaly Detection & Proactive LLM Check-in ---


@app.get("/api/anomalies")
async def get_anomalies():
    anomalies = detect_multimodal_anomalies()
    return {"anomalies": anomalies}


@app.post("/api/anomalies/{anomaly_id}/ask-llm")
async def ask_llm_about_anomaly(anomaly_id: int, req: AnomalyAskRequest):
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
async def acknowledge_anomaly(anomaly_id: int, req: AnomalyAckRequest):
    with get_db() as conn:
        conn.execute(
            "UPDATE anomalies SET status = 'acknowledged', user_feedback = ? WHERE id = ?",
            (req.user_feedback, anomaly_id),
        )
        conn.commit()
    return {"status": "acknowledged", "id": anomaly_id}


# --- Endocrinology Physician Backoffice ---


class DoctorRecommendRequest(BaseModel):
    model: str = Field(default="gemma4:31b-cloud")
    query: Optional[str] = None
    days: int = Field(default=14, ge=1, le=30)
    save_note: bool = True


class DoctorNoteRequest(BaseModel):
    author: str = "Dr. Endocrinologo"
    category: str = "terapia"
    content: str = Field(..., min_length=2)


@app.get("/api/doctor/overview")
async def get_doctor_overview(days: int = Query(default=14, ge=1, le=30)):
    report = compute_endocrinology_report(days=days)
    with get_db() as conn:
        notes = [
            dict(n)
            for n in conn.execute("SELECT * FROM doctor_notes ORDER BY id DESC LIMIT 20").fetchall()
        ]
    return {"report": report, "notes": notes}


@app.post("/api/doctor/recommendations")
async def create_doctor_recommendations(req: DoctorRecommendRequest):
    advice = await generate_doctor_recommendations(req.model, req.query, req.days)
    if req.save_note and advice:
        now = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
        with get_db() as conn:
            conn.execute(
                "INSERT INTO doctor_notes (timestamp, author, model, category, content) VALUES (?, ?, ?, ?, ?)",
                (now, "Consulente AI Endocrinologia", req.model, "ai_terapia", advice),
            )
            conn.commit()
    return {"status": "ok", "model": req.model, "recommendation": advice}


@app.post("/api/doctor/notes")
async def create_doctor_note(req: DoctorNoteRequest):
    now = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
    with get_db() as conn:
        cur = conn.execute(
            "INSERT INTO doctor_notes (timestamp, author, model, category, content) VALUES (?, ?, '', ?, ?)",
            (now, req.author, req.category, req.content),
        )
        conn.commit()
        note_id = cur.lastrowid
    return {"status": "created", "id": note_id, "timestamp": now}


class DoctorChatRequest(BaseModel):
    model: str = Field(..., min_length=1)
    message: str = Field(..., min_length=1)
    scope: str = Field(default="institute", pattern="^(institute|my_patients)$")
    physician: str = "Dr.ssa Elena Conti"
    days: int = Field(default=14, ge=1, le=30)
    history: List[Dict[str, str]] = Field(default_factory=list)


@app.get("/api/doctor/cohort")
async def get_doctor_cohort(
    scope: str = Query(default="institute", pattern="^(institute|my_patients)$"),
    physician: str = Query(default="Dr.ssa Elena Conti"),
    days: int = Query(default=14, ge=1, le=30),
):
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
    carb_ratio: Optional[float] = Field(default=None, ge=1, le=50)
    isf: Optional[float] = Field(default=None, ge=5, le=200)
    basal_units: Optional[float] = Field(default=None, ge=0, le=150)
    clinical_notes: Optional[str] = None


class LabCreateRequest(BaseModel):
    test_date: str
    test_name: str
    value: str
    unit: str
    ref_range: str = ""
    status: str = "normale"


class MedicationCreateRequest(BaseModel):
    name: str
    category: str = "insulina_rapida"
    dosage: str
    schedule: str
    notes: str = ""
    active: bool = True


class MedicationUpdateRequest(BaseModel):
    dosage: Optional[str] = None
    schedule: Optional[str] = None
    notes: Optional[str] = None
    active: Optional[bool] = None


@app.get("/api/doctor/patients/{patient_id}")
async def get_patient_record(patient_id: int, days: int = Query(default=14, ge=1, le=30)):
    with get_db() as conn:
        row = conn.execute("SELECT * FROM hospital_patients WHERE id = ?", (patient_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Paziente non trovato")
        patient = dict(row)
        try:
            patient["alerts"] = json.loads(patient.get("alerts_json") or "[]")
        except Exception:
            patient["alerts"] = []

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
        notes = [
            dict(n)
            for n in conn.execute("SELECT * FROM doctor_notes ORDER BY id DESC LIMIT 15").fetchall()
        ]

        live_report = None
        devices = []
        latest_vital = None
        recent_events = []
        if patient.get("is_live_patient"):
            live_report = compute_endocrinology_report(days=days)
            devices = [dict(d) for d in conn.execute("SELECT * FROM smart_devices ORDER BY id ASC").fetchall()]
            lv = conn.execute("SELECT * FROM vitals ORDER BY timestamp DESC LIMIT 1").fetchone()
            latest_vital = dict(lv) if lv else None
            recent_events = [
                dict(e)
                for e in conn.execute("SELECT * FROM events ORDER BY timestamp DESC LIMIT 15").fetchall()
            ]
            # Sync profile targets into patient record
            prof = conn.execute("SELECT * FROM user_profile WHERE id = 1").fetchone()
            if prof:
                patient["target_low"] = prof["target_low"]
                patient["target_high"] = prof["target_high"]
                patient["carb_ratio"] = prof["carb_ratio"]
                patient["isf"] = prof["isf"]
                patient["basal_units"] = prof["basal_units"]

    decision_support = build_therapeutic_decision_support(patient, labs, meds, live_report)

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
async def update_patient_record(patient_id: int, req: PatientUpdateRequest):
    updates = req.model_dump(exclude_none=True)
    if not updates:
        raise HTTPException(status_code=400, detail="Nessun campo da aggiornare")

    with get_db() as conn:
        row = conn.execute("SELECT * FROM hospital_patients WHERE id = ?", (patient_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Paziente non trovato")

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
        updated = dict(conn.execute("SELECT * FROM hospital_patients WHERE id = ?", (patient_id,)).fetchone())
    return {"status": "updated", "patient": updated}


@app.post("/api/doctor/patients/{patient_id}/labs")
async def add_patient_lab(patient_id: int, req: LabCreateRequest):
    with get_db() as conn:
        cur = conn.execute(
            "INSERT INTO patient_labs (patient_id, test_date, test_name, value, unit, ref_range, status) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (patient_id, req.test_date, req.test_name, req.value, req.unit, req.ref_range, req.status),
        )
        conn.commit()
        lab_id = cur.lastrowid
    return {"status": "created", "id": lab_id}


@app.delete("/api/doctor/labs/{lab_id}")
async def delete_patient_lab(lab_id: int):
    with get_db() as conn:
        conn.execute("DELETE FROM patient_labs WHERE id = ?", (lab_id,))
        conn.commit()
    return {"status": "deleted", "id": lab_id}


@app.post("/api/doctor/patients/{patient_id}/medications")
async def add_patient_medication(patient_id: int, req: MedicationCreateRequest):
    with get_db() as conn:
        cur = conn.execute(
            "INSERT INTO patient_medications (patient_id, name, category, dosage, schedule, notes, active) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (patient_id, req.name, req.category, req.dosage, req.schedule, req.notes, 1 if req.active else 0),
        )
        conn.commit()
        med_id = cur.lastrowid
    return {"status": "created", "id": med_id}


@app.patch("/api/doctor/medications/{med_id}")
async def update_patient_medication(med_id: int, req: MedicationUpdateRequest):
    updates = req.model_dump(exclude_none=True)
    if not updates:
        raise HTTPException(status_code=400, detail="Nessun campo da aggiornare")
    if "active" in updates:
        updates["active"] = 1 if updates["active"] else 0
    set_clause = ", ".join(f"{k} = ?" for k in updates.keys())
    with get_db() as conn:
        conn.execute(f"UPDATE patient_medications SET {set_clause} WHERE id = ?", list(updates.values()) + [med_id])
        conn.commit()
    return {"status": "updated", "id": med_id}


@app.delete("/api/doctor/medications/{med_id}")
async def delete_patient_medication(med_id: int):
    with get_db() as conn:
        conn.execute("DELETE FROM patient_medications WHERE id = ?", (med_id,))
        conn.commit()
    return {"status": "deleted", "id": med_id}
