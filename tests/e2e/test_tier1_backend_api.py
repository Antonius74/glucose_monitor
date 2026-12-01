"""Tier 1 Opaque-Box E2E Tests — Backend Features F1–F8 (42 API tests + 2 browser smoke tests)."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SHOWCASE_DB_PATH = REPO_ROOT / "glucose_monitor.db"

VALID_ARROWS = {"⇈", "↑", "↗", "→", "↘", "↓", "⇊"}


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _parse_sse_events(body_text: str) -> list[dict[str, Any]]:
    frames: list[dict[str, Any]] = []
    for raw_line in body_text.splitlines():
        line = raw_line.strip()
        if line.startswith("data: "):
            frames.append(json.loads(line[6:].strip()))
    return frames


# =============================================================================
# Feature 1: SQLite Persistence & Showcase DB Hygiene (5 tests)
# =============================================================================


def test_t1_f1_01_fresh_db_schema_and_showcase_seed(client, isolated_db_path):
    """[Baseline] Fresh isolated DB initializes all 11 app tables and showcase seed data."""
    conn = sqlite3.connect(str(isolated_db_path))
    try:
        tables = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            ).fetchall()
        }
        expected_tables = {
            "user_profile",
            "glucose_readings",
            "events",
            "vitals",
            "smart_devices",
            "anomalies",
            "chat_history",
            "doctor_notes",
            "hospital_patients",
            "patient_labs",
            "patient_medications",
        }
        assert expected_tables.issubset(tables)
        labs_cnt = conn.execute("SELECT COUNT(*) FROM patient_labs").fetchone()[0]
        meds_cnt = conn.execute("SELECT COUNT(*) FROM patient_medications").fetchone()[0]
        assert labs_cnt >= 40
        assert meds_cnt >= 24
    finally:
        conn.close()

    dash = client.get("/api/dashboard?hours=336")
    assert dash.status_code == 200
    d_json = dash.json()
    assert len(d_json["readings"]) > 50
    assert len(d_json["devices"]) == 4

    cohort = client.get("/api/doctor/cohort?scope=institute&days=14")
    assert cohort.status_code == 200
    assert len(cohort.json()["patients"]) == 8


def test_t1_f1_02_sqlite_wal_mode_and_busy_timeout(client, isolated_db_path):
    """[Target M1] SQLite operates in WAL mode and handles concurrent reads/writes without lock errors."""
    assert client.get("/api/health").status_code == 200

    conn = sqlite3.connect(str(isolated_db_path))
    try:
        journal_mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
        assert str(journal_mode).lower() == "wal"
    finally:
        conn.close()

    lock_ready = threading.Event()
    err_holder: list[Exception] = []

    def _hold_write_lock() -> None:
        wconn = sqlite3.connect(str(isolated_db_path), timeout=5.0)
        try:
            wconn.execute("BEGIN IMMEDIATE")
            lock_ready.set()
            time.sleep(0.25)
            wconn.commit()
        except Exception as exc:  # pragma: no cover - diagnostic capture
            err_holder.append(exc)
            lock_ready.set()
        finally:
            wconn.close()

    t = threading.Thread(target=_hold_write_lock)
    t.start()
    assert lock_ready.wait(timeout=3.0)
    dash_resp = client.get("/api/dashboard?hours=1")
    post_resp = client.post("/api/ingest", json={"glucose": 131.0, "source": "wal_test"})
    t.join(timeout=5.0)

    assert not err_holder
    assert dash_resp.status_code == 200
    assert post_resp.status_code == 200


def test_t1_f1_03_showcase_db_never_mutated(client, isolated_db_path):
    """[Baseline] API writes land exclusively in isolated_db_path and never reach repo-root glucose_monitor.db."""
    assert SHOWCASE_DB_PATH.exists()
    sentinel = f"hygiene_{int(time.time() * 1000)}"

    assert client.post("/api/ingest", json={"glucose": 155.0, "source": sentinel}).status_code == 200
    assert (
        client.post(
            "/api/events",
            json={"event_type": "meal", "title": sentinel, "carbs": 45},
        ).status_code
        == 200
    )
    assert client.patch("/api/profile", json={"basal_units": 19.5}).status_code == 200
    assert (
        client.post(
            "/api/doctor/patients/1/labs",
            json={"test_date": "2026-11-24", "test_name": sentinel, "value": "6.5", "unit": "%"},
        ).status_code
        == 200
    )

    iso_conn = sqlite3.connect(str(isolated_db_path))
    try:
        assert iso_conn.execute(
            "SELECT COUNT(*) FROM glucose_readings WHERE source = ?", (sentinel,)
        ).fetchone()[0] == 1
        assert iso_conn.execute("SELECT COUNT(*) FROM events WHERE title = ?", (sentinel,)).fetchone()[0] == 1
        assert iso_conn.execute(
            "SELECT COUNT(*) FROM patient_labs WHERE test_name = ?", (sentinel,)
        ).fetchone()[0] == 1
    finally:
        iso_conn.close()

    ro_conn = sqlite3.connect(f"file:{SHOWCASE_DB_PATH}?mode=ro", uri=True)
    try:
        assert ro_conn.execute(
            "SELECT COUNT(*) FROM glucose_readings WHERE source = ?", (sentinel,)
        ).fetchone()[0] == 0
        assert ro_conn.execute("SELECT COUNT(*) FROM events WHERE title = ?", (sentinel,)).fetchone()[0] == 0
        assert ro_conn.execute(
            "SELECT COUNT(*) FROM patient_labs WHERE test_name = ?", (sentinel,)
        ).fetchone()[0] == 0
    finally:
        ro_conn.close()


def test_t1_f1_04_idempotent_startup_no_duplicates(client_factory, isolated_db_path):
    """[Baseline] Restarting the app on the same SQLite DB creates zero duplicate seeded rows."""
    with client_factory() as c1:
        assert c1.get("/api/health").status_code == 200

    def _counts() -> dict[str, int]:
        conn = sqlite3.connect(str(isolated_db_path))
        try:
            tables = (
                "user_profile",
                "smart_devices",
                "hospital_patients",
                "patient_labs",
                "patient_medications",
                "glucose_readings",
            )
            return {t: int(conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]) for t in tables}
        finally:
            conn.close()

    first_counts = _counts()
    assert first_counts["user_profile"] == 1
    assert first_counts["smart_devices"] == 4
    assert first_counts["hospital_patients"] == 8
    assert first_counts["patient_labs"] == 40
    assert first_counts["patient_medications"] == 24

    with client_factory() as c2:
        assert c2.get("/api/health").status_code == 200

    second_counts = _counts()
    assert second_counts == first_counts


def test_t1_f1_05_single_live_patient_synced_with_profile(client, isolated_db_path):
    """[Baseline] Exactly one live hospital patient exists and stays synced with user_profile."""
    conn = sqlite3.connect(str(isolated_db_path))
    conn.row_factory = sqlite3.Row
    try:
        live_rows = conn.execute(
            "SELECT id, full_name FROM hospital_patients WHERE is_live_patient = 1"
        ).fetchall()
        assert len(live_rows) == 1
        assert live_rows[0]["id"] == 1
        assert live_rows[0]["full_name"] == "Antonio Latela"
    finally:
        conn.close()

    dash = client.get("/api/dashboard?hours=24").json()
    p1 = client.get("/api/doctor/patients/1?days=14").json()
    assert p1["live_report"] is not None
    assert p1["patient"]["target_low"] == dash["profile"]["target_low"]
    assert p1["patient"]["target_high"] == dash["profile"]["target_high"]


# =============================================================================
# Feature 2: Physiological CGM Simulator & Controls (5 tests)
# =============================================================================


def test_t1_f2_01_health_endpoint_contract(client):
    """[Baseline] GET /api/health returns status='ok' and valid countdown metadata."""
    resp = client.get("/api/health")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ok"
    assert body["sim_interval_seconds"] == 30
    assert isinstance(body["next_reading_in_seconds"], int)
    assert 0 <= body["next_reading_in_seconds"] <= 30


def test_t1_f2_02_manual_sim_step_returns_physiological_reading(client):
    """[Baseline] POST /api/ingest without body steps simulation and returns physiological CGM values."""
    resp = client.post("/api/ingest")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "simulated"
    r = body["reading"]
    assert 40.0 <= r["glucose"] <= 380.0
    assert r["trend_arrow"] in VALID_ARROWS
    assert r["source"] == "cgm_sim"
    assert r["iob"] >= 0.0
    assert r["cob"] >= 0.0


def test_t1_f2_03_explicit_ingest_persists_to_dashboard(client):
    """[Baseline] POST /api/ingest with explicit glucose persists reading and updates dashboard."""
    resp = client.post("/api/ingest", json={"glucose": 145.67, "source": "cgm_test"})
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ingested"
    assert body["reading"]["glucose"] == 145.7

    dash = client.get("/api/dashboard?hours=1").json()
    assert dash["latest_reading"]["glucose"] == 145.7
    assert dash["latest_reading"]["source"] == "cgm_test"


def test_t1_f2_04_pause_resume_simulation_persists(client):
    """[Baseline] PATCH /api/profile simulation_paused toggles and persists across dashboard reads."""
    p1 = client.patch("/api/profile", json={"simulation_paused": True})
    assert p1.status_code == 200
    assert bool(p1.json()["profile"]["simulation_paused"]) is True
    assert bool(client.get("/api/dashboard?hours=1").json()["profile"]["simulation_paused"]) is True

    p2 = client.patch("/api/profile", json={"simulation_paused": False})
    assert p2.status_code == 200
    assert bool(p2.json()["profile"]["simulation_paused"]) is False
    assert bool(client.get("/api/dashboard?hours=1").json()["profile"]["simulation_paused"]) is False


def test_t1_f2_05_all_five_simulation_scenarios_produce_valid_readings(client):
    """[Baseline] All 5 physiological simulation scenarios execute and yield monotonic readings."""
    scenarios = ("normal", "post_meal_spike", "hypo_risk", "dawn_phenomenon", "exercise_drop")
    timestamps: list[datetime] = []

    for sc in scenarios:
        pr = client.patch("/api/profile", json={"simulation_scenario": sc})
        assert pr.status_code == 200
        assert pr.json()["profile"]["simulation_scenario"] == sc

        step = client.post("/api/ingest")
        assert step.status_code == 200
        r = step.json()["reading"]
        assert 40.0 <= r["glucose"] <= 380.0
        timestamps.append(datetime.fromisoformat(r["timestamp"]))

    for i in range(len(timestamps) - 1):
        assert timestamps[i] < timestamps[i + 1]


# =============================================================================
# Feature 3: Nightscout-Compatible Ingestion (5 tests)
# =============================================================================


def test_t1_f3_01_nightscout_single_dict_ingest_and_arrow_mapping(client):
    """[Baseline] POST /api/v1/entries accepts single Nightscout dict and maps direction arrow."""
    resp = client.post(
        "/api/v1/entries",
        json={"sgv": 135, "direction": "FortyFiveUp", "device": "xDrip"},
    )
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok", "ingested": 1}

    latest = client.get("/api/dashboard?hours=1").json()["latest_reading"]
    assert latest["glucose"] == 135.0
    assert latest["trend_arrow"] == "↗"
    assert latest["source"] == "xDrip"


def test_t1_f3_02_nightscout_batch_list_all_directions(client):
    """[Baseline] POST /api/v1/entries ingests batch list covering all 7 Nightscout direction arrows."""
    expected_map = [
        ("DoubleUp", "⇈"),
        ("SingleUp", "↑"),
        ("FortyFiveUp", "↗"),
        ("Flat", "→"),
        ("FortyFiveDown", "↘"),
        ("SingleDown", "↓"),
        ("DoubleDown", "⇊"),
    ]
    base_dt = datetime.now(timezone.utc).replace(microsecond=0) - timedelta(minutes=10)
    batch = [
        {
            "sgv": 120 + idx * 5,
            "direction": direction,
            "device": f"ns_batch_{idx}",
            "dateString": (base_dt + timedelta(minutes=idx)).isoformat(),
        }
        for idx, (direction, _) in enumerate(expected_map)
    ]
    resp = client.post("/api/v1/entries", json=batch)
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok", "ingested": 7}

    readings = client.get("/api/dashboard?hours=1").json()["readings"]
    by_source = {r["source"]: r for r in readings}
    for idx, (_, arrow) in enumerate(expected_map):
        src = f"ns_batch_{idx}"
        assert src in by_source
        assert by_source[src]["trend_arrow"] == arrow


def test_t1_f3_03_nightscout_iso_datestring_normalized_to_utc(client, isolated_db_path):
    """[Target M1] Offset ISO dateString is normalized to UTC and keeps /api/analytics healthy."""
    resp = client.post(
        "/api/v1/entries",
        json={"sgv": 152, "dateString": "2026-11-25T10:30:00+02:00", "device": "loop_tz"},
    )
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok", "ingested": 1}

    conn = sqlite3.connect(str(isolated_db_path))
    try:
        row = conn.execute(
            "SELECT timestamp FROM glucose_readings WHERE source = 'loop_tz' ORDER BY id DESC LIMIT 1"
        ).fetchone()
        assert row is not None
        parsed = datetime.fromisoformat(row[0].replace("Z", "+00:00"))
        assert parsed.utcoffset() == timedelta(0)
        assert parsed.hour == 8 and parsed.minute == 30
    finally:
        conn.close()

    assert client.get("/api/analytics?days=14").status_code == 200


def test_t1_f3_04_nightscout_epoch_date_ms_and_seconds(client, isolated_db_path):
    """[Target M1] Numeric epoch 'date' supports both milliseconds and seconds."""
    ts_sec = 1763550300
    ts_ms = 1763550000000
    resp = client.post(
        "/api/v1/entries",
        json=[
            {"sgv": 141, "date": ts_ms, "device": "ns_ms"},
            {"sgv": 142, "date": ts_sec, "device": "ns_sec"},
        ],
    )
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok", "ingested": 2}

    conn = sqlite3.connect(str(isolated_db_path))
    try:
        r_ms = conn.execute(
            "SELECT timestamp FROM glucose_readings WHERE source = 'ns_ms' ORDER BY id DESC LIMIT 1"
        ).fetchone()
        r_sec = conn.execute(
            "SELECT timestamp FROM glucose_readings WHERE source = 'ns_sec' ORDER BY id DESC LIMIT 1"
        ).fetchone()
        assert r_ms is not None and r_sec is not None
        dt_ms = datetime.fromisoformat(r_ms[0])
        dt_sec = datetime.fromisoformat(r_sec[0])
        assert dt_ms == datetime.fromtimestamp(ts_ms / 1000.0, tz=timezone.utc)
        assert dt_sec == datetime.fromtimestamp(ts_sec, tz=timezone.utc)
        assert (dt_sec - dt_ms).total_seconds() == 300
    finally:
        conn.close()


def test_t1_f3_05_nightscout_updates_dashboard_and_analytics(client):
    """[Baseline] Nightscout ingestion increments analytics count and updates latest dashboard reading."""
    before_count = client.get("/api/analytics?days=14").json()["readings_count"]

    resp = client.post(
        "/api/v1/entries",
        json={"sgv": 164.4, "direction": "SingleUp", "device": "Juggluco"},
    )
    assert resp.status_code == 200

    latest = client.get("/api/dashboard?hours=1").json()["latest_reading"]
    assert latest["glucose"] == 164.4
    assert latest["trend_arrow"] == "↑"
    assert latest["source"] == "Juggluco"

    after_analytics = client.get("/api/analytics?days=14")
    assert after_analytics.status_code == 200
    assert after_analytics.json()["readings_count"] == before_count + 1


# =============================================================================
# Feature 4: Events, Vitals & Profile CRUD (5 tests)
# =============================================================================


def test_t1_f4_01_event_meal_updates_cob_on_ingest(client, isolated_db_path):
    """[Baseline] Logging a meal event produces positive COB on subsequent simulated CGM step."""
    conn = sqlite3.connect(str(isolated_db_path))
    try:
        conn.execute("DELETE FROM events")
        conn.commit()
    finally:
        conn.close()

    ev = client.post(
        "/api/events",
        json={"event_type": "meal", "title": "Pasta", "carbs": 70, "glycemic_index": "high"},
    )
    assert ev.status_code == 200
    ev_data = ev.json()
    assert ev_data["status"] == "created"
    assert isinstance(ev_data["id"], int)

    step = client.post("/api/ingest")
    assert step.status_code == 200
    assert step.json()["reading"]["cob"] > 0.0


def test_t1_f4_02_event_insulin_and_exercise_persist_to_dashboard(client):
    """[Baseline] Rapid/basal insulin and exercise events persist to dashboard and generate IOB."""
    r1 = client.post(
        "/api/events",
        json={"event_type": "insulin", "title": "Bolo Rapido", "insulin_units": 6.0, "insulin_type": "rapid"},
    )
    r2 = client.post(
        "/api/events",
        json={"event_type": "insulin", "title": "Basale Sera", "insulin_units": 18.0, "insulin_type": "basal"},
    )
    r3 = client.post(
        "/api/events",
        json={"event_type": "exercise", "title": "Ciclismo", "duration_min": 40, "intensity": "vigorous"},
    )
    assert r1.status_code == 200 and r2.status_code == 200 and r3.status_code == 200

    dash = client.get("/api/dashboard?hours=1").json()
    titles = {e["title"] for e in dash["events"]}
    assert {"Bolo Rapido", "Basale Sera", "Ciclismo"}.issubset(titles)

    step = client.post("/api/ingest")
    assert step.status_code == 200
    assert step.json()["reading"]["iob"] > 0.0


def test_t1_f4_03_event_explicit_iso_timestamp_utc_normalized(client):
    """[Target M1] POST /api/events normalizes explicit timezone-offset ISO timestamp to UTC."""
    resp = client.post(
        "/api/events",
        json={
            "event_type": "meal",
            "title": "Colazione",
            "carbs": 40,
            "timestamp": "2026-11-25T09:15:00+02:00",
        },
    )
    assert resp.status_code == 200
    ts = resp.json()["timestamp"]
    parsed = datetime.fromisoformat(ts.replace("Z", "+00:00"))
    assert parsed.utcoffset() == timedelta(0)
    assert parsed.hour == 7 and parsed.minute == 15


def test_t1_f4_04_vitals_post_updates_dashboard_latest_vital(client):
    """[Baseline] POST /api/vitals stores wearable biometrics and updates dashboard latest_vital."""
    payload = {
        "heart_rate": 78,
        "hrv": 49,
        "systolic_bp": 122,
        "diastolic_bp": 79,
        "spo2": 98.6,
        "body_temp": 36.7,
        "steps": 5432,
        "sleep_score": 84,
    }
    resp = client.post("/api/vitals", json=payload)
    assert resp.status_code == 200
    assert resp.json()["status"] == "created"
    assert isinstance(resp.json()["id"], int)

    latest_vital = client.get("/api/dashboard?hours=1").json()["latest_vital"]
    for k, v in payload.items():
        assert latest_vital[k] == v


def test_t1_f4_05_profile_patch_updates_all_fields_and_unit(client):
    """[Baseline] PATCH /api/profile persists demographic, therapy, and display unit updates."""
    updates = {
        "name": "Antonio L.",
        "age": 36,
        "diabetes_type": "LADA",
        "target_low": 75,
        "target_high": 165,
        "carb_ratio": 9.0,
        "isf": 40.0,
        "basal_units": 16.5,
        "unit": "mmol/L",
    }
    resp = client.patch("/api/profile", json=updates)
    assert resp.status_code == 200
    profile = client.get("/api/dashboard?hours=1").json()["profile"]
    for k, v in updates.items():
        assert profile[k] == v


# =============================================================================
# Feature 5: Smart Devices Hub & Multimodal Anomalies (5 tests)
# =============================================================================


def test_t1_f5_01_list_four_smart_devices(client):
    """[Baseline] GET /api/devices lists all 4 seeded wearable providers with expected fields."""
    resp = client.get("/api/devices")
    assert resp.status_code == 200
    devices = resp.json()["devices"]
    assert len(devices) == 4
    providers = {d["provider"] for d in devices}
    assert providers == {"apple_watch", "garmin", "oura", "fitbit"}
    for d in devices:
        for key in ("device_name", "connected", "last_sync", "capabilities"):
            assert key in d


def test_t1_f5_02_toggle_smart_device_connection(client):
    """[Baseline] POST /api/devices/oura/toggle flips connected state 0 -> 1 -> 0 persistently."""
    t1 = client.post("/api/devices/oura/toggle")
    assert t1.status_code == 200
    assert t1.json()["device"]["connected"] == 1
    devs1 = {d["provider"]: d for d in client.get("/api/devices").json()["devices"]}
    assert devs1["oura"]["connected"] == 1

    t2 = client.post("/api/devices/oura/toggle")
    assert t2.status_code == 200
    assert t2.json()["device"]["connected"] == 0
    devs2 = {d["provider"]: d for d in client.get("/api/devices").json()["devices"]}
    assert devs2["oura"]["connected"] == 0


def test_t1_f5_03_device_sync_updates_vitals_last_sync_and_workout(client):
    """[Baseline] POST /api/devices/sync updates device last_sync, latest_vital, and logs workout."""
    resp = client.post(
        "/api/devices/sync",
        json={
            "provider": "garmin",
            "heart_rate": 82,
            "hrv": 44,
            "steps": 7500,
            "workout_title": "Corsa",
            "workout_minutes": 35,
            "workout_intensity": "moderate",
        },
    )
    assert resp.status_code == 200
    assert resp.json()["status"] == "synced"

    devs = {d["provider"]: d for d in client.get("/api/devices").json()["devices"]}
    assert devs["garmin"]["connected"] == 1
    assert devs["garmin"]["last_sync"]

    dash = client.get("/api/dashboard?hours=1").json()
    assert dash["latest_vital"]["device_source"] == "garmin"
    assert dash["latest_vital"]["steps"] == 7500
    assert any(e["title"] == "Corsa" and e["duration_min"] == 35 for e in dash["events"])


def test_t1_f5_04_multimodal_anomalies_detected_for_stress_sleep_spike_hypo(client, isolated_db_path):
    """[Baseline] Multimodal anomaly detector flags stress_hyperglycemia, sleep_glycemic_shift, unexplained_spike, and hypo_alert."""
    conn = sqlite3.connect(str(isolated_db_path))
    try:
        conn.execute("DELETE FROM events")
        conn.commit()
    finally:
        conn.close()

    sync = client.post(
        "/api/devices/sync",
        json={
            "provider": "garmin",
            "stress_level": 88,
            "hrv": 19,
            "sleep_hours": 4.5,
            "sleep_score": 45,
        },
    )
    assert sync.status_code == 200
    assert client.post("/api/ingest", json={"glucose": 245.0, "source": "anom_high"}).status_code == 200

    high_anoms = client.get("/api/anomalies").json()["anomalies"]
    high_types = {a["anomaly_type"] for a in high_anoms}
    assert {"stress_hyperglycemia", "sleep_glycemic_shift", "unexplained_spike"}.issubset(high_types)

    assert client.post("/api/ingest", json={"glucose": 55.0, "source": "anom_low"}).status_code == 200
    low_anoms = client.get("/api/anomalies").json()["anomalies"]
    low_types = {a["anomaly_type"] for a in low_anoms}
    assert "hypo_alert" in low_types


def test_t1_f5_05_acknowledge_anomaly_persists_feedback(client):
    """[Baseline] POST /api/anomalies/{id}/ack marks anomaly acknowledged and saves feedback."""
    assert client.post("/api/ingest", json={"glucose": 52.0, "source": "ack_test"}).status_code == 200
    anoms = client.get("/api/anomalies").json()["anomalies"]
    hypo = next(a for a in anoms if a["anomaly_type"] == "hypo_alert")

    ack = client.post(
        f"/api/anomalies/{hypo['id']}/ack",
        json={"user_feedback": "Corretto con 15g zuccheri"},
    )
    assert ack.status_code == 200
    assert ack.json() == {"status": "acknowledged", "id": hypo["id"]}

    updated = next(a for a in client.get("/api/anomalies").json()["anomalies"] if a["id"] == hypo["id"])
    assert updated["status"] == "acknowledged"
    assert updated["user_feedback"] == "Corretto con 15g zuccheri"


# =============================================================================
# Feature 6: Doctor Cohort, Clinical Records, Labs & Meds (5 tests)
# =============================================================================


def test_t1_f6_01_doctor_overview_endocrinology_kpis(client):
    """[Baseline] GET /api/doctor/overview returns complete endocrinology KPIs with consistent percentages."""
    resp = client.get("/api/doctor/overview?days=14")
    assert resp.status_code == 200
    kpis = resp.json()["report"]["endocrinology_kpis"]
    for key in (
        "gri",
        "gri_zone",
        "titr_70_140",
        "modd",
        "conga_2h",
        "adrr",
        "bgri",
        "tdd",
        "basal_pct",
        "bolus_pct",
        "post_prandial_delta",
        "sensor_active_pct",
    ):
        assert key in kpis
    assert kpis["basal_pct"] + kpis["bolus_pct"] == pytest.approx(100.0, abs=0.2)
    assert 0.0 <= kpis["sensor_active_pct"] <= 100.0


def test_t1_f6_02_doctor_cohort_scope_and_live_patient_sync(client):
    """[Baseline] GET /api/doctor/cohort filters by scope/physician and syncs live patient glucose."""
    assert client.post("/api/ingest", json={"glucose": 212.0, "source": "cohort_sync"}).status_code == 200

    inst = client.get("/api/doctor/cohort?scope=institute&days=14")
    assert inst.status_code == 200
    inst_patients = inst.json()["patients"]
    assert len(inst_patients) >= 8

    live_p = next(p for p in inst_patients if p["id"] == 1)
    assert live_p["current_glucose"] == 212.0

    my_pts = client.get("/api/doctor/cohort?scope=my_patients&physician=Dr.ssa%20Elena%20Conti&days=14")
    assert my_pts.status_code == 200
    my_list = my_pts.json()["patients"]
    assert len(my_list) == 4
    assert all(p["physician"] == "Dr.ssa Elena Conti" for p in my_list)


def test_t1_f6_03_doctor_patient_record_and_cdss(client):
    """[Baseline] GET /api/doctor/patients/{id} returns parsed alerts, labs, meds, CDSS options, and modal AGP."""
    p2 = client.get("/api/doctor/patients/2?days=14")
    assert p2.status_code == 200
    d2 = p2.json()
    assert isinstance(d2["patient"]["alerts"], list)
    assert len(d2["labs"]) >= 1
    assert len(d2["medications"]) >= 1
    assert len(d2["decision_support"]["options"]) >= 1
    assert len(d2["decision_support"]["modal_agp"]) == 24
    assert d2["live_report"] is None

    p1 = client.get("/api/doctor/patients/1?days=14")
    assert p1.status_code == 200
    assert p1.json()["live_report"] is not None


def test_t1_f6_04_patch_patient_record_syncs_live_profile_and_parses_alerts(client):
    """[Target M1] PATCH /api/doctor/patients/1 returns parsed alerts array and syncs to user_profile."""
    upd = client.patch(
        "/api/doctor/patients/1",
        json={
            "target_low": 75,
            "target_high": 170,
            "basal_units": 16.0,
            "clinical_notes": "Aggiornata basale",
        },
    )
    assert upd.status_code == 200
    body = upd.json()
    assert isinstance(body["patient"]["alerts"], list)
    assert body["patient"]["clinical_notes"] == "Aggiornata basale"

    prof = client.get("/api/dashboard?hours=1").json()["profile"]
    assert prof["target_low"] == 75
    assert prof["target_high"] == 170
    assert prof["basal_units"] == 16.0


def test_t1_f6_05_labs_medications_and_scoped_notes_crud(client):
    """[Target M1] Labs/meds CRUD persists cleanly and doctor notes with patient_id remain patient-scoped."""
    lab = client.post(
        "/api/doctor/patients/2/labs",
        json={"test_date": "2026-11-24", "test_name": "Fruttosamina", "value": "295", "unit": "umol/L"},
    )
    assert lab.status_code == 200
    lab_id = lab.json()["id"]
    p2_after_lab = client.get("/api/doctor/patients/2").json()
    assert any(l["id"] == lab_id and l["test_name"] == "Fruttosamina" for l in p2_after_lab["labs"])
    assert client.delete(f"/api/doctor/labs/{lab_id}").status_code == 200
    p2_after_del_lab = client.get("/api/doctor/patients/2").json()
    assert all(l["id"] != lab_id for l in p2_after_del_lab["labs"])

    med = client.post(
        "/api/doctor/patients/2/medications",
        json={"name": "Empagliflozin", "category": "orale", "dosage": "10 mg", "schedule": "Mattino"},
    )
    assert med.status_code == 200
    med_id = med.json()["id"]
    assert client.patch(f"/api/doctor/medications/{med_id}", json={"dosage": "25 mg"}).status_code == 200
    p2_after_med = client.get("/api/doctor/patients/2").json()
    assert any(m["id"] == med_id and m["dosage"] == "25 mg" for m in p2_after_med["medications"])
    assert client.delete(f"/api/doctor/medications/{med_id}").status_code == 200
    p2_after_del_med = client.get("/api/doctor/patients/2").json()
    assert all(m["id"] != med_id for m in p2_after_del_med["medications"])

    note = client.post(
        "/api/doctor/notes",
        json={"author": "Dr. Conti", "category": "terapia", "content": "Nota paziente 2", "patient_id": 2},
    )
    assert note.status_code == 200
    p2_notes = [n["content"] for n in client.get("/api/doctor/patients/2").json()["notes"]]
    p3_notes = [n["content"] for n in client.get("/api/doctor/patients/3").json()["notes"]]
    assert "Nota paziente 2" in p2_notes
    assert "Nota paziente 2" not in p3_notes


# =============================================================================
# Feature 7: ML Forecasting & Clinical Analytics (5 tests)
# =============================================================================


def test_t1_f7_01_ml_predict_horizon_120_contract(client):
    """[Baseline] GET /api/predict?horizon=120 returns HistGradientBoostingRegressor 6-step forecast with P10<=pred<=P90."""
    resp = client.get("/api/predict?horizon=120")
    assert resp.status_code == 200
    data = resp.json()
    assert data["model_name"] == "HistGradientBoostingRegressor (scikit-learn)"
    assert data["training_samples"] >= 40
    pts = data["points"]
    assert len(pts) == 6
    assert [p["minutes_ahead"] for p in pts] == [15, 30, 45, 60, 90, 120]
    for pt in pts:
        assert 40.0 <= pt["p10"] <= pt["predicted"] <= pt["p90"] <= 380.0
    assert 0.0 <= data["hypo_risk_pct"] <= 100.0
    assert 0.0 <= data["hyper_risk_pct"] <= 100.0


def test_t1_f7_02_ml_predict_short_horizon_30(client):
    """[Baseline] GET /api/predict?horizon=30 filters forecast points to +15m and +30m."""
    resp = client.get("/api/predict?horizon=30")
    assert resp.status_code == 200
    data = resp.json()
    assert data["horizon_minutes"] == 30
    assert [p["minutes_ahead"] for p in data["points"]] == [15, 30]


def test_t1_f7_03_analytics_14d_metrics_agp_tir_projection(client):
    """[Baseline] GET /api/analytics?days=14 returns valid clinical metrics, 24h AGP, TIR sum ~100%, and A1c projection."""
    resp = client.get("/api/analytics?days=14")
    assert resp.status_code == 200
    a = resp.json()
    assert a["readings_count"] > 50
    assert a["min_glucose"] <= a["median_glucose"] <= a["max_glucose"]
    assert a["cv"] >= 0.0
    assert a["mage"] >= 0.0
    assert a["lbgi"] >= 0.0
    assert a["hbgi"] >= 0.0
    tir_sum = sum(a["tir"].values())
    assert tir_sum == pytest.approx(100.0, abs=0.5)
    assert len(a["agp"]) == 24
    for bucket in a["agp"]:
        assert bucket["p10"] <= bucket["p25"] <= bucket["p50"] <= bucket["p75"] <= bucket["p90"]
    assert len(a["daily_series"]) >= 13
    assert a["a1c_projection"]["trend_direction"] in {"improving", "stable", "rising"}


def test_t1_f7_04_analytics_detects_clinical_patterns_deterministically(client, isolated_db_path):
    """[Baseline] Controlled synthetic glucose history triggers dawn_phenomenon, nocturnal_hypo, high_variability, and post_lunch_spike."""
    now = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)
    rows = []
    for day_offset in range(1, 5):
        day_base = (now - timedelta(days=day_offset)).replace(hour=0, minute=0, second=0)
        for hour, glucose in ((2, 58.0), (3, 100.0), (7, 132.0), (14, 215.0)):
            ts = (day_base + timedelta(hours=hour)).isoformat()
            rows.append((ts, glucose, 0.0, "→", 0.0, 0.0, "synthetic"))

    conn = sqlite3.connect(str(isolated_db_path))
    try:
        conn.execute("DELETE FROM glucose_readings")
        conn.executemany(
            "INSERT INTO glucose_readings (timestamp, glucose, trend_rate, trend_arrow, iob, cob, source) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            rows,
        )
        conn.commit()
    finally:
        conn.close()

    resp = client.get("/api/analytics?days=14")
    assert resp.status_code == 200
    pat_ids = {p["id"] for p in resp.json()["patterns"]}
    assert {"dawn_phenomenon", "nocturnal_hypo", "high_variability", "post_lunch_spike"}.issubset(pat_ids)


def test_t1_f7_05_ml_predict_cache_hit_and_invalidation_on_ingest(client):
    """[Target M2] Repeated /api/predict hits cache with real speedup and invalidates cleanly on new CGM ingest."""
    t0 = time.perf_counter()
    p1 = client.get("/api/predict?horizon=120")
    t_p1 = time.perf_counter() - t0

    t0 = time.perf_counter()
    p2 = client.get("/api/predict?horizon=120")
    t_p2 = time.perf_counter() - t0

    assert p1.status_code == 200 and p2.status_code == 200
    d1, d2 = p1.json(), p2.json()
    assert d1["anchor_timestamp"] == d2["anchor_timestamp"]
    assert d1["anchor_glucose"] == d2["anchor_glucose"]
    assert d1["points"] == d2["points"]

    ing = client.post("/api/ingest", json={"glucose": 195.0, "source": "cache_test"})
    assert ing.status_code == 200

    health_results: list[int] = []

    def _poll_health() -> None:
        health_results.append(client.get("/api/health").status_code)

    t = threading.Thread(target=_poll_health)
    t0 = time.perf_counter()
    t.start()
    p3 = client.get("/api/predict?horizon=120")
    t_p3 = time.perf_counter() - t0
    t.join(timeout=5.0)

    assert p3.status_code == 200
    assert p3.json()["anchor_glucose"] == 195.0
    assert health_results == [200]
    assert t_p2 < min(0.15, t_p1 * 0.25), (
        f"Expected cached /api/predict hit speedup: t_p1={t_p1:.3f}s, t_p2={t_p2:.3f}s"
    )
    assert t_p2 < t_p3 * 0.25, (
        f"Expected post-ingest invalidation recompute slower than cache hit: "
        f"t_p2={t_p2:.3f}s, t_p3={t_p3:.3f}s"
    )


# =============================================================================
# Feature 8: Local Ollama AI Assistant & Clinical Advice (7 tests)
# =============================================================================


def test_t1_f8_01_ollama_models_online_contract(client, mock_ollama):
    """[Baseline] /api/ollama/models reports available models when Ollama is online."""
    online = client.get("/api/ollama/models")
    assert online.status_code == 200
    on_data = online.json()
    assert on_data["available"] is True
    assert on_data["models"][0]["name"] == "mock-gluco:latest"
    assert len(mock_ollama.requests) >= 1


def test_t1_f8_01b_ollama_models_unreachable_port_offline_contract(client, offline_ollama):
    """[Baseline] /api/ollama/models returns 200 available=False when Ollama port is unreachable."""
    offline = client.get("/api/ollama/models")
    assert offline.status_code == 200
    off_data = offline.json()
    assert off_data["available"] is False
    assert off_data["models"] == []
    assert off_data.get("error")


def test_t1_f8_02_assistant_context_contains_live_telemetry(client):
    """[Baseline] GET /api/assistant/context embeds latest CGM, 14d metrics, ML forecast, and wearable summary."""
    assert client.post("/api/ingest", json={"glucose": 176.5, "source": "ctx_test"}).status_code == 200
    resp = client.get("/api/assistant/context")
    assert resp.status_code == 200
    ctx = resp.json()["context"]
    assert "=== TELEMETRIA METABOLICA IN TEMPO REALE ===" in ctx
    assert "176.5 mg/dL" in ctx
    assert "Metriche 14 giorni" in ctx
    assert "Previsione ML" in ctx
    assert "Smart Device" in ctx


def test_t1_f8_03_assistant_chat_stream_history_and_delete(client, mock_ollama):
    """[Baseline] Patient chat streams SSE tokens, stores chronological user+assistant history, and clears on DELETE."""
    mock_ollama.stream_tokens = ["Ciao ", "Antonio, ", "tutto ok."]
    stream_resp = client.post(
        "/api/assistant/chat/stream",
        json={"model": "mock-gluco:latest", "message": "Posso mangiare pasta?"},
    )
    assert stream_resp.status_code == 200
    assert "text/event-stream" in stream_resp.headers["content-type"]

    frames = _parse_sse_events(stream_resp.text)
    assert any(f.get("token") == "Ciao " and f.get("done") is False for f in frames)
    assert frames[-1].get("done") is True
    assert "".join(f.get("token", "") for f in frames) == "Ciao Antonio, tutto ok."

    chat_reqs = [r for r in mock_ollama.requests if r["path"] == "/api/chat"]
    assert len(chat_reqs) == 1
    chat_body = chat_reqs[0]["body"]
    assert chat_body["model"] == "mock-gluco:latest"
    assert chat_body["messages"][0]["role"] == "system"
    assert "=== TELEMETRIA METABOLICA IN TEMPO REALE ===" in chat_body["messages"][0]["content"]
    assert chat_body["messages"][-1] == {"role": "user", "content": "Posso mangiare pasta?"}

    hist = client.get("/api/assistant/history")
    assert hist.status_code == 200
    msgs = hist.json()["messages"]
    assert len(msgs) == 2
    assert [m["role"] for m in msgs] == ["user", "assistant"]
    assert msgs[0]["content"] == "Posso mangiare pasta?"
    assert msgs[1]["content"] == "Ciao Antonio, tutto ok."

    cleared = client.delete("/api/assistant/history")
    assert cleared.status_code == 200
    assert client.get("/api/assistant/history").json()["messages"] == []


def test_t1_f8_04_anomaly_ask_llm_mock_and_offline_fallback(client, mock_ollama):
    """[Baseline] /api/anomalies/{id}/ask-llm uses Ollama prompt when online and Italian fallback when offline/500."""
    assert client.post("/api/ingest", json={"glucose": 54.0, "source": "ask_llm_test"}).status_code == 200
    anoms = client.get("/api/anomalies").json()["anomalies"]
    hypo = next(a for a in anoms if a["anomaly_type"] == "hypo_alert")

    mock_ollama.reply_text = "Controlla subito i carboidrati e il sonno."
    online = client.post(
        f"/api/anomalies/{hypo['id']}/ask-llm",
        json={"model": "mock-gluco:latest"},
    )
    assert online.status_code == 200
    on_data = online.json()
    assert on_data["status"] == "ok"
    assert on_data["anomaly_id"] == hypo["id"]
    assert on_data["question"] == "Controlla subito i carboidrati e il sonno."
    chat_req = next(r for r in mock_ollama.requests if r["path"] == "/api/chat")
    assert hypo["title"] in json.dumps(chat_req["body"])

    # Simulate Ollama outage via HTTP 500 -> graceful Italian fallback
    mock_ollama.fail_status = 500
    fallback = client.post(
        f"/api/anomalies/{hypo['id']}/ask-llm",
        json={"model": "mock-gluco:latest"},
    )
    assert fallback.status_code == 200
    fb_data = fallback.json()
    assert fb_data["status"] == "ok"
    assert "Anomalia rilevata" in fb_data["question"]


def test_t1_f8_05_doctor_recommendations_patient_scoped_and_chat_stream(client, mock_ollama):
    """[Target M2] /api/doctor/recommendations scopes context/note/fallback to patient_id and /api/doctor/chat/stream emits SSE."""
    mock_ollama.reply_text = "Raccomandazione personalizzata per Giulia Marchetti."
    rec_p2 = client.post(
        "/api/doctor/recommendations",
        json={"model": "mock-gluco:latest", "patient_id": 2, "days": 14, "save_note": True},
    )
    assert rec_p2.status_code == 200
    r2 = rec_p2.json()
    assert r2.get("patient_id") == 2
    assert "Giulia Marchetti" in r2["recommendation"]
    chat_req = next(r for r in reversed(mock_ollama.requests) if r["path"] == "/api/chat")
    assert "Giulia Marchetti" in json.dumps(chat_req["body"])
    p2_notes = [n["content"] for n in client.get("/api/doctor/patients/2").json()["notes"]]
    assert any("Giulia Marchetti" in c for c in p2_notes)

    # Offline fallback for patient_id=2
    mock_ollama.fail_status = 503
    rec_p2_off = client.post(
        "/api/doctor/recommendations",
        json={"model": "mock-gluco:latest", "patient_id": 2, "days": 14, "save_note": False},
    )
    assert rec_p2_off.status_code == 200
    assert rec_p2_off.json().get("patient_id") == 2
    assert "Giulia Marchetti" in rec_p2_off.json()["recommendation"]

    # Default patient_id=None -> live patient #1 (Antonio Latela)
    rec_default = client.post(
        "/api/doctor/recommendations",
        json={"model": "mock-gluco:latest", "days": 14, "save_note": False},
    )
    assert rec_default.status_code == 200
    assert rec_default.json().get("patient_id") == 1
    assert "Antonio Latela" in rec_default.json()["recommendation"]

    # Doctor chat stream online
    mock_ollama.fail_status = None
    mock_ollama.reply_text = None
    mock_ollama.stream_tokens = ["Sintesi ", "reparto."]
    doc_stream = client.post(
        "/api/doctor/chat/stream",
        json={"model": "mock-gluco:latest", "message": "Riepilogo coorte"},
    )
    assert doc_stream.status_code == 200
    assert "text/event-stream" in doc_stream.headers["content-type"]
    frames = _parse_sse_events(doc_stream.text)
    assert frames[-1].get("done") is True
    assert "".join(f.get("token", "") for f in frames) == "Sintesi reparto."

    doc_chat_req = next(r for r in reversed(mock_ollama.requests) if r["path"] == "/api/chat")
    doc_body = doc_chat_req["body"]
    assert doc_body["model"] == "mock-gluco:latest"
    assert doc_body["messages"][0]["role"] == "system"
    assert "=== CONTESTO OSPEDALIERO / COORTE" in doc_body["messages"][0]["content"]
    assert "=== ELENCO PAZIENTI & ALERT ===" in doc_body["messages"][0]["content"]
    assert doc_body["messages"][-1] == {"role": "user", "content": "Riepilogo coorte"}


def test_t1_f8_06_doctor_chat_stream_offline_emits_sse_error(client, offline_ollama):
    """[Baseline] /api/doctor/chat/stream emits structured SSE error frame when Ollama is unreachable."""
    resp = client.post(
        "/api/doctor/chat/stream",
        json={"model": "mock-gluco:latest", "message": "Riepilogo reparto"},
    )
    assert resp.status_code == 200
    assert "text/event-stream" in resp.headers["content-type"]
    frames = _parse_sse_events(resp.text)
    assert len(frames) >= 1
    assert frames[-1].get("done") is True
    assert frames[-1].get("error")


# =============================================================================
# Headless Chrome CDP Browser Smoke Tests (@pytest.mark.browser)
# =============================================================================


@pytest.mark.browser
def test_browser_smoke_patient_portal(live_server, cdp_browser):
    """Smoke E2E: Patient Portal (/) hydrates via live_server + mock_ollama_server without console/network errors."""
    cdp_browser.clear_events()
    cdp_browser.navigate(f"{live_server}/", wait_load=True)

    cdp_browser.wait_for(
        "document.querySelector('#hero-glucose')?.textContent?.trim() !== '--' "
        "&& !!document.querySelector('#mainGlucoseChart')",
        timeout=15.0,
    )
    hero_val = cdp_browser.eval("document.querySelector('#hero-glucose').textContent.trim()")
    assert float(hero_val) > 0
    patient_name = cdp_browser.eval("document.querySelector('#sidebar-patient-name').textContent")
    assert "Antonio Latela" in patient_name

    cdp_browser.click('#desktop-nav [data-tab="analytics"]')
    cdp_browser.wait_for(
        "!document.querySelector('#tab-analytics').classList.contains('hidden') "
        "&& document.querySelector('#an-gmi')?.textContent !== '--%'",
        timeout=10.0,
    )
    cdp_browser.assert_clean()


@pytest.mark.browser
def test_browser_smoke_doctor_portal(live_server, cdp_browser):
    """Smoke E2E: Doctor Portal (/medico) hydrates cohort, filters search, and opens patient record cleanly."""
    cdp_browser.clear_events()
    cdp_browser.navigate(f"{live_server}/medico", wait_load=True)

    cdp_browser.wait_for(
        "document.querySelectorAll('#patients-tbody tr').length >= 8",
        timeout=15.0,
    )
    cdp_browser.fill("#patient-search", "Antonio")
    assert int(cdp_browser.eval("document.querySelectorAll('#patients-tbody tr').length")) >= 1

    cdp_browser.fill("#patient-search", "")
    cdp_browser.click("#patients-tbody tr:first-child button")
    cdp_browser.wait_for(
        "!document.querySelector('#view-record').classList.contains('hidden')",
        timeout=10.0,
    )
    cdp_browser.assert_clean()
