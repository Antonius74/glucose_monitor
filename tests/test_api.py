from fastapi.testclient import TestClient
from app.main import app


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
