"""Tier 2 Opaque-Box E2E Tests — Backend Boundary & Negative Cases F1–F8 (44 tests)."""

from __future__ import annotations

import json
import math
import sqlite3
import threading
import time
from datetime import datetime, timedelta, timezone

import pytest


def _parse_sse_events(body_text: str) -> list[dict]:
    frames = []
    for raw_line in body_text.splitlines():
        line = raw_line.strip()
        if line.startswith("data: "):
            frames.append(json.loads(line[6:].strip()))
    return frames


# =============================================================================
# Feature 1: SQLite Persistence & Hygiene Boundaries (5 tests)
# =============================================================================


def test_t2_f1_01_empty_glucose_readings_degrades_gracefully(client, isolated_db_path):
    """[Baseline] Empty glucose_readings table produces safe 200 degradations across all read endpoints."""
    conn = sqlite3.connect(str(isolated_db_path))
    try:
        conn.execute("DELETE FROM glucose_readings")
        conn.commit()
    finally:
        conn.close()

    dash = client.get("/api/dashboard?hours=24")
    assert dash.status_code == 200
    assert dash.json()["latest_reading"] is None
    assert dash.json()["readings"] == []

    an = client.get("/api/analytics?days=14")
    assert an.status_code == 200
    assert "error" in an.json()

    pred = client.get("/api/predict?horizon=120")
    assert pred.status_code == 200
    assert pred.json()["model_name"] == "InsufficientData"
    assert pred.json()["points"] == []

    ov = client.get("/api/doctor/overview?days=14")
    assert ov.status_code == 200
    assert "error" in ov.json()["report"]


def test_t2_f1_02_parallel_sqlite_reads_and_writes_no_lock_errors(client, isolated_db_path):
    """[Target M1] Concurrent reads and writes while another writer holds a brief transaction succeed without lock errors."""
    lock_acquired = threading.Event()
    errors: list[Exception] = []

    def _writer() -> None:
        wconn = sqlite3.connect(str(isolated_db_path), timeout=5.0)
        try:
            wconn.execute("BEGIN IMMEDIATE")
            lock_acquired.set()
            time.sleep(0.15)
            wconn.commit()
        except Exception as exc:  # pragma: no cover - diagnostic capture
            errors.append(exc)
            lock_acquired.set()
        finally:
            wconn.close()

    t = threading.Thread(target=_writer)
    t.start()
    assert lock_acquired.wait(timeout=3.0)

    r_dash = client.get("/api/dashboard?hours=1")
    r_ing = client.post("/api/ingest", json={"glucose": 133.0, "source": "concurrent"})
    r_ev = client.post("/api/events", json={"event_type": "meal", "title": "Spuntino", "carbs": 15})
    t.join(timeout=5.0)

    assert not errors
    assert r_dash.status_code == 200
    assert r_ing.status_code == 200
    assert r_ev.status_code == 200


def test_t2_f1_03_corrupted_alerts_json_degrades_to_empty_list(client, isolated_db_path):
    """[Baseline] Malformed alerts_json in hospital_patients degrades safely to [] without 500."""
    conn = sqlite3.connect(str(isolated_db_path))
    try:
        conn.execute("UPDATE hospital_patients SET alerts_json = '{bad-json' WHERE id = 2")
        conn.commit()
    finally:
        conn.close()

    cohort = client.get("/api/doctor/cohort?scope=institute&days=14")
    assert cohort.status_code == 200
    p2_coh = next(p for p in cohort.json()["patients"] if p["id"] == 2)
    assert p2_coh["alerts"] == []

    rec = client.get("/api/doctor/patients/2?days=14")
    assert rec.status_code == 200
    assert rec.json()["patient"]["alerts"] == []


def test_t2_f1_04_legacy_db_schema_migrates_without_data_loss(client_factory, isolated_db_path):
    """[Baseline] Legacy SQLite tables missing migrated columns upgrade cleanly during startup without data loss."""
    conn = sqlite3.connect(str(isolated_db_path))
    try:
        conn.executescript(
            """
            CREATE TABLE user_profile (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                name TEXT NOT NULL DEFAULT 'Antonio Latela',
                age INTEGER NOT NULL DEFAULT 34,
                diabetes_type TEXT NOT NULL DEFAULT 'Tipo 1',
                target_low INTEGER NOT NULL DEFAULT 70,
                target_high INTEGER NOT NULL DEFAULT 180,
                urgent_low INTEGER NOT NULL DEFAULT 54,
                urgent_high INTEGER NOT NULL DEFAULT 250,
                carb_ratio REAL NOT NULL DEFAULT 10.0,
                isf REAL NOT NULL DEFAULT 45.0,
                basal_units REAL NOT NULL DEFAULT 18.0,
                unit TEXT NOT NULL DEFAULT 'mg/dL',
                simulation_paused INTEGER NOT NULL DEFAULT 0,
                simulation_scenario TEXT NOT NULL DEFAULT 'normal'
            );
            CREATE TABLE vitals (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp TEXT NOT NULL,
                heart_rate INTEGER NOT NULL,
                hrv INTEGER NOT NULL,
                systolic_bp INTEGER NOT NULL,
                diastolic_bp INTEGER NOT NULL,
                spo2 REAL NOT NULL,
                body_temp REAL NOT NULL,
                steps INTEGER NOT NULL DEFAULT 0,
                sleep_score INTEGER NOT NULL DEFAULT 80
            );
            CREATE TABLE hospital_patients (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                full_name TEXT NOT NULL,
                age INTEGER NOT NULL,
                diabetes_type TEXT NOT NULL,
                physician TEXT NOT NULL,
                institute TEXT NOT NULL,
                unit_ward TEXT NOT NULL,
                is_live_patient INTEGER NOT NULL DEFAULT 0,
                current_glucose REAL NOT NULL,
                trend_arrow TEXT NOT NULL,
                tir REAL NOT NULL,
                titr REAL NOT NULL,
                tbr REAL NOT NULL,
                tar REAL NOT NULL,
                gmi REAL NOT NULL,
                cv REAL NOT NULL,
                gri REAL NOT NULL,
                gri_zone TEXT NOT NULL,
                tdd REAL NOT NULL,
                stress_level INTEGER NOT NULL,
                sleep_hours REAL NOT NULL,
                sensor_active_pct REAL NOT NULL,
                alerts_json TEXT NOT NULL DEFAULT '[]'
            );
            CREATE TABLE doctor_notes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp TEXT NOT NULL,
                author TEXT NOT NULL,
                model TEXT DEFAULT '',
                category TEXT NOT NULL,
                content TEXT NOT NULL
            );
            """
        )
        now_iso = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
        conn.execute(
            "INSERT INTO vitals (timestamp, heart_rate, hrv, systolic_bp, diastolic_bp, spo2, body_temp, steps, sleep_score) "
            "VALUES (?, 77, 50, 120, 80, 98.5, 36.6, 3000, 82)",
            (now_iso,),
        )
        conn.execute(
            "INSERT INTO hospital_patients (full_name, age, diabetes_type, physician, institute, unit_ward, is_live_patient, current_glucose, trend_arrow, tir, titr, tbr, tar, gmi, cv, gri, gri_zone, tdd, stress_level, sleep_hours, sensor_active_pct, alerts_json) "
            "VALUES ('Paziente Legacy', 45, 'Tipo 2', 'Dr. Conti', 'San Matteo', 'Amb', 0, 130, '→', 70.0, 50.0, 2.0, 28.0, 6.9, 30.0, 22.0, 'Zona B', 30.0, 30, 7.0, 95.0, '[]')"
        )
        conn.commit()
    finally:
        conn.close()

    with client_factory() as c:
        dash = c.get("/api/dashboard?hours=24")
        assert dash.status_code == 200
        assert dash.json()["latest_vital"]["heart_rate"] == 77

        rec = c.get("/api/doctor/patients/1?days=14")
        assert rec.status_code == 200
        p = rec.json()["patient"]
        assert p["full_name"] == "Paziente Legacy"
        assert p["target_low"] == 70
        assert p["clinical_notes"] == ""


def test_t2_f1_05_user_profile_single_row_invariant(client, isolated_db_path):
    """[Baseline] SQLite CHECK (id = 1) enforces single-row invariant on user_profile."""
    assert client.get("/api/health").status_code == 200
    conn = sqlite3.connect(str(isolated_db_path))
    try:
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("INSERT INTO user_profile (id) VALUES (2)")
        cnt = conn.execute("SELECT COUNT(*) FROM user_profile").fetchone()[0]
        assert cnt == 1
    finally:
        conn.close()


# =============================================================================
# Feature 2: Physiological CGM Simulator Boundaries (6 tests)
# =============================================================================


def test_t2_f2_01_ingest_exact_min_max_bounds(client):
    """[Baseline] POST /api/ingest accepts exact boundary glucose values 20.0 and 600.0."""
    r_min = client.post("/api/ingest", json={"glucose": 20.0, "source": "min_bound"})
    assert r_min.status_code == 200
    assert r_min.json()["reading"]["glucose"] == 20.0

    r_max = client.post("/api/ingest", json={"glucose": 600.0, "source": "max_bound"})
    assert r_max.status_code == 200
    assert r_max.json()["reading"]["glucose"] == 600.0


def test_t2_f2_02_ingest_out_of_bounds_and_non_numeric_rejected(client, isolated_db_path):
    """[Baseline] POST /api/ingest rejects out-of-range and non-numeric glucose with 422 and zero DB writes."""
    conn = sqlite3.connect(str(isolated_db_path))
    try:
        before = conn.execute("SELECT COUNT(*) FROM glucose_readings").fetchone()[0]
    finally:
        conn.close()

    for bad in ({"glucose": 19.9}, {"glucose": 600.1}, {"glucose": "abc"}, {"glucose": True}):
        resp = client.post("/api/ingest", json=bad)
        assert resp.status_code == 422

    conn = sqlite3.connect(str(isolated_db_path))
    try:
        after = conn.execute("SELECT COUNT(*) FROM glucose_readings").fetchone()[0]
        assert after == before
    finally:
        conn.close()


def test_t2_f2_03_rapid_ingest_monotonic_timestamps_no_zero_div(client):
    """[Target M1] Rapid consecutive simulated and manual ingests yield finite trend_rate and strictly increasing timestamps."""
    timestamps: list[datetime] = []
    for _ in range(3):
        r = client.post("/api/ingest")
        assert r.status_code == 200
        rd = r.json()["reading"]
        assert math.isfinite(rd["trend_rate"])
        timestamps.append(datetime.fromisoformat(rd["timestamp"]))

    for g in (130.0, 135.0):
        r = client.post("/api/ingest", json={"glucose": g, "source": "rapid_manual"})
        assert r.status_code == 200
        rd = r.json()["reading"]
        assert math.isfinite(rd["trend_rate"])
        timestamps.append(datetime.fromisoformat(rd["timestamp"]))

    for i in range(len(timestamps) - 1):
        assert timestamps[i] < timestamps[i + 1]


def test_t2_f2_04_manual_step_works_while_simulation_paused(client):
    """[Baseline] Manual POST /api/ingest steps simulation even when simulation_paused is enabled."""
    assert client.patch("/api/profile", json={"simulation_paused": True}).status_code == 200
    step = client.post("/api/ingest")
    assert step.status_code == 200
    assert step.json()["status"] == "simulated"


def test_t2_f2_05_prolonged_extreme_scenarios_recover_without_trapping(client):
    """[Baseline] Prolonged hypo_risk and post_meal_spike scenarios stay bounded and recover under normal scenario."""
    assert client.patch("/api/profile", json={"simulation_scenario": "hypo_risk"}).status_code == 200
    low_vals = []
    for _ in range(20):
        r = client.post("/api/ingest")
        assert r.status_code == 200
        g = r.json()["reading"]["glucose"]
        assert 40.0 <= g <= 380.0
        low_vals.append(g)

    assert client.patch("/api/profile", json={"simulation_scenario": "normal"}).status_code == 200
    assert client.post("/api/events", json={"event_type": "meal", "title": "Zucchero", "carbs": 45, "glycemic_index": "high"}).status_code == 200
    rec_low = [client.post("/api/ingest").json()["reading"]["glucose"] for _ in range(15)]
    assert max(rec_low) > min(low_vals)

    assert client.patch("/api/profile", json={"simulation_scenario": "post_meal_spike"}).status_code == 200
    high_vals = []
    for _ in range(20):
        r = client.post("/api/ingest")
        assert r.status_code == 200
        g = r.json()["reading"]["glucose"]
        assert 40.0 <= g <= 380.0
        high_vals.append(g)

    assert client.patch("/api/profile", json={"simulation_scenario": "normal"}).status_code == 200
    rec_high = [client.post("/api/ingest").json()["reading"]["glucose"] for _ in range(15)]
    assert all(40.0 <= v <= 380.0 for v in rec_high)
    assert any(v < 380.0 for v in rec_high)
    assert rec_high[-1] < 260.0


def test_t2_f2_06_ingest_invalid_json_or_empty_body_handling(client):
    """[Baseline] POST /api/ingest handles {}, null, and {glucose: null} as simulated step, and rejects malformed JSON."""
    for body in ({}, None, {"glucose": None}):
        resp = client.post("/api/ingest", json=body)
        assert resp.status_code == 200
        assert resp.json()["status"] == "simulated"

    bad = client.post("/api/ingest", content="not-json", headers={"Content-Type": "application/json"})
    assert bad.status_code == 422


# =============================================================================
# Feature 3: Nightscout-Compatible Ingestion Boundaries (5 tests)
# =============================================================================


def test_t2_f3_01_nightscout_sgv_exact_bounds_and_out_of_range(client, isolated_db_path):
    """[Target M1] POST /api/v1/entries accepts sgv=20/600 and rejects out-of-bounds values with 422."""
    assert client.post("/api/v1/entries", json={"sgv": 20}).status_code == 200
    assert client.post("/api/v1/entries", json={"sgv": 600}).status_code == 200

    conn = sqlite3.connect(str(isolated_db_path))
    try:
        before = conn.execute("SELECT COUNT(*) FROM glucose_readings").fetchone()[0]
    finally:
        conn.close()

    for bad_sgv in (19.9, 600.1, -10):
        r = client.post("/api/v1/entries", json={"sgv": bad_sgv})
        assert r.status_code == 422

    conn = sqlite3.connect(str(isolated_db_path))
    try:
        after = conn.execute("SELECT COUNT(*) FROM glucose_readings").fetchone()[0]
        assert after == before
    finally:
        conn.close()


def test_t2_f3_02_nightscout_missing_or_non_numeric_sgv_returns_422(client, isolated_db_path):
    """[Target M1] Missing, null, boolean, or non-numeric sgv and invalid container types return 422 without DB writes."""
    conn = sqlite3.connect(str(isolated_db_path))
    try:
        before = conn.execute("SELECT COUNT(*) FROM glucose_readings").fetchone()[0]
    finally:
        conn.close()

    for payload in (
        {"direction": "Flat"},
        {"sgv": None},
        {"sgv": "high"},
        {"sgv": True},
        "not-a-dict",
        ["bad"],
    ):
        resp = client.post("/api/v1/entries", json=payload)
        assert resp.status_code == 422

    conn = sqlite3.connect(str(isolated_db_path))
    try:
        after = conn.execute("SELECT COUNT(*) FROM glucose_readings").fetchone()[0]
        assert after == before
    finally:
        conn.close()


def test_t2_f3_03_nightscout_invalid_datestring_or_date_returns_422(client, isolated_db_path):
    """[Target M1] Invalid dateString or epoch date returns 422 without poisoning SQLite or breaking analytics."""
    conn = sqlite3.connect(str(isolated_db_path))
    try:
        before = conn.execute("SELECT COUNT(*) FROM glucose_readings").fetchone()[0]
    finally:
        conn.close()

    for payload in (
        {"sgv": 120, "dateString": "not-a-date"},
        {"sgv": 120, "dateString": "2026-99-99"},
        {"sgv": 120, "date": "bad"},
        {"sgv": 120, "date": -5},
    ):
        resp = client.post("/api/v1/entries", json=payload)
        assert resp.status_code == 422

    conn = sqlite3.connect(str(isolated_db_path))
    try:
        after = conn.execute("SELECT COUNT(*) FROM glucose_readings").fetchone()[0]
        assert after == before
    finally:
        conn.close()

    assert client.get("/api/analytics?days=14").status_code == 200


def test_t2_f3_04_nightscout_mixed_batch_atomic_rejection(client, isolated_db_path):
    """[Target M1] Mixed valid+invalid Nightscout batch rejects atomically with 422 and zero partial inserts."""
    conn = sqlite3.connect(str(isolated_db_path))
    try:
        before = conn.execute("SELECT COUNT(*) FROM glucose_readings").fetchone()[0]
    finally:
        conn.close()

    assert client.post("/api/v1/entries", json=[{"sgv": 125}, {"sgv": 9999}]).status_code == 422
    assert (
        client.post("/api/v1/entries", json=[{"sgv": 125}, {"sgv": 130, "dateString": "bad"}]).status_code
        == 422
    )

    conn = sqlite3.connect(str(isolated_db_path))
    try:
        after = conn.execute("SELECT COUNT(*) FROM glucose_readings").fetchone()[0]
        assert after == before
    finally:
        conn.close()


def test_t2_f3_05_nightscout_empty_list_and_unknown_direction(client):
    """[Baseline] Empty Nightscout list returns 422 (non-empty list required) and unknown direction defaults to '→'."""
    empty_resp = client.post("/api/v1/entries", json=[])
    assert empty_resp.status_code == 422

    unk = client.post("/api/v1/entries", json={"sgv": 128, "direction": "NOT COMPUTABLE"})
    assert unk.status_code == 200
    assert unk.json() == {"status": "ok", "ingested": 1}
    latest = client.get("/api/dashboard?hours=1").json()["latest_reading"]
    assert latest["trend_arrow"] == "→"


# =============================================================================
# Feature 4: Events, Vitals & Profile Boundaries (5 tests)
# =============================================================================


def test_t2_f4_01_events_invalid_timestamp_and_title_boundaries(client):
    """[Target M1] POST /api/events rejects invalid title, event_type, and timestamp while accepting max title len 120."""
    assert client.post("/api/events", json={"event_type": "meal", "title": ""}).status_code == 422
    assert client.post("/api/events", json={"event_type": "meal", "title": "x" * 121}).status_code == 422
    assert client.post("/api/events", json={"event_type": "snack", "title": "Mela"}).status_code == 422
    assert (
        client.post(
            "/api/events",
            json={"event_type": "meal", "title": "Pasto", "timestamp": "invalid-iso"},
        ).status_code
        == 422
    )

    ok_120 = client.post("/api/events", json={"event_type": "meal", "title": "x" * 120})
    assert ok_120.status_code == 200


def test_t2_f4_02_events_numeric_bounds(client):
    """[Baseline] POST /api/events enforces exact numeric bounds on carbs, insulin_units, and duration_min."""
    in_bounds = client.post(
        "/api/events",
        json={
            "event_type": "meal",
            "title": "Test Bounds",
            "carbs": 500,
            "insulin_units": 100,
            "duration_min": 600,
        },
    )
    assert in_bounds.status_code == 200
    assert (
        client.post(
            "/api/events",
            json={"event_type": "meal", "title": "Zero Carbs", "carbs": 0},
        ).status_code
        == 200
    )

    for bad in (
        {"event_type": "meal", "title": "Bad", "carbs": 500.1},
        {"event_type": "meal", "title": "Bad", "carbs": -1},
        {"event_type": "insulin", "title": "Bad", "insulin_units": 100.1},
        {"event_type": "exercise", "title": "Bad", "duration_min": 601},
    ):
        assert client.post("/api/events", json=bad).status_code == 422


def test_t2_f4_03_vitals_exact_min_max_and_out_of_bounds(client):
    """[Baseline] POST /api/vitals accepts exact min/max boundaries and rejects out-of-range values with 422."""
    min_payload = {
        "heart_rate": 30,
        "hrv": 5,
        "systolic_bp": 70,
        "diastolic_bp": 40,
        "spo2": 70.0,
        "body_temp": 34.0,
        "steps": 0,
        "sleep_score": 0,
    }
    max_payload = {
        "heart_rate": 220,
        "hrv": 200,
        "systolic_bp": 240,
        "diastolic_bp": 140,
        "spo2": 100.0,
        "body_temp": 42.0,
        "steps": 100000,
        "sleep_score": 100,
    }
    assert client.post("/api/vitals", json=min_payload).status_code == 200
    assert client.post("/api/vitals", json=max_payload).status_code == 200

    for key, val in (("heart_rate", 29), ("spo2", 100.1), ("body_temp", 42.1)):
        bad = dict(min_payload)
        bad[key] = val
        assert client.post("/api/vitals", json=bad).status_code == 422


def test_t2_f4_04_profile_patch_rejects_inverted_or_equal_targets(client):
    """[Target M1] PATCH /api/profile enforces target_low < target_high on both combined and partial updates."""
    assert client.patch("/api/profile", json={"target_low": 120, "target_high": 120}).status_code == 422
    assert client.patch("/api/profile", json={"target_high": 120}).status_code == 200
    assert client.patch("/api/profile", json={"target_low": 120}).status_code == 422


def test_t2_f4_05_profile_patch_empty_and_invalid_enums(client):
    """[Baseline] PATCH /api/profile returns 400 on empty payload and 422 on invalid unit or scenario enums."""
    assert client.patch("/api/profile", json={}).status_code == 400
    assert client.patch("/api/profile", json={"unit": "g/L"}).status_code == 422
    assert client.patch("/api/profile", json={"simulation_scenario": "invalid"}).status_code == 422


# =============================================================================
# Feature 5: Smart Devices & Multimodal Anomaly Boundaries (5 tests)
# =============================================================================


def test_t2_f5_01_toggle_unknown_device_returns_404(client):
    """[Baseline] POST /api/devices/{provider}/toggle returns 404 for unknown provider."""
    assert client.post("/api/devices/unknown_watch/toggle").status_code == 404


def test_t2_f5_02_device_sync_preserves_explicit_zero_values(client):
    """[Target M1] POST /api/devices/sync preserves explicit numeric 0 / 0.0 values without default fallback."""
    payload = {
        "provider": "apple_watch",
        "stress_level": 0,
        "sleep_hours": 0.0,
        "deep_sleep_min": 0,
        "sleep_score": 0,
        "active_calories": 0,
        "steps": 0,
    }
    resp = client.post("/api/devices/sync", json=payload)
    assert resp.status_code == 200
    tel = resp.json()["telemetry"]
    assert tel["stress_level"] == 0
    assert tel["sleep_hours"] == 0.0
    assert tel["deep_sleep_min"] == 0
    assert tel["sleep_score"] == 0
    assert tel["active_calories"] == 0
    assert tel["steps"] == 0

    lv = client.get("/api/dashboard?hours=1").json()["latest_vital"]
    assert lv["stress_level"] == 0
    assert lv["sleep_hours"] == 0.0
    assert lv["deep_sleep_min"] == 0
    assert lv["sleep_score"] == 0
    assert lv["active_calories"] == 0
    assert lv["steps"] == 0


def test_t2_f5_03_device_sync_invalid_provider_and_bounds_rejected(client):
    """[Baseline] POST /api/devices/sync rejects unknown provider and out-of-range wearable biometrics with 422."""
    for bad in (
        {"provider": "samsung"},
        {"provider": "garmin", "heart_rate": 29},
        {"provider": "garmin", "sleep_hours": 24.5},
        {"provider": "garmin", "stress_level": 101},
    ):
        assert client.post("/api/devices/sync", json=bad).status_code == 422


def test_t2_f5_04_anomalies_deduplicated_within_30_minutes(client, isolated_db_path):
    """[Baseline] Repeated GET /api/anomalies within 30 minutes deduplicates open hypo_alert rows."""
    assert client.post("/api/ingest", json={"glucose": 52.0, "source": "dedup"}).status_code == 200
    for _ in range(3):
        assert client.get("/api/anomalies").status_code == 200

    conn = sqlite3.connect(str(isolated_db_path))
    try:
        cnt = conn.execute(
            "SELECT COUNT(*) FROM anomalies WHERE anomaly_type = 'hypo_alert' AND status = 'open'"
        ).fetchone()[0]
        assert cnt == 1
    finally:
        conn.close()


def test_t2_f5_05_missing_anomaly_id_returns_404_on_ack_and_ask(client, offline_ollama):
    """[Target M1] Nonexistent anomaly ID returns 404 on both /ack and /ask-llm."""
    assert client.post("/api/anomalies/999999/ack", json={"user_feedback": "ok"}).status_code == 404
    assert client.post("/api/anomalies/999999/ask-llm", json={"model": "x"}).status_code == 404


# =============================================================================
# Feature 6: Doctor Cohort, Clinical Records, Labs & Meds Boundaries (5 tests)
# =============================================================================


def test_t2_f6_01_missing_patient_id_returns_404_on_get_and_patch(client):
    """[Baseline] Missing hospital patient ID returns 404 on GET and PATCH."""
    assert client.get("/api/doctor/patients/999999").status_code == 404
    assert client.patch("/api/doctor/patients/999999", json={"basal_units": 20.0}).status_code == 404


def test_t2_f6_02_patch_patient_rejects_empty_and_inverted_targets(client):
    """[Target M1] PATCH /api/doctor/patients/1 returns 400 on {} and 422 when target_low >= target_high."""
    assert client.patch("/api/doctor/patients/1", json={}).status_code == 400
    assert client.patch("/api/doctor/patients/1", json={"target_low": 120, "target_high": 120}).status_code == 422
    assert client.patch("/api/doctor/patients/1", json={"target_high": 120}).status_code == 200
    assert client.patch("/api/doctor/patients/1", json={"target_low": 120}).status_code == 422


def test_t2_f6_03_create_lab_or_med_for_missing_patient_returns_404(client):
    """[Target M1] Creating lab or medication for missing patient returns 404."""
    assert (
        client.post(
            "/api/doctor/patients/999999/labs",
            json={"test_date": "2026-11-24", "test_name": "HbA1c", "value": "7.0", "unit": "%"},
        ).status_code
        == 404
    )
    assert (
        client.post(
            "/api/doctor/patients/999999/medications",
            json={"name": "Metformina", "dosage": "500 mg", "schedule": "Cena"},
        ).status_code
        == 404
    )


def test_t2_f6_04_missing_lab_or_med_id_returns_404_on_patch_delete(client):
    """[Target M1] Missing lab/med IDs return 404 on PATCH/DELETE; empty PATCH returns 400; double DELETE returns 404."""
    assert client.delete("/api/doctor/labs/999999").status_code == 404
    assert client.patch("/api/doctor/medications/999999", json={"dosage": "10mg"}).status_code == 404
    assert client.delete("/api/doctor/medications/999999").status_code == 404
    assert client.patch("/api/doctor/medications/1", json={}).status_code == 400

    lab = client.post(
        "/api/doctor/patients/2/labs",
        json={"test_date": "2026-11-24", "test_name": "TSH", "value": "2.0", "unit": "mUI/L"},
    ).json()
    assert client.delete(f"/api/doctor/labs/{lab['id']}").status_code == 200
    assert client.delete(f"/api/doctor/labs/{lab['id']}").status_code == 404

    med = client.post(
        "/api/doctor/patients/2/medications",
        json={"name": "Statina", "dosage": "10 mg", "schedule": "Sera"},
    ).json()
    assert client.delete(f"/api/doctor/medications/{med['id']}").status_code == 200
    assert client.delete(f"/api/doctor/medications/{med['id']}").status_code == 404


def test_t2_f6_05_cohort_empty_physician_zero_division_safe(client):
    """[Baseline] Filtering cohort to a physician with 0 patients returns empty summary without ZeroDivisionError."""
    resp = client.get("/api/doctor/cohort?scope=my_patients&physician=Dr.%20Nessuno&days=14")
    assert resp.status_code == 200
    data = resp.json()
    assert data["summary"]["total_patients"] == 0
    assert data["patients"] == []
    assert data["alerts"] == []
    assert data["summary"]["avg_tir"] == 0.0


# =============================================================================
# Feature 7: ML Forecasting & Analytics Boundaries (6 tests)
# =============================================================================


def test_t2_f7_01_predict_insufficient_data_under_60_readings(client, isolated_db_path):
    """[Baseline] GET /api/predict returns InsufficientData when fewer than 60 readings exist."""
    conn = sqlite3.connect(str(isolated_db_path))
    try:
        conn.execute(
            "DELETE FROM glucose_readings WHERE id NOT IN "
            "(SELECT id FROM glucose_readings ORDER BY id DESC LIMIT 25)"
        )
        conn.commit()
    finally:
        conn.close()

    resp = client.get("/api/predict?horizon=120")
    assert resp.status_code == 200
    data = resp.json()
    assert data["model_name"] == "InsufficientData"
    assert data["points"] == []
    assert data["hypo_risk_pct"] == 0.0
    assert data["hyper_risk_pct"] == 0.0


def test_t2_f7_02_predict_horizon_boundaries(client):
    """[Baseline] GET /api/predict enforces horizon bounds 15..180."""
    r15 = client.get("/api/predict?horizon=15")
    assert r15.status_code == 200
    assert [p["minutes_ahead"] for p in r15.json()["points"]] == [15]

    r180 = client.get("/api/predict?horizon=180")
    assert r180.status_code == 200
    pts180 = r180.json()["points"]
    assert len(pts180) >= 6
    assert all(p["minutes_ahead"] <= 180 for p in pts180)

    assert client.get("/api/predict?horizon=14").status_code == 422
    assert client.get("/api/predict?horizon=181").status_code == 422


def test_t2_f7_03_analytics_days_and_dashboard_hours_boundaries(client):
    """[Baseline] Query bounds days=1..30 and hours=1..336 are enforced with 422 outside bounds."""
    assert client.get("/api/analytics?days=1").status_code == 200
    assert client.get("/api/analytics?days=30").status_code == 200
    assert client.get("/api/analytics?days=0").status_code == 422
    assert client.get("/api/analytics?days=31").status_code == 422

    assert client.get("/api/dashboard?hours=1").status_code == 200
    assert client.get("/api/dashboard?hours=336").status_code == 200
    assert client.get("/api/dashboard?hours=0").status_code == 422
    assert client.get("/api/dashboard?hours=337").status_code == 422


def test_t2_f7_04_analytics_flat_glucose_series_zero_sd_no_nan(client, isolated_db_path):
    """[Baseline] Identical flat glucose readings yield zero sd/cv/mage, stable trend, and finite metrics."""
    now = datetime.now(timezone.utc).replace(microsecond=0)
    rows = [
        ((now - timedelta(hours=i)).isoformat(), 120.0, 0.0, "→", 0.0, 0.0, "flat")
        for i in range(15)
    ]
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
    a = resp.json()
    assert a["sd"] == 0.0
    assert a["cv"] == 0.0
    assert a["mage"] == 0.0
    assert a["a1c_projection"]["trend_direction"] == "stable"
    assert a["a1c_projection"]["slope_per_week"] == 0.0
    for key in ("mean_glucose", "median_glucose", "gmi", "ea1c", "a1c_ifcc", "lbgi", "hbgi"):
        assert math.isfinite(a[key])


def test_t2_f7_05_predict_sparse_gaps_under_40_buckets_safe(client, isolated_db_path):
    """[Baseline] >=60 readings mapping to <40 5-min resampled buckets return InsufficientData safely."""
    now = datetime.now(timezone.utc).replace(microsecond=0)
    rows_dense_buckets = [
        ((now - timedelta(minutes=5 * (i // 3), seconds=(i % 3) * 20)).isoformat(), 125.0, 0.0, "→", 0.0, 0.0, "sparse")
        for i in range(65)
    ]
    conn = sqlite3.connect(str(isolated_db_path))
    try:
        conn.execute("DELETE FROM glucose_readings")
        conn.executemany(
            "INSERT INTO glucose_readings (timestamp, glucose, trend_rate, trend_arrow, iob, cob, source) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            rows_dense_buckets,
        )
        conn.commit()
    finally:
        conn.close()

    resp = client.get("/api/predict?horizon=120")
    assert resp.status_code == 200
    assert resp.json()["model_name"] == "InsufficientData"
    assert resp.json()["points"] == []


def test_t2_f7_06_analytics_invalid_days_on_doctor_endpoints(client):
    """[Baseline] Doctor analytics endpoints enforce days=1..30 and valid scope enum with 422."""
    assert client.get("/api/doctor/overview?days=0").status_code == 422
    assert client.get("/api/doctor/overview?days=31").status_code == 422
    assert client.get("/api/doctor/cohort?days=0").status_code == 422
    assert client.get("/api/doctor/cohort?days=31").status_code == 422
    assert client.get("/api/doctor/cohort?scope=invalid").status_code == 422
    assert client.get("/api/doctor/patients/1?days=0").status_code == 422
    assert client.get("/api/doctor/patients/1?days=31").status_code == 422


# =============================================================================
# Feature 8: Ollama AI Assistant & Doctor Advice Boundaries (7 tests)
# =============================================================================


def test_t2_f8_01_chat_stream_rejects_empty_model_or_message(client):
    """[Baseline] Both patient and doctor chat stream endpoints return 422 on empty model or message."""
    for path in ("/api/assistant/chat/stream", "/api/doctor/chat/stream"):
        assert client.post(path, json={"model": "", "message": "ciao"}).status_code == 422
        assert client.post(path, json={"model": "m", "message": ""}).status_code == 422


def test_t2_f8_02_chat_stream_failure_emits_sse_error_without_orphan_user_msg(client, mock_ollama):
    """[Target M2] Pre-stream Ollama HTTP 500 failure emits SSE error and leaves 0 orphan user rows."""
    assert client.delete("/api/assistant/history").status_code == 200
    mock_ollama.fail_status = 500

    resp = client.post(
        "/api/assistant/chat/stream",
        json={"model": "mock-gluco:latest", "message": "Messaggio fallito 500"},
    )
    assert resp.status_code == 200
    assert "text/event-stream" in resp.headers["content-type"]
    frames = _parse_sse_events(resp.text)
    assert frames and frames[-1].get("done") is True
    assert frames[-1].get("error")

    hist = client.get("/api/assistant/history").json()["messages"]
    assert hist == []


def test_t2_f8_02b_chat_stream_unreachable_port_no_orphan_user_msg(client, offline_ollama):
    """[Target M2] Unreachable Ollama port emits SSE error without persisting an orphan user message."""
    assert client.delete("/api/assistant/history").status_code == 200
    resp = client.post(
        "/api/assistant/chat/stream",
        json={"model": "mock-gluco:latest", "message": "Messaggio offline"},
    )
    assert resp.status_code == 200
    frames = _parse_sse_events(resp.text)
    assert frames and frames[-1].get("done") is True
    assert frames[-1].get("error")

    hist = client.get("/api/assistant/history").json()["messages"]
    assert hist == []


def test_t2_f8_03_assistant_history_returns_latest_60_chronological(client, isolated_db_path):
    """[Target M2] GET /api/assistant/history returns the latest 60 messages in ascending chronological order."""
    now = datetime.now(timezone.utc).replace(microsecond=0)
    rows = [
        ((now + timedelta(seconds=i)).isoformat(), "user" if i % 2 else "assistant", "m", f"msg-{i:02d}")
        for i in range(1, 76)
    ]
    conn = sqlite3.connect(str(isolated_db_path))
    try:
        conn.execute("DELETE FROM chat_history")
        conn.executemany(
            "INSERT INTO chat_history (timestamp, role, model, content) VALUES (?, ?, ?, ?)",
            rows,
        )
        conn.commit()
    finally:
        conn.close()

    resp = client.get("/api/assistant/history")
    assert resp.status_code == 200
    msgs = resp.json()["messages"]
    assert len(msgs) == 60
    assert msgs[0]["content"] == "msg-16"
    assert msgs[-1]["content"] == "msg-75"


def test_t2_f8_04_doctor_recommendations_missing_patient_404_and_offline_fallback(client, offline_ollama):
    """[Target M2] /api/doctor/recommendations returns 404 for unknown patient_id and patient-specific offline fallback."""
    missing = client.post(
        "/api/doctor/recommendations",
        json={"model": "x", "patient_id": 999999},
    )
    assert missing.status_code == 404

    p5 = client.post(
        "/api/doctor/recommendations",
        json={"model": "x", "patient_id": 5, "save_note": False},
    )
    assert p5.status_code == 200
    data = p5.json()
    assert data.get("patient_id") == 5
    assert "Lorenzo De Luca" in data["recommendation"]


def test_t2_f8_05_doctor_notes_validation_and_patient_scoping(client):
    """[Target M1] POST /api/doctor/notes validates content min_length=2 and rejects nonexistent patient_id with 404."""
    assert client.post("/api/doctor/notes", json={"content": "x"}).status_code == 422
    assert (
        client.post(
            "/api/doctor/notes",
            json={"content": "Nota valida", "patient_id": 999999},
        ).status_code
        == 404
    )


def test_t2_f8_06_assistant_context_with_empty_readings_no_crash(client, isolated_db_path):
    """[Baseline] GET /api/assistant/context degrades gracefully when glucose_readings is empty."""
    conn = sqlite3.connect(str(isolated_db_path))
    try:
        conn.execute("DELETE FROM glucose_readings")
        conn.commit()
    finally:
        conn.close()

    resp = client.get("/api/assistant/context")
    assert resp.status_code == 200
    assert "=== TELEMETRIA METABOLICA IN TEMPO REALE ===" in resp.json()["context"]
