from datetime import datetime, timedelta, timezone
import json
import sqlite3
import httpx
import pytest
from fastapi.testclient import TestClient
from sklearn.ensemble import HistGradientBoostingRegressor

import app.database as db_mod
import app.main as main_mod
import app.ollama_client as ollama_mod
from app.analytics import _fetch_latest_valid_row, compute_cohort_dashboard, detect_multimodal_anomalies
from app.main import app
from app.simulator import calculate_iob_cob, step_simulation

_REAL_ASYNC_CLIENT = httpx.AsyncClient


@pytest.fixture(autouse=True)
def isolated_test_db(tmp_path, monkeypatch):
    """Isolate every test to a fresh temporary SQLite DB so glucose_monitor.db is never mutated."""
    test_db = tmp_path / "test_glucose_monitor.db"
    monkeypatch.setattr(db_mod, "DB_PATH", test_db)
    yield test_db


def test_dashboard_and_seeding():
    with TestClient(app) as client:
        res = client.get("/api/dashboard?hours=24")
        assert res.status_code == 200
        data = res.json()
        assert data["latest_reading"] is not None
        assert len(data["readings"]) > 50
        assert data["latest_vital"] is not None
        assert data["sim_interval_seconds"] == 30


def test_ingest_simulated_and_manual():
    with TestClient(app) as client:
        r1 = client.post("/api/ingest")
        assert r1.status_code == 200
        assert r1.json()["status"] == "simulated"
        assert "trend_arrow" in r1.json()["reading"]

        r2 = client.post("/api/ingest", json={"glucose": 142.5, "source": "test_sensor"})
        assert r2.status_code == 200
        assert r2.json()["status"] == "ingested"
        assert r2.json()["reading"]["glucose"] == 142.5


def test_events_and_vitals():
    with TestClient(app) as client:
        ev = client.post(
            "/api/events",
            json={
                "event_type": "meal",
                "title": "Spuntino Test",
                "carbs": 25,
                "glycemic_index": "low",
            },
        )
        assert ev.status_code == 200
        assert ev.json()["status"] == "created"

        vit = client.post(
            "/api/vitals",
            json={
                "heart_rate": 74,
                "hrv": 55,
                "systolic_bp": 120,
                "diastolic_bp": 78,
                "spo2": 98.4,
                "body_temp": 36.6,
                "steps": 6200,
                "sleep_score": 85,
            },
        )
        assert vit.status_code == 200
        assert vit.json()["status"] == "created"


def test_analytics_and_ml_prediction():
    with TestClient(app) as client:
        an = client.get("/api/analytics?days=14")
        assert an.status_code == 200
        an_data = an.json()
        assert "gmi" in an_data
        assert "tir" in an_data
        assert len(an_data["agp"]) == 24
        assert "a1c_projection" in an_data

        pred = client.get("/api/predict?horizon=120")
        assert pred.status_code == 200
        p_data = pred.json()
        assert p_data["model_name"] == "HistGradientBoostingRegressor (scikit-learn)"
        assert len(p_data["points"]) >= 4
        for pt in p_data["points"]:
            assert pt["p10"] <= pt["predicted"] <= pt["p90"]


def test_assistant_context_builder():
    with TestClient(app) as client:
        ctx = client.get("/api/assistant/context")
        assert ctx.status_code == 200
        text = ctx.json()["context"]
        assert "TELEMETRIA METABOLICA IN TEMPO REALE" in text
        assert "Previsione ML" in text


def test_smart_devices_and_anomalies():
    with TestClient(app) as client:
        devs = client.get("/api/devices")
        assert devs.status_code == 200
        assert len(devs.json()["devices"]) >= 4

        sync = client.post(
            "/api/devices/sync",
            json={
                "provider": "garmin",
                "heart_rate": 95,
                "hrv": 21,
                "stress_level": 84,
                "sleep_hours": 4.9,
                "sleep_score": 50,
            },
        )
        assert sync.status_code == 200
        assert sync.json()["status"] == "synced"

        client.post("/api/ingest", json={"glucose": 220.0, "source": "test_cgm"})
        anoms = client.get("/api/anomalies")
        assert anoms.status_code == 200
        anom_list = anoms.json()["anomalies"]
        assert len(anom_list) >= 1

        ask = client.post(f"/api/anomalies/{anom_list[0]['id']}/ask-llm", json={"model": "gemma4:31b-cloud"})
        assert ask.status_code == 200
        assert "question" in ask.json()
        assert len(ask.json()["question"]) > 10


def test_doctor_backoffice_endocrinology():
    with TestClient(app) as client:
        ov = client.get("/api/doctor/overview?days=14")
        assert ov.status_code == 200
        rep = ov.json()["report"]
        kpis = rep["endocrinology_kpis"]
        for key in ("gri", "gri_zone", "titr_70_140", "modd", "conga_2h", "adrr", "bgri", "tdd", "sensor_active_pct"):
            assert key in kpis

        rec = client.post(
            "/api/doctor/recommendations",
            json={"model": "gemma4:31b-cloud", "days": 14, "save_note": True},
        )
        assert rec.status_code == 200
        assert len(rec.json()["recommendation"]) > 10

        note = client.post(
            "/api/doctor/notes",
            json={"author": "Dr. Rossi", "category": "terapia", "content": "Ridurre basale di 1U."},
        )
        assert note.status_code == 200
        assert note.json()["status"] == "created"

        coh_inst = client.get("/api/doctor/cohort?scope=institute&days=14")
        assert coh_inst.status_code == 200
        inst_data = coh_inst.json()
        assert inst_data["summary"]["total_patients"] >= 8
        assert len(inst_data["alerts"]) >= 1

        coh_my = client.get("/api/doctor/cohort?scope=my_patients&days=14")
        assert coh_my.status_code == 200
        my_data = coh_my.json()
        assert my_data["summary"]["total_patients"] < inst_data["summary"]["total_patients"]


def test_medico_portal_and_patient_record_crud():
    with TestClient(app) as client:
        page = client.get("/medico")
        assert page.status_code == 200
        assert "GlucoPulse" in page.text

        rec = client.get("/api/doctor/patients/1")
        assert rec.status_code == 200
        rdata = rec.json()
        assert "patient" in rdata
        assert len(rdata["labs"]) >= 1
        assert len(rdata["medications"]) >= 1
        assert len(rdata["decision_support"]["options"]) >= 1
        assert len(rdata["decision_support"]["modal_agp"]) == 24

        upd = client.patch(
            "/api/doctor/patients/1",
            json={"clinical_notes": "Controllo ottimo, continuare schema attuale.", "basal_units": 17.5},
        )
        assert upd.status_code == 200
        assert upd.json()["patient"]["basal_units"] == 17.5

        lab = client.post(
            "/api/doctor/patients/1/labs",
            json={"test_date": "2026-11-20", "test_name": "Peptide C", "value": "0.4", "unit": "ng/mL"},
        )
        assert lab.status_code == 200
        lab_id = lab.json()["id"]
        assert client.delete(f"/api/doctor/labs/{lab_id}").status_code == 200

        med = client.post(
            "/api/doctor/patients/1/medications",
            json={"name": "Metformina", "category": "orale", "dosage": "500 mg", "schedule": "Cena"},
        )
        assert med.status_code == 200
        med_id = med.json()["id"]
        assert client.patch(f"/api/doctor/medications/{med_id}", json={"dosage": "850 mg"}).status_code == 200
        assert client.delete(f"/api/doctor/medications/{med_id}").status_code == 200


def test_nightscout_entries_ingest():
    with TestClient(app) as client:
        res = client.post(
            "/api/v1/entries",
            json=[{"sgv": 138, "direction": "FortyFiveUp", "device": "xDrip-iOS"}],
        )
        assert res.status_code == 200
        assert res.json()["ingested"] == 1


def test_root_and_health_and_wal_and_migration(isolated_test_db):
    with TestClient(app) as client:
        home = client.get("/")
        assert home.status_code == 200
        assert "GlucoPulse" in home.text

        health = client.get("/api/health")
        assert health.status_code == 200
        h = health.json()
        assert h["status"] == "ok"
        assert h["sim_interval_seconds"] == 30
        assert 0 <= h["next_reading_in_seconds"] <= 30

    with db_mod.get_db() as conn:
        mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
        assert mode.lower() == "wal"
        cols = {r["name"] for r in conn.execute("PRAGMA table_info(doctor_notes)").fetchall()}
        assert "patient_id" in cols

    # Verify idempotent migration on a legacy doctor_notes table lacking patient_id
    legacy_db = isolated_test_db.parent / "legacy.db"
    raw = sqlite3.connect(str(legacy_db))
    raw.execute(
        "CREATE TABLE doctor_notes (id INTEGER PRIMARY KEY AUTOINCREMENT, timestamp TEXT NOT NULL, "
        "author TEXT NOT NULL, model TEXT DEFAULT '', category TEXT NOT NULL, content TEXT NOT NULL)"
    )
    raw.execute(
        "INSERT INTO doctor_notes (timestamp, author, category, content) VALUES ('2026-11-20T10:00:00+00:00', 'Dr. Legacy', 'terapia', 'Nota legacy')"
    )
    raw.commit()
    raw.close()

    orig = db_mod.DB_PATH
    try:
        db_mod.DB_PATH = legacy_db
        db_mod.init_db()
        with db_mod.get_db() as conn:
            cols = {r["name"] for r in conn.execute("PRAGMA table_info(doctor_notes)").fetchall()}
            assert "patient_id" in cols
            row = conn.execute("SELECT patient_id, content FROM doctor_notes WHERE author = 'Dr. Legacy'").fetchone()
            assert row["patient_id"] is None
            assert row["content"] == "Nota legacy"
    finally:
        db_mod.DB_PATH = orig


def test_profile_update_and_target_validation():
    with TestClient(app) as client:
        assert client.patch("/api/profile", json={}).status_code == 400
        assert client.patch("/api/profile", json={"target_low": 120, "target_high": 120}).status_code == 422

        ok = client.patch("/api/profile", json={"target_high": 120, "basal_units": 19.0})
        assert ok.status_code == 200
        assert ok.json()["profile"]["target_high"] == 120
        assert ok.json()["profile"]["basal_units"] == 19.0

        # Partial update violating stored target_high=120
        assert client.patch("/api/profile", json={"target_low": 120}).status_code == 422

        # Synced to live hospital patient
        rec = client.get("/api/doctor/patients/1")
        assert rec.status_code == 200
        assert rec.json()["patient"]["basal_units"] == 19.0


def test_nightscout_entries_validation_and_timestamps():
    with TestClient(app) as client:
        with db_mod.get_db() as conn:
            before_count = conn.execute("SELECT COUNT(*) FROM glucose_readings").fetchone()[0]

        # Valid dateString (Z and offset) & numeric epoch date (ms and s)
        r_z = client.post(
            "/api/v1/entries",
            json={"sgv": 144, "dateString": "2026-11-24T10:15:00Z", "direction": "Flat", "device": "Loop"},
        )
        assert r_z.status_code == 200
        assert r_z.json()["ingested"] == 1

        r_off = client.post(
            "/api/v1/entries",
            json={"sgv": 152, "dateString": "2026-11-24T12:15:00+02:00", "direction": "FortyFiveUp"},
        )
        assert r_off.status_code == 200

        r_ms = client.post(
            "/api/v1/entries",
            json={"sgv": 160, "date": 1732449600000, "device": None},
        )
        assert r_ms.status_code == 200

        r_sec = client.post(
            "/api/v1/entries",
            json={"sgv": 165, "date": 1732449660},
        )
        assert r_sec.status_code == 200

        with db_mod.get_db() as conn:
            rows = conn.execute(
                "SELECT timestamp, source FROM glucose_readings ORDER BY id DESC LIMIT 4"
            ).fetchall()
            tss = [r["timestamp"] for r in rows]
            assert all(ts.endswith("+00:00") for ts in tss)
            assert rows[1]["source"] == "nightscout_bridge"

            mid_count = conn.execute("SELECT COUNT(*) FROM glucose_readings").fetchone()[0]
            assert mid_count == before_count + 4

        # Invalid payloads must all return 422 and never poison SQLite
        bad_payloads = [
            [],
            "not-a-dict",
            [123],
            {"sgv": "abc"},
            {"sgv": True},
            {"sgv": False},
            {"sgv": 19.9},
            {"sgv": 600.1},
            {"direction": "Flat"},
            {"sgv": 120, "dateString": "not-a-date"},
            {"sgv": 120, "dateString": ""},
            {"sgv": 120, "date": True},
            {"sgv": 120, "date": -5},
            {"sgv": 120, "date": 1e18},
            {"sgv": 120, "direction": ["bad"]},
            [{"sgv": 125}, {"sgv": "invalid"}],  # atomic batch rejection
        ]
        for bp in bad_payloads:
            resp = client.post("/api/v1/entries", json=bp)
            assert resp.status_code == 422, f"Expected 422 for {bp!r}, got {resp.status_code}"

        with db_mod.get_db() as conn:
            after_count = conn.execute("SELECT COUNT(*) FROM glucose_readings").fetchone()[0]
            assert after_count == mid_count


def test_events_timestamp_normalization_and_validation():
    with TestClient(app) as client:
        r_naive = client.post(
            "/api/events",
            json={"event_type": "meal", "title": "Colazione", "carbs": 30, "timestamp": "2026-11-24T08:00:00"},
        )
        assert r_naive.status_code == 200
        assert r_naive.json()["timestamp"] == "2026-11-24T08:00:00+00:00"

        r_off = client.post(
            "/api/events",
            json={"event_type": "meal", "title": "Pranzo", "carbs": 50, "timestamp": "2026-11-24T14:30:00+02:00"},
        )
        assert r_off.status_code == 200
        assert r_off.json()["timestamp"] == "2026-11-24T12:30:00+00:00"

        r_bad = client.post(
            "/api/events",
            json={"event_type": "meal", "title": "Errore", "carbs": 10, "timestamp": "invalid-ts"},
        )
        assert r_bad.status_code == 422


def test_ingest_monotonic_and_bounded_rate():
    with TestClient(app) as client:
        # Rapid simulated ticks push latest timestamp ahead of wall clock
        s1 = client.post("/api/ingest")
        s2 = client.post("/api/ingest")
        assert s1.status_code == 200 and s2.status_code == 200
        t1 = datetime.fromisoformat(s1.json()["reading"]["timestamp"])
        t2 = datetime.fromisoformat(s2.json()["reading"]["timestamp"])
        assert t2 > t1

        # Manual ingest immediately after rapid simulation must still be strictly monotonic and rate-clamped
        m1 = client.post("/api/ingest", json={"glucose": 260.0, "source": "manual_test"})
        assert m1.status_code == 200
        m1_data = m1.json()["reading"]
        tm1 = datetime.fromisoformat(m1_data["timestamp"])
        assert tm1 > t2
        assert -4.5 <= m1_data["trend_rate"] <= 4.5

        # Health timer stays non-negative
        h = client.get("/api/health").json()
        assert 0 <= h["next_reading_in_seconds"] <= 30

        # Invalid glucose rejected with 422
        assert client.post("/api/ingest", json={"glucose": True}).status_code == 422
        assert client.post("/api/ingest", json={"glucose": 5}).status_code == 422


def test_sync_smart_device_explicit_zeros():
    with TestClient(app) as client:
        res = client.post(
            "/api/devices/sync",
            json={
                "provider": "garmin",
                "stress_level": 0,
                "sleep_score": 0,
                "steps": 0,
                "active_calories": 0,
                "sleep_hours": 0.0,
                "deep_sleep_min": 0,
                "workout_title": "Stretching",
                "workout_minutes": 0,
            },
        )
        assert res.status_code == 200
        tel = res.json()["telemetry"]
        assert tel["stress_level"] == 0
        assert tel["sleep_score"] == 0
        assert tel["steps"] == 0
        assert tel["active_calories"] == 0
        assert tel["sleep_hours"] == 0.0
        assert tel["deep_sleep_min"] == 0

        dash = client.get("/api/dashboard").json()
        lv = dash["latest_vital"]
        assert lv["stress_level"] == 0
        assert lv["sleep_score"] == 0
        assert lv["steps"] == 0
        assert lv["active_calories"] == 0
        assert lv["sleep_hours"] == 0.0
        assert lv["deep_sleep_min"] == 0


def test_simulator_vital_recovery_and_iob_utc_safety():
    with TestClient(app):
        # Insert mixed-offset & naive events and ensure calculate_iob_cob handles them safely
        now = datetime.now(timezone.utc).replace(microsecond=0)
        with db_mod.get_db() as conn:
            conn.execute(
                "INSERT INTO events (timestamp, event_type, title, carbs, glycemic_index) VALUES (?, 'meal', 'Offset Meal', 40, 'medium')",
                ((now - timedelta(minutes=30)).astimezone(timezone(timedelta(hours=2))).isoformat(),),
            )
            conn.execute(
                "INSERT INTO events (timestamp, event_type, title, insulin_units, insulin_type) VALUES (?, 'insulin', 'Naive Bolus', 4.0, 'rapid')",
                ((now - timedelta(minutes=45)).replace(tzinfo=None).isoformat(),),
            )
            # Seed a trapped extreme vital 10 minutes ago
            conn.execute(
                "INSERT INTO vitals (timestamp, heart_rate, hrv, systolic_bp, diastolic_bp, spo2, body_temp, steps, sleep_score, stress_level, sleep_hours, deep_sleep_min, active_calories, resting_hr, device_source) "
                "VALUES (?, 95, 22, 130, 85, 98.0, 36.6, 5000, 50, 84, 4.9, 55, 450, 72, 'garmin')",
                ((now - timedelta(minutes=10)).isoformat(),),
            )
            conn.commit()
            iob, cob, _, _, _ = calculate_iob_cob(conn, now)
            assert iob > 0
            assert cob > 0

        # Advance simulation across multiple 5-minute vital ticks
        for _ in range(35):
            step_simulation(force=True)

        with db_mod.get_db() as conn:
            latest_v = conn.execute("SELECT * FROM vitals ORDER BY timestamp DESC, id DESC LIMIT 1").fetchone()
            assert latest_v["sleep_hours"] > 5.3
            assert latest_v["sleep_score"] > 55
            assert latest_v["stress_level"] < 75


def test_404_checks_anomalies_labs_meds_patients():
    with TestClient(app) as client:
        assert client.post("/api/anomalies/999999/ack", json={"user_feedback": "ok"}).status_code == 404
        assert client.post("/api/anomalies/999999/ask-llm", json={"model": "gemma4:31b-cloud"}).status_code == 404
        assert client.get("/api/doctor/patients/999999").status_code == 404
        assert client.patch("/api/doctor/patients/999999", json={"clinical_notes": "x"}).status_code == 404
        assert client.post(
            "/api/doctor/patients/999999/labs",
            json={"test_date": "2026-11-20", "test_name": "HbA1c", "value": "6.8", "unit": "%"},
        ).status_code == 404
        assert client.delete("/api/doctor/labs/999999").status_code == 404
        assert client.post(
            "/api/doctor/patients/999999/medications",
            json={"name": "Metformina", "dosage": "500 mg", "schedule": "Cena"},
        ).status_code == 404
        assert client.patch("/api/doctor/medications/999999", json={"dosage": "850 mg"}).status_code == 404
        assert client.delete("/api/doctor/medications/999999").status_code == 404
        assert client.post(
            "/api/doctor/notes",
            json={"author": "Dr. Test", "category": "terapia", "content": "Nota orfana", "patient_id": 999999},
        ).status_code == 404


def test_doctor_patient_record_alerts_targets_notes_scoping_and_vital_sync():
    with TestClient(app) as client:
        # PATCH /api/doctor/patients/1 returns parsed alerts list and validates target range
        assert client.patch("/api/doctor/patients/1", json={"target_low": 120, "target_high": 120}).status_code == 422
        assert client.patch("/api/doctor/patients/1", json={"target_high": 120}).status_code == 200
        assert client.patch("/api/doctor/patients/1", json={"target_low": 120}).status_code == 422

        upd = client.patch("/api/doctor/patients/1", json={"target_high": 180, "clinical_notes": "Follow-up ok"})
        assert upd.status_code == 200
        assert isinstance(upd.json()["patient"]["alerts"], list)

        # Notes scoping: patient_id=2 only in patient 2, patient_id=1 and NULL in patient 1
        with db_mod.get_db() as conn:
            conn.execute(
                "INSERT INTO doctor_notes (patient_id, timestamp, author, category, content) "
                "VALUES (NULL, '2026-11-24T09:00:00+00:00', 'Dr. Legacy', 'terapia', 'Nota legacy globale')"
            )
            conn.commit()

        n1 = client.post("/api/doctor/notes", json={"patient_id": 1, "content": "Nota per paziente 1"})
        n2 = client.post("/api/doctor/notes", json={"patient_id": 2, "content": "Nota esclusiva paziente 2"})
        assert n1.status_code == 200 and n2.status_code == 200

        p1_notes = [n["content"] for n in client.get("/api/doctor/patients/1").json()["notes"]]
        p2_notes = [n["content"] for n in client.get("/api/doctor/patients/2").json()["notes"]]
        assert "Nota per paziente 1" in p1_notes
        assert "Nota legacy globale" in p1_notes
        assert "Nota esclusiva paziente 2" not in p1_notes
        assert "Nota esclusiva paziente 2" in p2_notes
        assert "Nota per paziente 1" not in p2_notes
        assert "Nota legacy globale" not in p2_notes

        # Live vital sync into cohort & patient record
        vit = client.post(
            "/api/vitals",
            json={
                "heart_rate": 89,
                "hrv": 33,
                "systolic_bp": 135,
                "diastolic_bp": 86,
                "spo2": 96.8,
                "body_temp": 36.7,
                "steps": 7100,
                "sleep_score": 78,
            },
        )
        assert vit.status_code == 200

        cohort = client.get("/api/doctor/cohort?scope=institute&days=14").json()
        live_p = next(p for p in cohort["patients"] if p["is_live_patient"] == 1)
        assert live_p["hr"] == 89
        assert live_p["hrv"] == 33
        assert live_p["bp_sys"] == 135
        assert live_p["bp_dia"] == 86
        assert live_p["spo2"] == 96.8

        p1 = client.get("/api/doctor/patients/1").json()["patient"]
        assert p1["hr"] == 89
        assert p1["hrv"] == 33
        assert p1["bp_sys"] == 135
        assert p1["bp_dia"] == 86
        assert p1["spo2"] == 96.8


def test_non_finite_json_floats_return_422():
    with TestClient(app, raise_server_exceptions=False) as client:
        endpoints = [
            ("/api/ingest", "post", lambda tok: f'{{"glucose": {tok}}}'),
            ("/api/events", "post", lambda tok: f'{{"event_type": "meal", "title": "NaN Test", "carbs": {tok}}}'),
            (
                "/api/vitals",
                "post",
                lambda tok: f'{{"heart_rate": 72, "hrv": 50, "systolic_bp": 120, "diastolic_bp": 80, "spo2": {tok}, "body_temp": 36.6}}',
            ),
            ("/api/devices/sync", "post", lambda tok: f'{{"provider": "apple_watch", "sleep_hours": {tok}}}'),
            ("/api/profile", "patch", lambda tok: f'{{"carb_ratio": {tok}}}'),
        ]
        for ep, method, body_fn in endpoints:
            for token in ("NaN", "Infinity", "-Infinity"):
                resp = getattr(client, method)(
                    ep,
                    content=body_fn(token),
                    headers={"Content-Type": "application/json"},
                )
                assert resp.status_code == 422, f"{method.upper()} {ep} ({token}) returned {resp.status_code}: {resp.text}"
                assert "detail" in resp.json()


def test_no_vital_timestamp_shadowing_after_rapid_simulated_ingest():
    with TestClient(app) as client:
        for _ in range(12):
            r = client.post("/api/ingest")
            assert r.status_code == 200

        # 1. Smart device sync immediately after rapid simulation must not be shadowed
        sync_res = client.post(
            "/api/devices/sync",
            json={"provider": "garmin", "heart_rate": 108, "stress_level": 88, "sleep_score": 45},
        )
        assert sync_res.status_code == 200
        assert sync_res.json()["telemetry"]["heart_rate"] == 108

        dash = client.get("/api/dashboard").json()
        assert dash["latest_vital"]["heart_rate"] == 108
        assert dash["latest_vital"]["stress_level"] == 88
        assert dash["latest_vital"]["sleep_score"] == 45

        p1 = client.get("/api/doctor/patients/1").json()["patient"]
        assert p1["hr"] == 108

        cohort = client.get("/api/doctor/cohort?scope=institute&days=14").json()
        live_p = next(p for p in cohort["patients"] if p["is_live_patient"] == 1)
        assert live_p["hr"] == 108

        # 2. Manual POST /api/vitals immediately after must also win cleanly
        vit_res = client.post(
            "/api/vitals",
            json={
                "heart_rate": 117,
                "hrv": 28,
                "systolic_bp": 138,
                "diastolic_bp": 88,
                "spo2": 96.4,
                "body_temp": 36.9,
                "steps": 5100,
                "sleep_score": 41,
            },
        )
        assert vit_res.status_code == 200

        dash2 = client.get("/api/dashboard").json()
        assert dash2["latest_vital"]["heart_rate"] == 117
        assert dash2["latest_vital"]["sleep_score"] == 41

        p1_2 = client.get("/api/doctor/patients/1").json()["patient"]
        assert p1_2["hr"] == 117
        assert p1_2["spo2"] == 96.4

        cohort2 = client.get("/api/doctor/cohort?scope=institute&days=14").json()
        live_p2 = next(p for p in cohort2["patients"] if p["is_live_patient"] == 1)
        assert live_p2["hr"] == 117
        assert live_p2["spo2"] == 96.4


def test_lowercase_z_iso_and_non_string_nightscout_device():
    with TestClient(app) as client:
        ns_res = client.post(
            "/api/v1/entries",
            json={"sgv": 132, "dateString": "2026-11-25T10:00:00z", "device": False},
        )
        assert ns_res.status_code == 200
        assert ns_res.json()["ingested"] == 1

        ev_res = client.post(
            "/api/events",
            json={"event_type": "meal", "title": "Lowercase Z Meal", "carbs": 20, "timestamp": "2026-11-25T10:00:00z"},
        )
        assert ev_res.status_code == 200
        assert ev_res.json()["timestamp"] == "2026-11-25T10:00:00+00:00"

        with db_mod.get_db() as conn:
            row = conn.execute(
                "SELECT timestamp, source FROM glucose_readings ORDER BY id DESC LIMIT 1"
            ).fetchone()
            assert row["timestamp"] == "2026-11-25T10:00:00+00:00"
            assert row["source"] == "nightscout_bridge"


def _install_mock_ollama(monkeypatch, handler):
    transport = httpx.MockTransport(handler)

    def _factory(*args, **kwargs):
        kwargs["transport"] = transport
        return _REAL_ASYNC_CLIENT(*args, **kwargs)

    monkeypatch.setattr(ollama_mod, "OLLAMA_BASE_URL", "http://mock-ollama.local:11434")
    monkeypatch.setattr(ollama_mod.httpx, "AsyncClient", _factory)


def test_predict_horizons_tiny_buckets_and_empty_db():
    with TestClient(app) as client:
        # Bounds validation
        assert client.get("/api/predict?horizon=14").status_code == 422
        assert client.get("/api/predict?horizon=181").status_code == 422

        for horizon, expected_steps in (
            (15, [15]),
            (120, [15, 30, 45, 60, 90, 120]),
            (180, [15, 30, 45, 60, 90, 120, 150, 180]),
        ):
            res = client.get(f"/api/predict?horizon={horizon}")
            assert res.status_code == 200
            data = res.json()
            assert data["model_name"] == "HistGradientBoostingRegressor (scikit-learn)"
            assert data["horizon_minutes"] == horizon
            assert [p["minutes_ahead"] for p in data["points"]] == expected_steps
            assert 0.0 <= data["hypo_risk_pct"] <= 100.0
            assert 0.0 <= data["hyper_risk_pct"] <= 100.0
            for pt in data["points"]:
                assert pt["p10"] <= pt["predicted"] <= pt["p90"]

        # Tiny DB (~44 five-minute buckets across 60 readings) at horizon=180 must not crash
        now = datetime.now(timezone.utc).replace(microsecond=0)
        with db_mod.get_db() as conn:
            conn.execute("DELETE FROM glucose_readings")
            rows = []
            # 44 buckets spaced 5m apart, with duplicate readings in first 16 buckets -> 60 rows, 44 buckets
            for idx in range(44):
                ts = (now - timedelta(minutes=5 * (43 - idx))).isoformat()
                rows.append((ts, 115.0 + (idx % 12), 0.2, "→", 0.5, 5.0, "tiny_test"))
                if idx < 16:
                    ts2 = (now - timedelta(minutes=5 * (43 - idx)) + timedelta(seconds=30)).isoformat()
                    rows.append((ts2, 116.0 + (idx % 12), 0.2, "→", 0.5, 5.0, "tiny_test"))
            conn.executemany(
                "INSERT INTO glucose_readings (timestamp, glucose, trend_rate, trend_arrow, iob, cob, source) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                rows,
            )
            conn.commit()

        tiny_res = client.get("/api/predict?horizon=180")
        assert tiny_res.status_code == 200
        tiny_data = tiny_res.json()
        assert tiny_data["model_name"] == "HistGradientBoostingRegressor (scikit-learn)"
        assert len(tiny_data["points"]) >= 1

        # Empty DB returns InsufficientData cleanly
        with db_mod.get_db() as conn:
            conn.execute("DELETE FROM glucose_readings")
            conn.commit()
        empty_res = client.get("/api/predict?horizon=120")
        assert empty_res.status_code == 200
        empty_data = empty_res.json()
        assert empty_data["model_name"] == "InsufficientData"
        assert empty_data["points"] == []


def test_predict_cache_hit_invalidation_and_db_path_isolation(tmp_path, monkeypatch):
    fit_calls = 0
    orig_fit = HistGradientBoostingRegressor.fit

    def counted_fit(self, X, y, sample_weight=None):
        nonlocal fit_calls
        fit_calls += 1
        return orig_fit(self, X, y, sample_weight=sample_weight)

    monkeypatch.setattr(HistGradientBoostingRegressor, "fit", counted_fit)
    monkeypatch.setattr(main_mod, "SIM_INTERVAL_SECONDS", 3600)

    with TestClient(app) as client:
        assert client.patch("/api/profile", json={"simulation_paused": True}).status_code == 200

        r1 = client.get("/api/predict?horizon=120")
        assert r1.status_code == 200
        first_fit_calls = fit_calls
        assert first_fit_calls > 0

        # Second identical call must hit cache (0 additional fit calls)
        r2 = client.get("/api/predict?horizon=120")
        assert r2.status_code == 200
        assert fit_calls == first_fit_calls
        assert r2.json() == r1.json()

        # Ingesting a new reading must invalidate cache
        ing = client.post("/api/ingest", json={"glucose": 250.0, "source": "cache_inval"})
        assert ing.status_code == 200
        r3 = client.get("/api/predict?horizon=120")
        assert r3.status_code == 200
        assert fit_calls > first_fit_calls
        assert r3.json()["anchor_glucose"] == 250.0

        # SQL UPDATE on the latest row must immediately invalidate cache
        fits_before_latest_upd = fit_calls
        with db_mod.get_db() as conn:
            latest_id = conn.execute("SELECT MAX(id) FROM glucose_readings").fetchone()[0]
            conn.execute("UPDATE glucose_readings SET glucose = 112.0 WHERE id = ?", (latest_id,))
            conn.commit()
        r_upd_latest = client.get("/api/predict?horizon=120")
        assert r_upd_latest.status_code == 200
        assert fit_calls > fits_before_latest_upd
        assert r_upd_latest.json()["anchor_glucose"] == 112.0

        # SQL UPDATE on historical rows (same count/max_id/latest_id/latest_ts) must also invalidate cache
        fits_before_hist_upd = fit_calls
        with db_mod.get_db() as conn:
            conn.execute(
                "UPDATE glucose_readings SET glucose = glucose + 45.0 WHERE id < ?",
                (latest_id - 5,),
            )
            conn.commit()
        r_upd_hist = client.get("/api/predict?horizon=120")
        assert r_upd_hist.status_code == 200
        assert fit_calls > fits_before_hist_upd
        assert r_upd_hist.json()["anchor_glucose"] == 112.0

        # SQL UPDATE on a historical row's timestamp (< max_ts) must invalidate cache
        with db_mod.get_db() as conn:
            hist_pair = conn.execute(
                "SELECT id, timestamp FROM glucose_readings WHERE id < ? ORDER BY id DESC LIMIT 2",
                (latest_id - 5,),
            ).fetchall()
            hist_id_a, hist_ts_a = hist_pair[0]["id"], hist_pair[0]["timestamp"]
            hist_id_b = hist_pair[1]["id"]
            shifted_ts = (datetime.fromisoformat(hist_ts_a) - timedelta(minutes=2)).isoformat()
            conn.execute("UPDATE glucose_readings SET timestamp = ? WHERE id = ?", (shifted_ts, hist_id_a))
            conn.commit()
        fits_before_ts_upd = fit_calls
        r_upd_ts = client.get("/api/predict?horizon=120")
        assert r_upd_ts.status_code == 200
        assert fit_calls > fits_before_ts_upd

        # Zero-sum SQL UPDATE on historical iob/cob (iob + 1.0, cob - 1.0) must invalidate cache
        fits_before_ic_upd = fit_calls
        with db_mod.get_db() as conn:
            conn.execute(
                "UPDATE glucose_readings SET iob = COALESCE(iob, 0.0) + 1.0, cob = COALESCE(cob, 0.0) - 1.0 WHERE id = ?",
                (hist_id_a,),
            )
            conn.commit()
        r_upd_ic = client.get("/api/predict?horizon=120")
        assert r_upd_ic.status_code == 200
        assert fit_calls > fits_before_ic_upd

        # Zero-sum SQL glucose swap (+50 / -50 across two historical rows) must invalidate cache
        fits_before_swap_upd = fit_calls
        with db_mod.get_db() as conn:
            conn.execute("UPDATE glucose_readings SET glucose = glucose + 50.0 WHERE id = ?", (hist_id_a,))
            conn.execute("UPDATE glucose_readings SET glucose = glucose - 50.0 WHERE id = ?", (hist_id_b,))
            conn.commit()
        r_upd_swap = client.get("/api/predict?horizon=120")
        assert r_upd_swap.status_code == 200
        assert fit_calls > fits_before_swap_upd

        # Non-canonical alias to the same DB_PATH (./test_glucose_monitor.db) must hit canonicalized cache
        fits_before_alias = fit_calls
        monkeypatch.setattr(db_mod, "DB_PATH", tmp_path / "." / "test_glucose_monitor.db")
        r_alias = client.get("/api/predict?horizon=120")
        assert r_alias.status_code == 200
        assert fit_calls == fits_before_alias

        # Switching DB_PATH to another DB must never leak cached predictions from DB 1
        second_db = tmp_path / "second_isolated.db"
        monkeypatch.setattr(db_mod, "DB_PATH", second_db)
        db_mod.init_db()
        now = datetime.now(timezone.utc).replace(microsecond=0)
        with db_mod.get_db() as conn:
            for idx in range(70):
                ts = (now - timedelta(minutes=5 * (69 - idx))).isoformat()
                conn.execute(
                    "INSERT INTO glucose_readings (timestamp, glucose, trend_rate, trend_arrow, iob, cob, source) "
                    "VALUES (?, ?, 0.0, '→', 0.0, 0.0, 'db2')",
                    (ts, 92.0 + (idx % 5)),
                )
            conn.commit()

        before_db2_fits = fit_calls
        r_db2 = client.get("/api/predict?horizon=120")
        assert r_db2.status_code == 200
        assert fit_calls > before_db2_fits
        assert r_db2.json()["anchor_glucose"] != 250.0


def test_analytics_edge_cases_and_mixed_utc_timestamps():
    with TestClient(app) as client:
        assert client.get("/api/analytics?days=0").status_code == 422
        assert client.get("/api/analytics?days=31").status_code == 422
        assert client.get("/api/analytics?days=1").status_code == 200
        assert client.get("/api/analytics?days=30").status_code == 200

        # Empty window -> clean {error}
        with db_mod.get_db() as conn:
            conn.execute("DELETE FROM glucose_readings")
            conn.commit()
        empty_res = client.get("/api/analytics?days=14")
        assert empty_res.status_code == 200
        assert empty_res.json() == {"error": "Nessun dato disponibile"}

        # Tiny sample count (2 readings) + mixed naive / lowercase z / +02:00 timestamps
        now = datetime.now(timezone.utc).replace(microsecond=0)
        with db_mod.get_db() as conn:
            conn.execute(
                "INSERT INTO glucose_readings (timestamp, glucose, trend_rate, trend_arrow, iob, cob, source) "
                "VALUES (?, 118.0, 0.0, '→', 0.0, 0.0, 'naive')",
                ((now - timedelta(hours=3)).replace(tzinfo=None).isoformat(),),
            )
            conn.execute(
                "INSERT INTO glucose_readings (timestamp, glucose, trend_rate, trend_arrow, iob, cob, source) "
                "VALUES (?, 142.0, 0.5, '→', 0.2, 10.0, 'z_lower')",
                ((now - timedelta(minutes=30)).isoformat().replace("+00:00", "z"),),
            )
            conn.execute(
                "INSERT INTO events (timestamp, event_type, title, carbs, glycemic_index) "
                "VALUES (?, 'meal', 'Offset Meal', 35, 'medium')",
                ((now - timedelta(minutes=60)).astimezone(timezone(timedelta(hours=2))).isoformat(),),
            )
            conn.commit()

        an_res = client.get("/api/analytics?days=14")
        assert an_res.status_code == 200
        an_data = an_res.json()
        assert an_data["readings_count"] == 2
        assert len(an_data["agp"]) == 24

        ov_res = client.get("/api/doctor/overview?days=14")
        assert ov_res.status_code == 200
        assert "report" in ov_res.json()

        coh_res = client.get("/api/doctor/cohort?scope=institute&days=14")
        assert coh_res.status_code == 200
        assert coh_res.json()["summary"]["total_patients"] >= 8


def test_ollama_models_offline_and_mocked_online(monkeypatch):
    monkeypatch.setattr(ollama_mod, "OLLAMA_BASE_URL", "http://127.0.0.1:1")
    with TestClient(app) as client:
        off = client.get("/api/ollama/models")
        assert off.status_code == 200
        off_data = off.json()
        assert off_data["available"] is False
        assert off_data["models"] == []
        assert off_data.get("error")

        async def handler(request: httpx.Request) -> httpx.Response:
            assert request.url.path == "/api/tags"
            return httpx.Response(
                200,
                json={
                    "models": [
                        {"name": "   ", "size": 512},  # whitespace-only name must be ignored
                        {"name": "llama3.2:latest", "size": 2048, "details": {"family": "llama"}},
                        {"modified_at": "2026-11-25T00:00:00Z"},  # malformed entry without name
                    ]
                },
            )

        _install_mock_ollama(monkeypatch, handler)
        on = client.get("/api/ollama/models")
        assert on.status_code == 200
        on_data = on.json()
        assert on_data["available"] is True
        assert [m["name"] for m in on_data["models"]] == ["llama3.2:latest"]


def test_assistant_history_latest_60_chronological_and_delete():
    with TestClient(app) as client:
        with db_mod.get_db() as conn:
            conn.execute("DELETE FROM chat_history")
            rows = [
                (f"2026-11-25T10:{i // 60:02d}:{i % 60:02d}+00:00", "user" if i % 2 == 0 else "assistant", "m", f"msg-{i:03d}")
                for i in range(1, 76)
            ]
            conn.executemany(
                "INSERT INTO chat_history (timestamp, role, model, content) VALUES (?, ?, ?, ?)",
                rows,
            )
            conn.commit()

        hist = client.get("/api/assistant/history")
        assert hist.status_code == 200
        msgs = hist.json()["messages"]
        assert len(msgs) == 60
        assert msgs[0]["content"] == "msg-016"
        assert msgs[-1]["content"] == "msg-075"
        ids = [m["id"] for m in msgs]
        assert ids == sorted(ids)

        deleted = client.delete("/api/assistant/history")
        assert deleted.status_code == 200
        assert deleted.json()["status"] == "cleared"
        assert client.get("/api/assistant/history").json()["messages"] == []


def _parse_sse_events(raw_text: str):
    events = []
    for line in raw_text.splitlines():
        if line.startswith("data: "):
            events.append(json.loads(line[6:].strip()))
    return events


def test_chat_streams_validation_offline_no_orphans_and_mocked_fallback(monkeypatch):
    with TestClient(app) as client:
        # 422 on empty / whitespace model or message across all M2 endpoints
        for endpoint in ("/api/assistant/chat/stream", "/api/doctor/chat/stream"):
            for bad_body in (
                {"model": "", "message": "ciao"},
                {"model": "   ", "message": "ciao"},
                {"model": "gemma4:31b-cloud", "message": ""},
                {"model": "gemma4:31b-cloud", "message": "  \t\n "},
            ):
                assert client.post(endpoint, json=bad_body).status_code == 422

        assert client.post("/api/doctor/recommendations", json={"model": ""}).status_code == 422
        assert client.post("/api/doctor/recommendations", json={"model": "   "}).status_code == 422
        assert client.post("/api/anomalies/1/ask-llm", json={"model": ""}).status_code == 422
        assert client.post("/api/anomalies/1/ask-llm", json={"model": "   "}).status_code == 422

        # Offline Ollama -> SSE error event (HTTP 200) and ZERO orphan user messages in chat_history
        monkeypatch.setattr(ollama_mod, "OLLAMA_BASE_URL", "http://127.0.0.1:1")
        client.delete("/api/assistant/history")

        r_off = client.post(
            "/api/assistant/chat/stream",
            json={"model": "gemma4:31b-cloud", "message": "Come va la glicemia?"},
        )
        assert r_off.status_code == 200
        assert r_off.headers["content-type"].startswith("text/event-stream")
        ev_off = _parse_sse_events(r_off.text)
        assert any("error" in e and e.get("done") is True for e in ev_off)
        assert client.get("/api/assistant/history").json()["messages"] == []

        r_doc_off = client.post(
            "/api/doctor/chat/stream",
            json={"model": "gemma4:31b-cloud", "message": "Sintesi coorte"},
        )
        assert r_doc_off.status_code == 200
        ev_doc_off = _parse_sse_events(r_doc_off.text)
        assert any("error" in e and e.get("done") is True for e in ev_doc_off)

        # NDJSON {"error": ...} chunk -> SSE error event and ZERO orphan user messages
        async def ndjson_err_handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/api/tags":
                return httpx.Response(200, json={"models": [{"name": "llama3.2:latest"}]})
            return httpx.Response(200, content=b'{"error": "model corrupted"}\n')

        _install_mock_ollama(monkeypatch, ndjson_err_handler)
        r_nderr = client.post(
            "/api/assistant/chat/stream",
            json={"model": "gemma4:31b-cloud", "message": "Test NDJSON errore"},
        )
        assert r_nderr.status_code == 200
        ev_nderr = _parse_sse_events(r_nderr.text)
        assert any(e.get("error") == "model corrupted" and e.get("done") is True for e in ev_nderr)
        assert client.get("/api/assistant/history").json()["messages"] == []

        # Mocked streaming success + model fallback (gemma4:31b-cloud missing -> llama3.2:latest)
        captured_models = []

        async def ok_stream_handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/api/tags":
                return httpx.Response(200, json={"models": [{"name": "llama3.2:latest"}]})
            if request.url.path == "/api/chat":
                body = json.loads(request.content.decode("utf-8"))
                captured_models.append(body["model"])
                ndjson = (
                    json.dumps({"message": {"content": "Ciao "}, "done": False}) + "\n"
                    + json.dumps({"message": {"content": "Antonio!"}, "done": True}) + "\n"
                ).encode("utf-8")
                return httpx.Response(200, content=ndjson)
            return httpx.Response(404)

        _install_mock_ollama(monkeypatch, ok_stream_handler)

        r_ok = client.post(
            "/api/assistant/chat/stream",
            json={"model": "gemma4:31b-cloud", "message": "Consiglio spuntino"},
        )
        assert r_ok.status_code == 200
        ev_ok = _parse_sse_events(r_ok.text)
        tokens = "".join(e.get("token", "") for e in ev_ok)
        assert tokens == "Ciao Antonio!"
        assert ev_ok[-1].get("done") is True

        saved_msgs = client.get("/api/assistant/history").json()["messages"]
        assert len(saved_msgs) == 2
        assert saved_msgs[0]["role"] == "user"
        assert saved_msgs[0]["content"] == "Consiglio spuntino"
        assert saved_msgs[1]["role"] == "assistant"
        assert saved_msgs[1]["content"] == "Ciao Antonio!"
        assert saved_msgs[0]["id"] < saved_msgs[1]["id"]

        r_doc_ok = client.post(
            "/api/doctor/chat/stream",
            json={"model": "gemma4:31b-cloud", "message": "Chi ha TBR alto?"},
        )
        assert r_doc_ok.status_code == 200
        ev_doc_ok = _parse_sse_events(r_doc_ok.text)
        assert "".join(e.get("token", "") for e in ev_doc_ok) == "Ciao Antonio!"
        assert captured_models == ["llama3.2:latest", "llama3.2:latest"]


def test_anomaly_ask_llm_offline_and_mocked_with_fallback(monkeypatch):
    with TestClient(app) as client:
        with db_mod.get_db() as conn:
            cur = conn.execute(
                "INSERT INTO anomalies (timestamp, anomaly_type, severity, title, metrics_summary, status) "
                "VALUES ('2026-11-25T09:00:00+00:00', 'unexplained_spike', 'danger', 'Picco Anomalo Test', '245 mg/dL senza COB', 'open')"
            )
            conn.commit()
            anom_id = cur.lastrowid

        # Offline fallback
        monkeypatch.setattr(ollama_mod, "OLLAMA_BASE_URL", "http://127.0.0.1:1")
        off_res = client.post(f"/api/anomalies/{anom_id}/ask-llm", json={"model": "gemma4:31b-cloud"})
        assert off_res.status_code == 200
        off_q = off_res.json()["question"]
        assert "Picco Anomalo Test" in off_q

        # Mocked online with model fallback
        seen_models = []

        async def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/api/tags":
                return httpx.Response(200, json={"models": [{"name": "llama3.2:latest"}]})
            body = json.loads(request.content.decode("utf-8"))
            seen_models.append(body["model"])
            return httpx.Response(200, json={"message": {"content": "Check-in AI personalizzato."}})

        _install_mock_ollama(monkeypatch, handler)
        on_res = client.post(f"/api/anomalies/{anom_id}/ask-llm", json={"model": "gemma4:31b-cloud"})
        assert on_res.status_code == 200
        assert on_res.json()["question"] == "Check-in AI personalizzato."
        assert seen_models == ["llama3.2:latest"]

        with db_mod.get_db() as conn:
            row = conn.execute("SELECT llm_question FROM anomalies WHERE id = ?", (anom_id,)).fetchone()
            assert row["llm_question"] == "Check-in AI personalizzato."


def test_doctor_recommendations_patient_scoped_offline_online_and_404(monkeypatch):
    monkeypatch.setattr(ollama_mod, "OLLAMA_BASE_URL", "http://127.0.0.1:1")
    with TestClient(app) as client:
        # 404 on invalid patient_id (no note persisted) & 422 on boolean patient_id
        assert client.post("/api/doctor/recommendations", json={"patient_id": 999999}).status_code == 404
        assert client.post("/api/doctor/recommendations", json={"patient_id": 0}).status_code == 404
        assert client.post("/api/doctor/recommendations", json={"patient_id": True}).status_code == 422
        assert client.post("/api/doctor/recommendations", json={"patient_id": False}).status_code == 422

        # Non-live patient #2 (Giulia Marchetti) with save_note=True
        r2 = client.post(
            "/api/doctor/recommendations",
            json={"model": "gemma4:31b-cloud", "patient_id": 2, "days": 14, "save_note": True},
        )
        assert r2.status_code == 200
        d2 = r2.json()
        assert d2["patient_id"] == 2
        assert "Giulia Marchetti" in d2["recommendation"]
        assert "58.2%" in d2["recommendation"]
        assert "Antonio Latela" not in d2["recommendation"]

        p2_notes = [n["content"] for n in client.get("/api/doctor/patients/2").json()["notes"]]
        p1_notes = [n["content"] for n in client.get("/api/doctor/patients/1").json()["notes"]]
        assert d2["recommendation"] in p2_notes
        assert d2["recommendation"] not in p1_notes

        # Non-live patient #3 (Roberto Ferri) with save_note=False
        with db_mod.get_db() as conn:
            before_notes = conn.execute("SELECT COUNT(*) FROM doctor_notes").fetchone()[0]
        r3 = client.post(
            "/api/doctor/recommendations",
            json={"model": "gemma4:31b-cloud", "patient_id": 3, "save_note": False},
        )
        assert r3.status_code == 200
        d3 = r3.json()
        assert d3["patient_id"] == 3
        assert "Roberto Ferri" in d3["recommendation"]
        assert "Tipo 2" in d3["recommendation"]
        assert "Antonio Latela" not in d3["recommendation"]
        with db_mod.get_db() as conn:
            after_notes = conn.execute("SELECT COUNT(*) FROM doctor_notes").fetchone()[0]
        assert after_notes == before_notes

        # Omitted patient_id defaults to live patient #1 (backward compatible)
        r_default = client.post(
            "/api/doctor/recommendations",
            json={"model": "gemma4:31b-cloud", "save_note": True},
        )
        assert r_default.status_code == 200
        assert r_default.json()["patient_id"] == 1
        assert "Antonio Latela" in r_default.json()["recommendation"]

        r1 = client.post(
            "/api/doctor/recommendations",
            json={"model": "gemma4:31b-cloud", "patient_id": 1, "save_note": False},
        )
        assert r1.status_code == 200
        assert r1.json()["patient_id"] == 1
        assert "Antonio Latela" in r1.json()["recommendation"]

        # Mocked online Ollama for patient_id=2: prompt isolation + model fallback
        captured_payloads = []

        async def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/api/tags":
                return httpx.Response(200, json={"models": [{"name": "llama3.2:latest"}]})
            body = json.loads(request.content.decode("utf-8"))
            captured_payloads.append(body)
            return httpx.Response(200, json={"message": {"content": "Consiglio clinico per Giulia Marchetti."}})

        _install_mock_ollama(monkeypatch, handler)
        r2_on = client.post(
            "/api/doctor/recommendations",
            json={"model": "gemma4:31b-cloud", "patient_id": 2, "save_note": False},
        )
        assert r2_on.status_code == 200
        assert r2_on.json()["recommendation"] == "Consiglio clinico per Giulia Marchetti."
        assert len(captured_payloads) == 1
        assert captured_payloads[0]["model"] == "llama3.2:latest"
        sys_prompt = captured_payloads[0]["messages"][0]["content"]
        assert "Giulia Marchetti" in sys_prompt
        assert "Antonio Latela" not in sys_prompt
        assert "TELEMETRIA METABOLICA IN TEMPO REALE" not in sys_prompt

        # Empty hospital_patients table returns clean 404 when patient_id is omitted
        with db_mod.get_db() as conn:
            conn.execute("DELETE FROM hospital_patients")
            conn.commit()
        assert client.post("/api/doctor/recommendations", json={"save_note": False}).status_code == 404


def test_latest_valid_row_resists_tz_inversion_and_corrupt_timestamps():
    with TestClient(app) as client:
        assert client.patch("/api/profile", json={"simulation_paused": True}).status_code == 200
        now = datetime.now(timezone.utc).replace(microsecond=0)

        with db_mod.get_db() as conn:
            conn.execute("DELETE FROM glucose_readings")
            conn.execute("DELETE FROM anomalies")
            conn.execute("DELETE FROM vitals")

            # Seed 80 normoglycemic UTC readings ending at `now` with 120.0 mg/dL
            for idx in range(80):
                ts = (now - timedelta(minutes=5 * (79 - idx))).isoformat()
                conn.execute(
                    "INSERT INTO glucose_readings (timestamp, glucose, trend_rate, trend_arrow, iob, cob, source) "
                    "VALUES (?, 120.0, 0.0, '→', 0.0, 0.0, 'utc_clean')",
                    (ts,),
                )

            # Earlier reading (now - 30m) stored in +05:00 so local clock string sorts AFTER `now`
            earlier_plus5 = (now - timedelta(minutes=30)).astimezone(timezone(timedelta(hours=5))).isoformat()
            conn.execute(
                "INSERT INTO glucose_readings (timestamp, glucose, trend_rate, trend_arrow, iob, cob, source) "
                "VALUES (?, 45.0, -2.5, '↓↓', 0.0, 0.0, 'tz_offset_trap')",
                (earlier_plus5,),
            )

            # Corrupt timestamp string that sorts lexicographically above ISO dates
            conn.execute(
                "INSERT INTO glucose_readings (timestamp, glucose, trend_rate, trend_arrow, iob, cob, source) "
                "VALUES ('zzz_corrupt_timestamp', 399.0, 3.0, '⇈', 0.0, 0.0, 'corrupt_trap')"
            )

            # Clean vital + corrupt vital that sorts lexicographically above ISO dates
            conn.execute(
                "INSERT INTO vitals (timestamp, heart_rate, hrv, systolic_bp, diastolic_bp, spo2, body_temp, steps, sleep_score, stress_level, sleep_hours, deep_sleep_min, active_calories, resting_hr, device_source) "
                "VALUES (?, 70, 52, 118, 76, 98.5, 36.6, 5000, 84, 24, 7.5, 95, 310, 58, 'apple_watch')",
                (now.isoformat(),),
            )
            conn.execute(
                "INSERT INTO vitals (timestamp, heart_rate, hrv, systolic_bp, diastolic_bp, spo2, body_temp, steps, sleep_score, stress_level, sleep_hours, deep_sleep_min, active_calories, resting_hr, device_source) "
                "VALUES ('not-a-valid-iso', 199, 10, 180, 110, 88.0, 39.5, 0, 20, 99, 2.0, 10, 0, 110, 'corrupt_vital')"
            )
            conn.commit()

        # 1. /api/predict must anchor on the true UTC-latest reading (120.0), not 399.0 or 45.0
        pred = client.get("/api/predict?horizon=120")
        assert pred.status_code == 200
        assert pred.json()["anchor_glucose"] == 120.0

        # 2. detect_multimodal_anomalies() must not raise false hypo_alert or spike from traps
        anomalies = detect_multimodal_anomalies()
        assert anomalies == []

        # 3. compute_cohort_dashboard() and GET /api/doctor/cohort must keep live patient current_glucose at 120.0
        cohort = compute_cohort_dashboard(scope="institute", days=14)
        live_p = next(p for p in cohort["patients"] if p["is_live_patient"] == 1)
        assert live_p["current_glucose"] == 120.0

        coh_http = client.get("/api/doctor/cohort?scope=institute&days=14")
        assert coh_http.status_code == 200
        live_p_http = next(p for p in coh_http.json()["patients"] if p["is_live_patient"] == 1)
        assert live_p_http["current_glucose"] == 120.0

        # 4. build_patient_context() must reflect 120.0 mg/dL and 70 bpm (not 399.0 or 199 bpm)
        ctx = ollama_mod.build_patient_context()
        assert "120.0 mg/dL" in ctx
        assert "399.0" not in ctx
        assert "199 bpm" not in ctx

        # 5. _fetch_latest_valid_row must reject invalid table names and invalid column strings
        with db_mod.get_db() as conn:
            for bad_table in ("user_profile", "glucose_readings; DROP TABLE vitals", ""):
                with pytest.raises(ValueError):
                    _fetch_latest_valid_row(conn, bad_table)
            for bad_cols in ("", "   ", "id, *", "glucose; DROP TABLE vitals", "COUNT(*)", "glucose, "):
                with pytest.raises(ValueError):
                    _fetch_latest_valid_row(conn, "glucose_readings", bad_cols)


def test_latest_valid_row_resists_hybrid_corrupt_and_offset_saturation():
    with TestClient(app) as client:
        assert client.patch("/api/profile", json={"simulation_paused": True}).status_code == 200
        now = datetime.now(timezone.utc).replace(microsecond=0)

        with db_mod.get_db() as conn:
            conn.execute("DELETE FROM glucose_readings")
            conn.execute("DELETE FROM anomalies")
            conn.execute("DELETE FROM vitals")

            # 79 clean baseline UTC readings ending at now - 5m
            for idx in range(79):
                ts = (now - timedelta(minutes=5 * (79 - idx))).isoformat()
                conn.execute(
                    "INSERT INTO glucose_readings (timestamp, glucose, trend_rate, trend_arrow, iob, cob, source) "
                    "VALUES (?, 120.0, 0.0, '→', 0.0, 0.0, 'utc_clean')",
                    (ts,),
                )

            # Hybrid saturation attack:
            # 199 "zzz_corrupt" rows + 1 stale +05:00 row (45.0) + true UTC-latest z row (135.0) + 205 "0000-bad" rows
            for _ in range(199):
                conn.execute(
                    "INSERT INTO glucose_readings (timestamp, glucose, trend_rate, trend_arrow, iob, cob, source) "
                    "VALUES ('zzz_corrupt', 399.0, 3.0, '⇈', 0.0, 0.0, 'corrupt_hi')"
                )
            stale_plus5 = (now - timedelta(minutes=240)).astimezone(timezone(timedelta(hours=5))).isoformat()
            conn.execute(
                "INSERT INTO glucose_readings (timestamp, glucose, trend_rate, trend_arrow, iob, cob, source) "
                "VALUES (?, 45.0, -2.5, '↓↓', 0.0, 0.0, 'stale_plus5')",
                (stale_plus5,),
            )
            true_latest_z = now.isoformat().replace("+00:00", "z")
            conn.execute(
                "INSERT INTO glucose_readings (timestamp, glucose, trend_rate, trend_arrow, iob, cob, source) "
                "VALUES (?, 135.0, 0.0, '→', 0.0, 0.0, 'true_latest_z')",
                (true_latest_z,),
            )
            for _ in range(205):
                conn.execute(
                    "INSERT INTO glucose_readings (timestamp, glucose, trend_rate, trend_arrow, iob, cob, source) "
                    "VALUES ('0000-bad', 299.0, 2.5, '↑', 0.0, 0.0, 'corrupt_lo')"
                )

            # Same hybrid saturation pattern for vitals (true latest heart_rate=64 vs traps 199/188)
            for _ in range(199):
                conn.execute(
                    "INSERT INTO vitals (timestamp, heart_rate, hrv, systolic_bp, diastolic_bp, spo2, body_temp, steps, sleep_score, stress_level, sleep_hours, deep_sleep_min, active_calories, resting_hr, device_source) "
                    "VALUES ('zzz_corrupt', 188, 15, 160, 100, 91.0, 38.5, 0, 30, 95, 3.0, 20, 0, 95, 'corrupt_hi')"
                )
            conn.execute(
                "INSERT INTO vitals (timestamp, heart_rate, hrv, systolic_bp, diastolic_bp, spo2, body_temp, steps, sleep_score, stress_level, sleep_hours, deep_sleep_min, active_calories, resting_hr, device_source) "
                "VALUES (?, 199, 12, 175, 105, 89.0, 39.0, 0, 25, 99, 2.5, 15, 0, 105, 'stale_plus5')",
                (stale_plus5,),
            )
            conn.execute(
                "INSERT INTO vitals (timestamp, heart_rate, hrv, systolic_bp, diastolic_bp, spo2, body_temp, steps, sleep_score, stress_level, sleep_hours, deep_sleep_min, active_calories, resting_hr, device_source) "
                "VALUES (?, 64, 58, 116, 74, 98.8, 36.6, 6100, 86, 22, 7.6, 98, 340, 56, 'apple_watch')",
                (true_latest_z,),
            )
            for _ in range(205):
                conn.execute(
                    "INSERT INTO vitals (timestamp, heart_rate, hrv, systolic_bp, diastolic_bp, spo2, body_temp, steps, sleep_score, stress_level, sleep_hours, deep_sleep_min, active_calories, resting_hr, device_source) "
                    "VALUES ('0000-bad', 177, 18, 155, 98, 92.0, 38.1, 0, 35, 90, 3.5, 25, 0, 90, 'corrupt_lo')"
                )
            conn.commit()

            latest_g = _fetch_latest_valid_row(conn, "glucose_readings")
            latest_v = _fetch_latest_valid_row(conn, "vitals", "heart_rate, spo2")
            assert latest_g is not None and latest_g["glucose"] == 135.0
            assert latest_v is not None and latest_v["heart_rate"] == 64

        pred = client.get("/api/predict?horizon=120")
        assert pred.status_code == 200
        assert pred.json()["anchor_glucose"] == 135.0

        assert detect_multimodal_anomalies() == []

        cohort = compute_cohort_dashboard(scope="institute", days=14)
        live_p = next(p for p in cohort["patients"] if p["is_live_patient"] == 1)
        assert live_p["current_glucose"] == 135.0

        coh_http = client.get("/api/doctor/cohort?scope=institute&days=14")
        assert coh_http.status_code == 200
        live_p_http = next(p for p in coh_http.json()["patients"] if p["is_live_patient"] == 1)
        assert live_p_http["current_glucose"] == 135.0

        ctx = ollama_mod.build_patient_context()
        assert "Lettura CGM Attuale: 135.0 mg/dL" in ctx
        assert "FC 64 bpm" in ctx
        assert "Lettura CGM Attuale: 45.0 mg/dL" not in ctx
        assert "399.0" not in ctx
        assert "299.0" not in ctx
        assert "199 bpm" not in ctx
        assert "188 bpm" not in ctx
        assert "177 bpm" not in ctx


def test_nightscout_omitted_timestamp_monotonic_after_rapid_ingest():
    with TestClient(app) as client:
        assert client.patch("/api/profile", json={"simulation_paused": True}).status_code == 200

        r1 = client.post("/api/ingest", json={"glucose": 168.0, "source": "ios_manual"})
        r2 = client.post("/api/ingest", json={"glucose": 172.0, "source": "apple_healthkit"})
        assert r1.status_code == 200 and r2.status_code == 200
        t1 = datetime.fromisoformat(r1.json()["reading"]["timestamp"])
        t2 = datetime.fromisoformat(r2.json()["reading"]["timestamp"])
        assert t2 > t1

        # Omitted dateString/date immediately after rapid /api/ingest must advance monotonically past last_dt
        ns = client.post(
            "/api/v1/entries",
            json={"sgv": 179.0, "direction": "FortyFiveUp", "device": "xDrip_iOS_Bridge"},
        )
        assert ns.status_code == 200
        assert ns.json() == {"status": "ok", "ingested": 1}

        dash = client.get("/api/dashboard?hours=24")
        assert dash.status_code == 200
        latest = dash.json()["latest_reading"]
        assert latest["glucose"] == 179.0
        assert latest["trend_arrow"] == "↗"
        assert latest["source"] == "xDrip_iOS_Bridge"
        t_ns = datetime.fromisoformat(latest["timestamp"])
        assert t_ns > t2

        cohort = client.get("/api/doctor/cohort?scope=institute&days=14")
        assert cohort.status_code == 200
        live_p = next(p for p in cohort.json()["patients"] if p["is_live_patient"] == 1)
        assert live_p["current_glucose"] == 179.0
        assert live_p["trend_arrow"] == "↗"

        # Multi-entry omitted-timestamp batch must also advance monotonically across items
        ns_batch = client.post(
            "/api/v1/entries",
            json=[
                {"sgv": 181.0, "direction": "Flat", "device": "xDrip_batch_1"},
                {"sgv": 186.0, "direction": "SingleUp", "device": "xDrip_batch_2"},
            ],
        )
        assert ns_batch.status_code == 200
        assert ns_batch.json() == {"status": "ok", "ingested": 2}
        latest_after_batch = client.get("/api/dashboard?hours=24").json()["latest_reading"]
        assert latest_after_batch["glucose"] == 186.0
        assert latest_after_batch["trend_arrow"] == "↑"
        assert latest_after_batch["source"] == "xDrip_batch_2"
        t_batch = datetime.fromisoformat(latest_after_batch["timestamp"])
        assert t_batch > t_ns

        # Explicit dateString and epoch date must preserve their exact historical timestamps
        hist_iso = "2026-11-24T09:15:00Z"
        hist_epoch = 1732449600
        ns_hist = client.post(
            "/api/v1/entries",
            json=[
                {"sgv": 141.0, "dateString": hist_iso, "direction": "Flat", "device": "ns_hist_iso"},
                {"sgv": 143.0, "date": hist_epoch, "direction": "Flat", "device": "ns_hist_epoch"},
            ],
        )
        assert ns_hist.status_code == 200
        assert ns_hist.json() == {"status": "ok", "ingested": 2}

        with db_mod.get_db() as conn:
            row_iso = conn.execute(
                "SELECT timestamp FROM glucose_readings WHERE source = 'ns_hist_iso' ORDER BY id DESC LIMIT 1"
            ).fetchone()
            row_ep = conn.execute(
                "SELECT timestamp FROM glucose_readings WHERE source = 'ns_hist_epoch' ORDER BY id DESC LIMIT 1"
            ).fetchone()
            assert row_iso["timestamp"] == "2026-11-24T09:15:00+00:00"
            assert row_ep["timestamp"] == datetime.fromtimestamp(hist_epoch, tz=timezone.utc).isoformat()

        # Historical backfill must not displace the latest live reading
        latest_final = client.get("/api/dashboard?hours=24").json()["latest_reading"]
        assert latest_final["glucose"] == 186.0
        assert latest_final["source"] == "xDrip_batch_2"


def test_corrupt_timestamp_traps_do_not_break_ingest_dashboard_or_vitals():
    with TestClient(app) as client:
        assert client.patch("/api/profile", json={"simulation_paused": True}).status_code == 200

        # Push true latest valid reading and vital ahead of wall-clock now
        last_g_res = None
        for _ in range(15):
            last_g_res = client.post("/api/ingest")
            assert last_g_res.status_code == 200
        last_g_res = client.post("/api/ingest", json={"glucose": 152.0, "source": "valid_anchor"})
        assert last_g_res.status_code == 200
        true_latest_g_ts = datetime.fromisoformat(last_g_res.json()["reading"]["timestamp"])

        last_v_res = None
        for idx in range(5):
            last_v_res = client.post(
                "/api/vitals",
                json={
                    "heart_rate": 68 + idx,
                    "hrv": 54,
                    "systolic_bp": 118,
                    "diastolic_bp": 76,
                    "spo2": 98.4,
                    "body_temp": 36.5,
                    "steps": 4200 + idx * 100,
                    "sleep_score": 85,
                },
            )
            assert last_v_res.status_code == 200
        true_latest_v_ts = datetime.fromisoformat(last_v_res.json()["timestamp"])

        # Inject high-sorting corrupt timestamps into both glucose_readings and vitals
        with db_mod.get_db() as conn:
            conn.execute(
                "INSERT INTO glucose_readings (timestamp, glucose, trend_rate, trend_arrow, iob, cob, source) "
                "VALUES ('zzz_corrupt_timestamp', 399.0, 3.0, '⇈', 0.0, 0.0, 'corrupt_trap')"
            )
            conn.execute(
                "INSERT INTO vitals (timestamp, heart_rate, hrv, systolic_bp, diastolic_bp, spo2, body_temp, steps, sleep_score, stress_level, sleep_hours, deep_sleep_min, active_calories, resting_hr, device_source) "
                "VALUES ('zzz_corrupt_vital', 199, 10, 185, 115, 87.0, 39.8, 0, 15, 99, 2.0, 10, 0, 110, 'corrupt_vital')"
            )
            conn.commit()

        # 1. Dashboard must return true valid latest_reading & latest_vital and filter corrupt rows out of series
        dash = client.get("/api/dashboard?hours=24")
        assert dash.status_code == 200
        dj = dash.json()
        assert dj["latest_reading"]["source"] == "valid_anchor"
        assert dj["latest_reading"]["glucose"] == 152.0
        assert dj["latest_vital"]["heart_rate"] == 72
        assert all(r["source"] != "corrupt_trap" for r in dj["readings"])
        assert all(v.get("device_source") != "corrupt_vital" for v in dj["vitals_history"])

        # 2. Nightscout omitted-timestamp POST /api/v1/entries must advance strictly past true_latest_g_ts
        ns = client.post(
            "/api/v1/entries",
            json={"sgv": 177.0, "direction": "FortyFiveUp", "device": "after_corrupt_ns"},
        )
        assert ns.status_code == 200
        assert ns.json() == {"status": "ok", "ingested": 1}
        dash2 = client.get("/api/dashboard?hours=24").json()
        assert dash2["latest_reading"]["source"] == "after_corrupt_ns"
        t_ns = datetime.fromisoformat(dash2["latest_reading"]["timestamp"])
        assert t_ns > true_latest_g_ts

        # 3. Explicit POST /api/ingest must return 200 (never 422) and advance monotonically past t_ns
        ing = client.post("/api/ingest", json={"glucose": 165.0, "source": "after_corrupt_ingest"})
        assert ing.status_code == 200
        t_ing = datetime.fromisoformat(ing.json()["reading"]["timestamp"])
        assert t_ing > t_ns
        assert abs(ing.json()["reading"]["trend_rate"]) < 3.0  # computed vs 177.0, not 399.0

        # 4. Empty POST /api/ingest (step_simulation) must advance past t_ing and stay near 165.0 (not 399.0)
        sim = client.post("/api/ingest")
        assert sim.status_code == 200
        t_sim = datetime.fromisoformat(sim.json()["reading"]["timestamp"])
        assert t_sim > t_ing
        assert sim.json()["reading"]["glucose"] < 250.0

        # 5. POST /api/vitals & POST /api/devices/sync must advance monotonically past true_latest_v_ts
        v_post = client.post(
            "/api/vitals",
            json={
                "heart_rate": 74,
                "hrv": 51,
                "systolic_bp": 119,
                "diastolic_bp": 77,
                "spo2": 98.6,
                "body_temp": 36.6,
                "steps": 4800,
                "sleep_score": 83,
            },
        )
        assert v_post.status_code == 200
        t_vp = datetime.fromisoformat(v_post.json()["timestamp"])
        assert t_vp > true_latest_v_ts

        dev_sync = client.post(
            "/api/devices/sync",
            json={"provider": "apple_watch", "heart_rate": 79, "hrv": 47, "stress_level": 35},
        )
        assert dev_sync.status_code == 200
        t_ds = datetime.fromisoformat(dev_sync.json()["telemetry"]["timestamp"])
        assert t_ds > t_vp

        # Live patient record & cohort must reflect true vital (79 bpm), never corrupt 199 bpm
        pt1 = client.get("/api/doctor/patients/1?days=14")
        assert pt1.status_code == 200
        assert pt1.json()["patient"]["hr"] == 79
        assert pt1.json()["latest_vital"]["heart_rate"] == 79


def test_plus5_offset_older_row_does_not_break_monotonicity_or_dashboard():
    with TestClient(app) as client:
        assert client.patch("/api/profile", json={"simulation_paused": True}).status_code == 200

        # Push true latest valid reading & vital ahead of wall-clock now
        for _ in range(15):
            assert client.post("/api/ingest").status_code == 200
        g_res = client.post("/api/ingest", json={"glucose": 144.0, "source": "utc_ahead"})
        assert g_res.status_code == 200
        true_latest_g_ts = datetime.fromisoformat(g_res.json()["reading"]["timestamp"])

        v_res = None
        for idx in range(5):
            v_res = client.post(
                "/api/vitals",
                json={
                    "heart_rate": 66 + idx,
                    "hrv": 55,
                    "systolic_bp": 117,
                    "diastolic_bp": 75,
                    "spo2": 98.7,
                    "body_temp": 36.5,
                    "steps": 3900 + idx * 50,
                    "sleep_score": 86,
                },
            )
            assert v_res.status_code == 200
        true_latest_v_ts = datetime.fromisoformat(v_res.json()["timestamp"])

        # Insert older readings/vitals formatted in +05:00 so raw string sorts AFTER true_latest_ts
        older_g_plus5 = (true_latest_g_ts - timedelta(hours=3)).astimezone(timezone(timedelta(hours=5))).isoformat()
        older_v_plus5 = (true_latest_v_ts - timedelta(hours=3)).astimezone(timezone(timedelta(hours=5))).isoformat()
        assert older_g_plus5 > g_res.json()["reading"]["timestamp"]
        assert older_v_plus5 > v_res.json()["timestamp"]

        with db_mod.get_db() as conn:
            conn.execute(
                "INSERT INTO glucose_readings (timestamp, glucose, trend_rate, trend_arrow, iob, cob, source) "
                "VALUES (?, 48.0, -2.5, '↓↓', 0.0, 0.0, 'older_plus5')",
                (older_g_plus5,),
            )
            conn.execute(
                "INSERT INTO vitals (timestamp, heart_rate, hrv, systolic_bp, diastolic_bp, spo2, body_temp, steps, sleep_score, stress_level, sleep_hours, deep_sleep_min, active_calories, resting_hr, device_source) "
                "VALUES (?, 166, 18, 160, 98, 92.0, 38.2, 100, 40, 88, 4.0, 30, 50, 92, 'older_vital_plus5')",
                (older_v_plus5,),
            )
            conn.commit()

        # Dashboard must pick true UTC-latest reading & vital, and sort series chronologically in UTC
        dash = client.get("/api/dashboard?hours=24")
        assert dash.status_code == 200
        dj = dash.json()
        assert dj["latest_reading"]["source"] == "utc_ahead"
        assert dj["latest_reading"]["glucose"] == 144.0
        assert dj["latest_vital"]["heart_rate"] == 70
        series_dts = [datetime.fromisoformat(r["timestamp"]).astimezone(timezone.utc) for r in dj["readings"]]
        assert series_dts == sorted(series_dts)

        # Nightscout omitted-timestamp must advance strictly past true_latest_g_ts
        ns = client.post(
            "/api/v1/entries",
            json={"sgv": 175.0, "direction": "Flat", "device": "after_plus5_ns"},
        )
        assert ns.status_code == 200
        dash2 = client.get("/api/dashboard?hours=24").json()
        assert dash2["latest_reading"]["source"] == "after_plus5_ns"
        t_ns = datetime.fromisoformat(dash2["latest_reading"]["timestamp"])
        assert t_ns > true_latest_g_ts

        # Explicit & empty POST /api/ingest must advance strictly past t_ns
        ing = client.post("/api/ingest", json={"glucose": 158.0, "source": "after_plus5_ingest"})
        assert ing.status_code == 200
        t_ing = datetime.fromisoformat(ing.json()["reading"]["timestamp"])
        assert t_ing > t_ns

        sim = client.post("/api/ingest")
        assert sim.status_code == 200
        t_sim = datetime.fromisoformat(sim.json()["reading"]["timestamp"])
        assert t_sim > t_ing

        # POST /api/vitals & POST /api/devices/sync must advance monotonically past true_latest_v_ts
        vp = client.post(
            "/api/vitals",
            json={
                "heart_rate": 73,
                "hrv": 52,
                "systolic_bp": 118,
                "diastolic_bp": 76,
                "spo2": 98.5,
                "body_temp": 36.5,
                "steps": 4500,
                "sleep_score": 84,
            },
        )
        assert vp.status_code == 200
        t_vp = datetime.fromisoformat(vp.json()["timestamp"])
        assert t_vp > true_latest_v_ts

        ds = client.post(
            "/api/devices/sync",
            json={"provider": "garmin", "heart_rate": 75, "hrv": 49, "stress_level": 32},
        )
        assert ds.status_code == 200
        t_ds = datetime.fromisoformat(ds.json()["telemetry"]["timestamp"])
        assert t_ds > t_vp


def test_events_corrupt_and_plus5_offset_do_not_hijack_doctor_or_assistant_context():
    with TestClient(app) as client:
        assert client.patch("/api/profile", json={"simulation_paused": True}).status_code == 200
        now = datetime.now(timezone.utc).replace(microsecond=0)

        utc_newer_1 = (now + timedelta(minutes=5)).isoformat()
        utc_newer_2 = (now + timedelta(minutes=6)).isoformat()
        older_plus5 = (now - timedelta(hours=1)).astimezone(timezone(timedelta(hours=5))).isoformat()
        assert older_plus5 > utc_newer_2  # confirms raw lexicographical trap

        with db_mod.get_db() as conn:
            conn.execute("DELETE FROM events")
            conn.execute(
                "INSERT INTO events (timestamp, event_type, title, carbs, glycemic_index, insulin_units, insulin_type, duration_min, intensity, notes) "
                "VALUES (?, 'meal', 'Older Plus5 Event', 77.0, 'medium', 0.0, 'rapid', 0, 'moderate', '')",
                (older_plus5,),
            )
            conn.execute(
                "INSERT INTO events (timestamp, event_type, title, carbs, glycemic_index, insulin_units, insulin_type, duration_min, intensity, notes) "
                "VALUES (?, 'meal', 'Recent UTC Meal 1', 42.0, 'medium', 0.0, 'rapid', 0, 'moderate', '')",
                (utc_newer_1,),
            )
            conn.execute(
                "INSERT INTO events (timestamp, event_type, title, carbs, glycemic_index, insulin_units, insulin_type, duration_min, intensity, notes) "
                "VALUES (?, 'insulin', 'Recent UTC Insulin 2', 0.0, 'medium', 4.5, 'rapid', 0, 'moderate', '')",
                (utc_newer_2,),
            )
            for _ in range(20):
                conn.execute(
                    "INSERT INTO events (timestamp, event_type, title, carbs, glycemic_index, insulin_units, insulin_type, duration_min, intensity, notes) "
                    "VALUES ('zzz_corrupt_event', 'meal', 'Corrupt Event Trap', 999.0, 'high', 0.0, 'rapid', 0, 'moderate', '')"
                )
            conn.commit()

        # 1. GET /api/doctor/patients/1 must filter corrupt rows and order +05:00 strictly after newer UTC events
        pt1 = client.get("/api/doctor/patients/1?days=14")
        assert pt1.status_code == 200
        titles = [e["title"] for e in pt1.json()["recent_events"]]
        assert titles == ["Recent UTC Insulin 2", "Recent UTC Meal 1", "Older Plus5 Event"]
        assert "Corrupt Event Trap" not in titles
        assert all(e["timestamp"] != "zzz_corrupt_event" for e in pt1.json()["recent_events"])

        # 2. GET /api/assistant/context must filter corrupt rows and order Eventi recenti chronologically in UTC
        ctx_res = client.get("/api/assistant/context")
        assert ctx_res.status_code == 200
        ctx_text = ctx_res.json()["context"]
        events_line = next(line for line in ctx_text.splitlines() if line.startswith("Eventi recenti: "))
        assert "Corrupt Event Trap" not in events_line
        assert "zzz_corrupt" not in events_line
        pos_ins = events_line.index("Recent UTC Insulin 2")
        pos_meal = events_line.index("Recent UTC Meal 1")
        pos_plus5 = events_line.index("Older Plus5 Event")
        assert pos_ins < pos_meal < pos_plus5

        # 3. >15 and >8 valid newer UTC events must NOT be evicted by corrupt or older +05:00 rows
        with db_mod.get_db() as conn:
            for idx in range(1, 17):
                ev_ts = (now + timedelta(minutes=10 + idx)).isoformat()
                conn.execute(
                    "INSERT INTO events (timestamp, event_type, title, carbs, glycemic_index, insulin_units, insulin_type, duration_min, intensity, notes) "
                    "VALUES (?, 'meal', ?, 30.0, 'low', 0.0, 'rapid', 0, 'moderate', '')",
                    (ev_ts, f"Valid Newer Event {idx:02d}"),
                )
            conn.commit()

        pt1_full = client.get("/api/doctor/patients/1?days=14")
        assert pt1_full.status_code == 200
        full_events = pt1_full.json()["recent_events"]
        assert len(full_events) == 15
        expected_15 = [f"Valid Newer Event {idx:02d}" for idx in range(16, 1, -1)]
        assert [e["title"] for e in full_events] == expected_15
        assert "Older Plus5 Event" not in [e["title"] for e in full_events]
        assert "Corrupt Event Trap" not in [e["title"] for e in full_events]

        ctx_full = client.get("/api/assistant/context")
        assert ctx_full.status_code == 200
        events_line_full = next(
            line for line in ctx_full.json()["context"].splitlines() if line.startswith("Eventi recenti: ")
        )
        assert "Corrupt Event Trap" not in events_line_full
        assert "Older Plus5 Event" not in events_line_full
        assert "Valid Newer Event 08" not in events_line_full
        positions = [events_line_full.index(f"Valid Newer Event {idx:02d}") for idx in range(16, 8, -1)]
        assert positions == sorted(positions)




