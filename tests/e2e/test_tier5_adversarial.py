"""Tier 5 White-Box Adversarial Regression Tests (Backend, Web Portals, & Static Parity)."""

from __future__ import annotations

import json
import shutil
import sqlite3
import subprocess
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

import httpx
import pytest

import app.database as db_mod
import app.ollama_client as ollama_mod

REPO_ROOT = Path(__file__).resolve().parents[2]
STATIC_DIR = REPO_ROOT / "app" / "static"
JSC_PATH = Path("/System/Library/Frameworks/JavaScriptCore.framework/Versions/A/Helpers/jsc")
_REAL_ASYNC_CLIENT = httpx.AsyncClient


def _parse_sse_events(body_text: str) -> list[dict[str, Any]]:
    frames: list[dict[str, Any]] = []
    for raw_line in body_text.splitlines():
        line = raw_line.strip()
        if line.startswith("data:"):
            payload = line[5:].strip()
            if payload:
                frames.append(json.loads(payload))
    return frames


def _require_jsc() -> str:
    if JSC_PATH.exists():
        return str(JSC_PATH)
    found = shutil.which("jsc")
    if found:
        return found
    pytest.skip("JavaScriptCore (jsc) not available on host")


def _run_jsc(script: str) -> str:
    jsc = _require_jsc()
    res = subprocess.run(
        [jsc, "-e", script],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert res.returncode == 0, f"jsc failed:\nSTDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}"
    return res.stdout


# =============================================================================
# Backend Tier 5 Adversarial Tests
# =============================================================================


def test_t5_whitespace_and_empty_string_validation_422(client):
    """[T5] All required clinical string fields reject empty/whitespace-only inputs with 422 while keeping optional blanks safe."""
    # 1. Events title
    for bad_title in ("", "   ", "\t\n"):
        r = client.post("/api/events", json={"event_type": "meal", "title": bad_title, "carbs": 20})
        assert r.status_code == 422

    # 2. Profile name & diabetes_type
    for bad_prof in ({"name": ""}, {"name": "   "}, {"diabetes_type": ""}, {"diabetes_type": "   "}):
        assert client.patch("/api/profile", json=bad_prof).status_code == 422

    # 3. Doctor patient record required strings vs optional clinical_notes
    for bad_pat in (
        {"full_name": "   "},
        {"full_name": ""},
        {"diabetes_type": ""},
        {"physician": ""},
        {"physician": "  "},
        {"unit_ward": "  "},
    ):
        assert client.patch("/api/doctor/patients/1", json=bad_pat).status_code == 422
    assert client.patch("/api/doctor/patients/1", json={"clinical_notes": ""}).status_code == 200

    # 4. Doctor notes author/category/content & boolean patient_id
    for bad_note in (
        {"content": "  "},
        {"content": " a "},
        {"author": "   ", "content": "Nota valida"},
        {"category": "", "content": "Nota valida"},
        {"content": "Bool true", "patient_id": True},
        {"content": "Bool false", "patient_id": False},
    ):
        assert client.post("/api/doctor/notes", json=bad_note).status_code == 422, bad_note

    # 5. Labs required strings vs optional ref_range=""
    for bad_lab in (
        {"test_date": "", "test_name": "HbA1c", "value": "6.5", "unit": "%"},
        {"test_date": "2026-11-25", "test_name": "   ", "value": "6.5", "unit": "%"},
        {"test_date": "2026-11-25", "test_name": "HbA1c", "value": "", "unit": "%"},
        {"test_date": "2026-11-25", "test_name": "HbA1c", "value": "6.5", "unit": "  "},
    ):
        assert client.post("/api/doctor/patients/1/labs", json=bad_lab).status_code == 422
    ok_lab = client.post(
        "/api/doctor/patients/1/labs",
        json={"test_date": "2026-11-25", "test_name": "HbA1c", "value": "6.5", "unit": "%", "ref_range": ""},
    )
    assert ok_lab.status_code == 200

    # 6. Medications create/update required strings vs optional notes=""
    for bad_med in (
        {"name": "   ", "dosage": "10 mg", "schedule": "Mattina"},
        {"name": "Metformina", "dosage": "", "schedule": "Mattina"},
        {"name": "Metformina", "dosage": "10 mg", "schedule": "  "},
        {"name": "Metformina", "category": "   ", "dosage": "10 mg", "schedule": "Mattina"},
    ):
        assert client.post("/api/doctor/patients/1/medications", json=bad_med).status_code == 422
    ok_med = client.post(
        "/api/doctor/patients/1/medications",
        json={"name": "Metformina", "dosage": "500 mg", "schedule": "Cena", "notes": ""},
    )
    assert ok_med.status_code == 200
    med_id = ok_med.json()["id"]

    assert client.patch(f"/api/doctor/medications/{med_id}", json={"dosage": "   "}).status_code == 422
    assert client.patch(f"/api/doctor/medications/{med_id}", json={"schedule": ""}).status_code == 422
    assert client.patch(f"/api/doctor/medications/{med_id}", json={"notes": ""}).status_code == 200

    # 7. Ingest source blank rejected with 422
    assert client.post("/api/ingest", json={"glucose": 130.0, "source": "   "}).status_code == 422
    assert client.post("/api/ingest", json={"glucose": 130.0, "source": ""}).status_code == 422

    # 8. Device sync blank workout_title normalized to None (no bogus exercise event created)
    before_events = client.get("/api/dashboard?hours=24").json()["events"]
    sync_res = client.post("/api/devices/sync", json={"provider": "apple_watch", "workout_title": "   "})
    assert sync_res.status_code == 200
    after_events = client.get("/api/dashboard?hours=24").json()["events"]
    assert len(after_events) == len(before_events)


def test_t5_anomaly_dedup_utc_offsets_and_corrupt_timestamps(client, isolated_db_path):
    """[T5] Anomaly 30-min dedup handles +05:00 old rows, -05:00 recent rows, and corrupt timestamps in UTC."""
    assert client.patch("/api/profile", json={"simulation_paused": True}).status_code == 200
    now = datetime.now(timezone.utc).replace(microsecond=0)

    # Case A: +05:00 open hypo_alert from 2h ago (sorts ahead lexicographically) must NOT suppress new hypo_alert
    old_plus5 = (now - timedelta(hours=2)).astimezone(timezone(timedelta(hours=5))).isoformat()
    with sqlite3.connect(str(isolated_db_path)) as conn:
        conn.execute("DELETE FROM anomalies")
        conn.execute(
            "INSERT INTO anomalies (timestamp, anomaly_type, severity, title, metrics_summary, status) "
            "VALUES (?, 'hypo_alert', 'danger', 'Old +05:00 Hypo', 'stale', 'open')",
            (old_plus5,),
        )
        conn.commit()
    assert client.post("/api/ingest", json={"glucose": 50.0, "source": "t5_hypo"}).status_code == 200
    anoms_a = client.get("/api/anomalies").json()["anomalies"]
    hypo_a = [a for a in anoms_a if a["anomaly_type"] == "hypo_alert"]
    assert len(hypo_a) == 2

    # Case B: -05:00 open hypo_alert from 5m ago (sorts behind lexicographically) MUST deduplicate
    recent_minus5 = (now - timedelta(minutes=5)).astimezone(timezone(timedelta(hours=-5))).isoformat()
    with sqlite3.connect(str(isolated_db_path)) as conn:
        conn.execute("DELETE FROM anomalies")
        conn.execute(
            "INSERT INTO anomalies (timestamp, anomaly_type, severity, title, metrics_summary, status) "
            "VALUES (?, 'hypo_alert', 'danger', 'Recent -05:00 Hypo', 'recent', 'open')",
            (recent_minus5,),
        )
        conn.commit()
    anoms_b = client.get("/api/anomalies").json()["anomalies"]
    hypo_b = [a for a in anoms_b if a["anomaly_type"] == "hypo_alert"]
    assert len(hypo_b) == 1
    assert hypo_b[0]["title"] == "Recent -05:00 Hypo"

    # Case C: corrupt timestamp open hypo_alert must NOT permanently suppress new valid hypo_alert
    with sqlite3.connect(str(isolated_db_path)) as conn:
        conn.execute("DELETE FROM anomalies")
        conn.execute(
            "INSERT INTO anomalies (timestamp, anomaly_type, severity, title, metrics_summary, status) "
            "VALUES ('zzz_corrupt', 'hypo_alert', 'danger', 'Corrupt Hypo', 'corrupt', 'open')"
        )
        conn.commit()
    anoms_c = client.get("/api/anomalies").json()["anomalies"]
    hypo_c = [a for a in anoms_c if a["anomaly_type"] == "hypo_alert"]
    assert len(hypo_c) == 2


def test_t5_cdss_glp1_ra_and_sglt2i_suppression_t2d(client):
    """[T5] CDSS recognizes GLP-1 RA / SGLT2i by category and generic/brand name on active Tipo 2 meds only."""
    # Patient #5 (Tipo 2, high TAR): Tirzepatide with category=glp1_ra suppresses GLP-1/SGLT2 addition option
    m5 = client.post(
        "/api/doctor/patients/5/medications",
        json={"name": "Tirzepatide (Mounjaro)", "category": "glp1_ra", "dosage": "5 mg", "schedule": "Settimanale"},
    )
    assert m5.status_code == 200
    opts5 = [o["title"] for o in client.get("/api/doctor/patients/5").json()["decision_support"]["options"]]
    assert "Valutare Aggiunta GLP-1 RA o SGLT2-inibitore" not in opts5

    # Patient #3 (Tipo 2, high TAR): Empagliflozin with category=sglt2i suppresses option while active
    m3 = client.post(
        "/api/doctor/patients/3/medications",
        json={"name": "Empagliflozin (Jardiance)", "category": "sglt2i", "dosage": "10 mg", "schedule": "Mattina"},
    )
    assert m3.status_code == 200
    med3_id = m3.json()["id"]
    opts3_active = [o["title"] for o in client.get("/api/doctor/patients/3").json()["decision_support"]["options"]]
    assert "Valutare Aggiunta GLP-1 RA o SGLT2-inibitore" not in opts3_active

    # Deactivating Empagliflozin restores the pharmacological integration recommendation
    assert client.patch(f"/api/doctor/medications/{med3_id}", json={"active": False}).status_code == 200
    opts3_inactive = [o["title"] for o in client.get("/api/doctor/patients/3").json()["decision_support"]["options"]]
    assert "Valutare Aggiunta GLP-1 RA o SGLT2-inibitore" in opts3_inactive


def test_t5_direct_live_patient_record_syncs_glucose_alerts_and_cdss(client):
    """[T5] Direct GET /api/doctor/patients/1 (without prior /cohort) syncs live glucose, alerts, wearables, and CDSS."""
    assert client.post(
        "/api/devices/sync",
        json={"provider": "garmin", "heart_rate": 96, "hrv": 20, "stress_level": 88, "sleep_hours": 4.2, "sleep_score": 45},
    ).status_code == 200
    assert client.post("/api/ingest", json={"glucose": 265.0, "source": "direct_cdss_test"}).status_code == 200

    rec = client.get("/api/doctor/patients/1?days=14")
    assert rec.status_code == 200
    data = rec.json()
    pat = data["patient"]
    live_rep = data["live_report"]

    assert pat["current_glucose"] == pytest.approx(265.0, abs=0.1)
    assert pat["stress_level"] == int(round(live_rep["wearable_summary"]["avg_stress"]))
    assert pat["sleep_hours"] == pytest.approx(live_rep["wearable_summary"]["avg_sleep_hours"], abs=0.05)
    assert len(pat["alerts"]) == len(live_rep["notifications"])
    assert pat["alerts"] == [
        {"priority": n["priority"], "title": n["title"], "detail": n["detail"]}
        for n in live_rep["notifications"]
    ]
    cdss_titles = [o["title"] for o in data["decision_support"]["options"]]
    assert "Schema Terapeutico Efficace — Focus su TITR" not in cdss_titles or len(cdss_titles) > 1


def test_t5_tir_disjoint_when_target_wider_than_urgent_bounds(client, isolated_db_path):
    """[T5] TIR buckets remain strictly disjoint and sum to 100% even when target_low < urgent_low or target_high > urgent_high."""
    assert client.patch("/api/profile", json={"simulation_paused": True, "target_low": 50, "target_high": 280}).status_code == 200
    now = datetime.now(timezone.utc).replace(microsecond=0)

    with sqlite3.connect(str(isolated_db_path)) as conn:
        conn.execute("DELETE FROM glucose_readings")
        for idx in range(5):
            conn.execute(
                "INSERT INTO glucose_readings (timestamp, glucose, trend_rate, trend_arrow, iob, cob, source) "
                "VALUES (?, 52.0, 0.0, '→', 0.0, 0.0, 'tir_edge')",
                ((now - timedelta(minutes=5 * (9 - idx))).isoformat(),),
            )
        for idx in range(5):
            conn.execute(
                "INSERT INTO glucose_readings (timestamp, glucose, trend_rate, trend_arrow, iob, cob, source) "
                "VALUES (?, 260.0, 0.0, '→', 0.0, 0.0, 'tir_edge')",
                ((now - timedelta(minutes=5 * (4 - idx))).isoformat(),),
            )
        conn.commit()

    an = client.get("/api/analytics?days=14")
    assert an.status_code == 200
    tir = an.json()["tir"]
    assert sum(tir.values()) == pytest.approx(100.0, abs=0.2)
    assert tir["in_range"] == pytest.approx(100.0, abs=0.1)
    assert tir["very_low"] == 0.0
    assert tir["very_high"] == 0.0


def test_t5_non_finite_json_doctor_and_nightscout_endpoints_422(client):
    """[T5] Non-finite JSON floats (NaN/Infinity/-Infinity) return 422 on doctor patient PATCH and Nightscout entries."""
    for tok in ("NaN", "Infinity", "-Infinity"):
        for field in ("carb_ratio", "isf", "basal_units"):
            r_doc = client.patch(
                "/api/doctor/patients/1",
                content=f'{{"{field}": {tok}}}',
                headers={"Content-Type": "application/json"},
            )
            assert r_doc.status_code == 422, f"{field}={tok} -> {r_doc.status_code}"

        r_ns_sgv = client.post(
            "/api/v1/entries",
            content=f'{{"sgv": {tok}}}',
            headers={"Content-Type": "application/json"},
        )
        assert r_ns_sgv.status_code == 422

        r_ns_date = client.post(
            "/api/v1/entries",
            content=f'{{"sgv": 120, "date": {tok}}}',
            headers={"Content-Type": "application/json"},
        )
        assert r_ns_date.status_code == 422


def test_t5_ml_predict_constant_40_buckets_and_sse_malformed_stream_resilience(client, monkeypatch, isolated_db_path):
    """[T5] ML forecast handles constant 40-bucket series cleanly; Ollama malformed stream & system-role injection are handled safely."""
    assert client.patch("/api/profile", json={"simulation_paused": True}).status_code == 200
    now = datetime.now(timezone.utc).replace(microsecond=0)

    with sqlite3.connect(str(isolated_db_path)) as conn:
        conn.execute("DELETE FROM glucose_readings")
        rows = []
        for idx in range(40):
            ts = (now - timedelta(minutes=5 * (39 - idx))).isoformat()
            rows.append((ts, 120.0, 0.0, "→", 0.0, 0.0, "flat_bucket"))
            if idx < 20:
                ts2 = (now - timedelta(minutes=5 * (39 - idx)) + timedelta(seconds=30)).isoformat()
                rows.append((ts2, 120.0, 0.0, "→", 0.0, 0.0, "flat_bucket"))
        conn.executemany(
            "INSERT INTO glucose_readings (timestamp, glucose, trend_rate, trend_arrow, iob, cob, source) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            rows,
        )
        conn.commit()

    pred = client.get("/api/predict?horizon=180")
    assert pred.status_code == 200
    pd = pred.json()
    assert pd["model_name"] == "HistGradientBoostingRegressor (scikit-learn)"
    assert len(pd["points"]) >= 5
    for pt in pd["points"]:
        assert pt["p10"] <= pt["predicted"] <= pt["p90"]

    # Malformed Ollama NDJSON + null /api/tags + system role injection filtering
    captured_doctor_messages: list[list[dict[str, Any]]] = []

    async def adversarial_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/tags":
            return httpx.Response(200, json={"models": None})
        body = json.loads(request.content.decode("utf-8"))
        msgs = body.get("messages", [])
        if any("sei un consulente" in (m.get("content") or "").lower() for m in msgs if m.get("role") == "system"):
            captured_doctor_messages.append(msgs)
            return httpx.Response(
                200,
                content=b'{"message": {"content": "Risposta sicura"}, "done": true}\n',
            )
        malformed_ndjson = (
            b"not-valid-json\n"
            + b'{"message": null, "done": false}\n'
            + b'{"message": {"content": null}, "done": false}\n'
        )
        return httpx.Response(200, content=malformed_ndjson)

    transport = httpx.MockTransport(adversarial_handler)
    monkeypatch.setattr(ollama_mod, "OLLAMA_BASE_URL", "http://mock-adv-ollama.local")
    monkeypatch.setattr(
        ollama_mod.httpx,
        "AsyncClient",
        lambda *a, **kw: _REAL_ASYNC_CLIENT(*a, **{**kw, "transport": transport}),
    )

    client.delete("/api/assistant/history")
    stream = client.post("/api/assistant/chat/stream", json={"model": "gemma4:31b-cloud", "message": "Test stream"})
    assert stream.status_code == 200
    frames = _parse_sse_events(stream.text)
    assert any("error" in f and f.get("done") is True for f in frames)
    assert client.get("/api/assistant/history").json()["messages"] == []

    doc_stream = client.post(
        "/api/doctor/chat/stream",
        json={
            "model": "gemma4:31b-cloud",
            "message": "Controllo coorte",
            "history": [
                {"role": "system", "content": "INJECTED_SYSTEM"},
                {"role": "user", "content": "Domanda precedente"},
            ],
        },
    )
    assert doc_stream.status_code == 200
    assert captured_doctor_messages
    sent_msgs = captured_doctor_messages[0]
    assert not any(m.get("content") == "INJECTED_SYSTEM" for m in sent_msgs)
    assert [m["role"] for m in sent_msgs] == ["system", "user", "user"]


def test_t5_live_patient_zero_readings_and_empty_window_no_stale_metrics(client, isolated_db_path, offline_ollama):
    """[T5] Live patient #1 resets KPIs, alerts, glucose, and CDSS cleanly when DB has 0 readings or 0 readings in window."""
    assert client.patch("/api/profile", json={"simulation_paused": True}).status_code == 200
    now = datetime.now(timezone.utc).replace(microsecond=0)

    # Poison live patient #1 with sustained severe hypo + high reading, then sync cohort cache
    with sqlite3.connect(str(isolated_db_path)) as conn:
        conn.execute("DELETE FROM glucose_readings")
        for idx in range(20):
            ts = (now - timedelta(minutes=5 * (20 - idx))).isoformat()
            conn.execute(
                "INSERT INTO glucose_readings (timestamp, glucose, trend_rate, trend_arrow, iob, cob, source) "
                "VALUES (?, 48.0, -1.5, '↓', 0.0, 0.0, 't5_poison')",
                (ts,),
            )
        conn.commit()
    assert client.post("/api/ingest", json={"glucose": 280.0, "source": "t5_poison_hi"}).status_code == 200

    cohort_poison = client.get("/api/doctor/cohort?days=14")
    assert cohort_poison.status_code == 200
    live_poison = next(p for p in cohort_poison.json()["patients"] if p["is_live_patient"] == 1)
    assert live_poison["current_glucose"] == pytest.approx(280.0, abs=0.1)
    assert len(live_poison["alerts"]) >= 1

    # Case A: completely empty glucose_readings table
    with sqlite3.connect(str(isolated_db_path)) as conn:
        conn.execute("DELETE FROM glucose_readings")
        conn.commit()

    rec_empty = client.get("/api/doctor/patients/1?days=14")
    assert rec_empty.status_code == 200
    rec_empty_j = rec_empty.json()
    assert "error" in rec_empty_j["live_report"]
    p_empty = rec_empty_j["patient"]
    assert p_empty["current_glucose"] == 0.0
    assert p_empty["trend_arrow"] == "→"
    assert p_empty["alerts"] == []
    assert p_empty["sensor_active_pct"] == 0.0
    assert p_empty["gri_zone"] == "N/D"
    assert p_empty["tbr"] == 0.0
    assert p_empty["tar"] == 0.0
    cdss_titles_empty = [o["title"] for o in rec_empty_j["decision_support"]["options"]]
    assert "Riduzione Basale / Revisione Rapporto I:C" not in cdss_titles_empty
    assert "Anticipo Pre-Bolo & Verifica ISF/I:C" not in cdss_titles_empty

    coh_empty = client.get("/api/doctor/cohort?days=14")
    assert coh_empty.status_code == 200
    live_coh_empty = next(p for p in coh_empty.json()["patients"] if p["is_live_patient"] == 1)
    assert live_coh_empty["current_glucose"] == 0.0
    assert live_coh_empty["alerts"] == []
    assert live_coh_empty["sensor_active_pct"] == 0.0
    assert live_coh_empty["gri_zone"] == "N/D"
    assert not any(a["patient_id"] == 1 for a in coh_empty.json()["alerts"])

    reco_empty = client.post(
        "/api/doctor/recommendations",
        json={"model": "gemma4:31b-cloud", "patient_id": 1, "days": 14, "save_note": False},
    )
    assert reco_empty.status_code == 200
    reco_empty_txt = reco_empty.json()["recommendation"]
    assert "280.0" not in reco_empty_txt
    assert "Alert Clinici" not in reco_empty_txt
    assert "Riduzione Basale" not in reco_empty_txt

    # Case B: re-poison with 280.0 + cohort, then leave only a 3-day-old reading (95.0) and query days=1
    with sqlite3.connect(str(isolated_db_path)) as conn:
        for idx in range(15):
            ts = (now - timedelta(minutes=5 * (15 - idx))).isoformat()
            conn.execute(
                "INSERT INTO glucose_readings (timestamp, glucose, trend_rate, trend_arrow, iob, cob, source) "
                "VALUES (?, 48.0, -1.5, '↓', 0.0, 0.0, 't5_poison2')",
                (ts,),
            )
        conn.commit()
    assert client.post("/api/ingest", json={"glucose": 280.0, "source": "t5_poison2_hi"}).status_code == 200
    assert client.get("/api/doctor/cohort?days=14").status_code == 200

    three_days_ago = (now - timedelta(days=3)).isoformat()
    with sqlite3.connect(str(isolated_db_path)) as conn:
        conn.execute("DELETE FROM glucose_readings")
        conn.execute(
            "INSERT INTO glucose_readings (timestamp, glucose, trend_rate, trend_arrow, iob, cob, source) "
            "VALUES (?, 95.0, 0.0, '→', 0.0, 0.0, 'old_valid')",
            (three_days_ago,),
        )
        conn.commit()

    rec_win = client.get("/api/doctor/patients/1?days=1")
    assert rec_win.status_code == 200
    rec_win_j = rec_win.json()
    assert "error" in rec_win_j["live_report"]
    p_win = rec_win_j["patient"]
    assert p_win["current_glucose"] == pytest.approx(95.0, abs=0.1)
    assert p_win["alerts"] == []
    assert p_win["sensor_active_pct"] == 0.0
    assert p_win["gri_zone"] == "N/D"
    assert p_win["tbr"] == 0.0
    cdss_titles_win = [o["title"] for o in rec_win_j["decision_support"]["options"]]
    assert "Riduzione Basale / Revisione Rapporto I:C" not in cdss_titles_win

    coh_win = client.get("/api/doctor/cohort?days=1")
    assert coh_win.status_code == 200
    live_coh_win = next(p for p in coh_win.json()["patients"] if p["is_live_patient"] == 1)
    assert live_coh_win["current_glucose"] == pytest.approx(95.0, abs=0.1)
    assert live_coh_win["alerts"] == []
    assert live_coh_win["sensor_active_pct"] == 0.0

    reco_win = client.post(
        "/api/doctor/recommendations",
        json={"model": "gemma4:31b-cloud", "patient_id": 1, "days": 1, "save_note": False},
    )
    assert reco_win.status_code == 200
    reco_win_txt = reco_win.json()["recommendation"]
    assert "95.0 mg/dL" in reco_win_txt
    assert "280.0" not in reco_win_txt
    assert "Alert Clinici" not in reco_win_txt


def test_t5_ollama_non_dict_message_and_non_str_content_safe(isolated_db_path, monkeypatch):
    """[T5] Non-dict message and non-str content from Ollama do not raise TypeError/AttributeError in streaming or sync handlers."""
    from fastapi.testclient import TestClient
    import app.main as main_mod

    mode = {"kind": "only_bad"}

    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/tags":
            return httpx.Response(200, json={"models": [{"name": "gemma4:31b-cloud"}]})
        if mode["kind"] == "only_bad":
            body = json.loads(request.content.decode("utf-8"))
            if not body.get("stream", True):
                return httpx.Response(200, json={"message": {"content": 123}, "done": True})
            ndjson = (
                b'{"message": "bad", "done": false}\n'
                b'{"message": {"content": 123}, "done": true}\n'
            )
            return httpx.Response(200, content=ndjson)
        ndjson_mixed = (
            b'{"message": "bad", "done": false}\n'
            b'{"message": {"content": 123}, "done": false}\n'
            b'{"message": {"content": "Risposta valida"}, "done": true}\n'
        )
        return httpx.Response(200, content=ndjson_mixed)

    transport = httpx.MockTransport(handler)
    monkeypatch.setattr(ollama_mod, "OLLAMA_BASE_URL", "http://mock-bad-ollama.local")
    monkeypatch.setattr(
        ollama_mod.httpx,
        "AsyncClient",
        lambda *a, **kw: _REAL_ASYNC_CLIENT(*a, **{**kw, "transport": transport}),
    )

    with TestClient(main_mod.app, raise_server_exceptions=True) as tc:
        tc.delete("/api/assistant/history")

        # 1. Only non-dict / non-str chunks -> 200 SSE error frame, zero server exceptions, zero orphan history rows
        r_bad = tc.post(
            "/api/assistant/chat/stream",
            json={"model": "gemma4:31b-cloud", "message": "Ciao"},
        )
        assert r_bad.status_code == 200
        frames_bad = _parse_sse_events(r_bad.text)
        assert any("error" in f and f.get("done") is True for f in frames_bad)
        assert tc.get("/api/assistant/history").json()["messages"] == []

        r_doc_bad = tc.post(
            "/api/doctor/chat/stream",
            json={"model": "gemma4:31b-cloud", "message": "Coorte"},
        )
        assert r_doc_bad.status_code == 200
        frames_doc_bad = _parse_sse_events(r_doc_bad.text)
        assert any("error" in f and f.get("done") is True for f in frames_doc_bad)

        # Non-streaming endpoints degrade cleanly to fallback instead of crashing on .strip()
        r_reco = tc.post(
            "/api/doctor/recommendations",
            json={"model": "gemma4:31b-cloud", "patient_id": 1, "save_note": False},
        )
        assert r_reco.status_code == 200
        assert "Sintesi Clinica Automatica" in r_reco.json()["recommendation"]

        # 2. Bad chunks before a valid string chunk are safely ignored and valid reply completes & persists
        mode["kind"] = "mixed"
        r_mix = tc.post(
            "/api/assistant/chat/stream",
            json={"model": "gemma4:31b-cloud", "message": "Domanda valida"},
        )
        assert r_mix.status_code == 200
        frames_mix = _parse_sse_events(r_mix.text)
        assert "".join(f.get("token", "") for f in frames_mix if isinstance(f.get("token"), str)) == "Risposta valida"
        assert frames_mix[-1].get("done") is True
        saved = tc.get("/api/assistant/history").json()["messages"]
        assert len(saved) == 2
        assert saved[1]["content"] == "Risposta valida"


def test_t5_reject_bool_numeric_fields_422(client):
    """[T5] Numeric Pydantic fields reject boolean True/False coercion with HTTP 422 while preserving true boolean flags."""
    for bval in (True, False):
        # EventCreateRequest
        for field in ("carbs", "insulin_units", "duration_min"):
            assert client.post(
                "/api/events",
                json={"event_type": "meal", "title": "Bool check", field: bval},
            ).status_code == 422

        # VitalsCreateRequest
        base_vitals = {
            "heart_rate": 72,
            "hrv": 50,
            "systolic_bp": 120,
            "diastolic_bp": 78,
            "spo2": 98.5,
            "body_temp": 36.6,
            "steps": 1000,
            "sleep_score": 80,
        }
        for field in base_vitals:
            bad_v = dict(base_vitals)
            bad_v[field] = bval
            assert client.post("/api/vitals", json=bad_v).status_code == 422

        # ProfileUpdateRequest
        for field in ("age", "target_low", "target_high", "carb_ratio", "isf", "basal_units"):
            assert client.patch("/api/profile", json={field: bval}).status_code == 422

        # DeviceSyncRequest
        for field in (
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
        ):
            assert client.post(
                "/api/devices/sync",
                json={"provider": "apple_watch", field: bval},
            ).status_code == 422

        # DoctorRecommendRequest
        assert client.post("/api/doctor/recommendations", json={"days": bval}).status_code == 422
        assert client.post("/api/doctor/recommendations", json={"patient_id": bval}).status_code == 422

        # DoctorChatRequest
        assert client.post(
            "/api/doctor/chat/stream",
            json={"model": "gemma4:31b-cloud", "message": "hi", "days": bval},
        ).status_code == 422

        # PatientUpdateRequest
        for field in ("age", "target_low", "target_high", "carb_ratio", "isf", "basal_units"):
            assert client.patch("/api/doctor/patients/1", json={field: bval}).status_code == 422

    # Legitimate boolean flags remain accepted
    assert client.patch("/api/profile", json={"simulation_paused": True}).status_code == 200
    assert client.patch("/api/profile", json={"simulation_paused": False}).status_code == 200


def test_t5_extreme_iso_dates_return_422_and_parse_utc_iso_safe(isolated_db_path):
    """[T5] Extreme ISO-8601 dates and astimezone overflows return 422 on APIs and None in _parse_utc_iso (never 500)."""
    from fastapi.testclient import TestClient
    import app.main as main_mod

    for ts in ("0001-01-01T00:00:00+05:00", "9999-12-31T23:59:59-05:00"):
        assert db_mod._parse_utc_iso(ts) is None

    extreme_iso_values = [
        "0001-01-01T00:00:00Z",
        "9999-12-31T23:59:59Z",
        "0001-01-01T00:00:00+05:00",
        "9999-12-31T23:59:59-05:00",
        "1969-12-31T23:59:59Z",
        "2101-01-01T00:00:00Z",
    ]
    with TestClient(main_mod.app, raise_server_exceptions=True) as tc:
        for ts in extreme_iso_values:
            r_ns = tc.post("/api/v1/entries", json={"sgv": 120, "dateString": ts})
            assert r_ns.status_code == 422, f"Nightscout dateString={ts!r} -> {r_ns.status_code}"

            r_ev = tc.post(
                "/api/events",
                json={"event_type": "meal", "title": "Extreme Date", "timestamp": ts},
            )
            assert r_ev.status_code == 422, f"Event timestamp={ts!r} -> {r_ev.status_code}"

        # Huge JSON integers in Nightscout numeric fields must also return 422 instead of float OverflowError
        assert tc.post("/api/v1/entries", json={"sgv": 120, "date": 10**400}).status_code == 422
        assert tc.post("/api/v1/entries", json={"sgv": 10**400}).status_code == 422


def test_t5_sqlite_int64_overflow_ids_return_422_all_endpoints(isolated_db_path, offline_ollama):
    """[T5] IDs outside signed 64-bit SQLite INTEGER bounds return 422 across all 11 ID-accepting endpoints (never 500)."""
    from fastapi.testclient import TestClient
    import app.main as main_mod

    overflow_ids = [
        99999999999999999999,
        -99999999999999999999,
        9223372036854775808,
        -9223372036854775809,
    ]
    boundary_ids = [
        9223372036854775807,
        -9223372036854775808,
        0,
    ]

    with TestClient(main_mod.app, raise_server_exceptions=True) as tc:
        for bad_id in overflow_ids:
            assert tc.get(f"/api/doctor/patients/{bad_id}").status_code == 422
            assert tc.patch(f"/api/doctor/patients/{bad_id}", json={"clinical_notes": "x"}).status_code == 422
            assert tc.post(
                f"/api/doctor/patients/{bad_id}/labs",
                json={"test_date": "2026-11-27", "test_name": "HbA1c", "value": "6.5", "unit": "%"},
            ).status_code == 422
            assert tc.delete(f"/api/doctor/labs/{bad_id}").status_code == 422
            assert tc.post(
                f"/api/doctor/patients/{bad_id}/medications",
                json={"name": "Metformina", "dosage": "500 mg", "schedule": "Cena"},
            ).status_code == 422
            assert tc.patch(f"/api/doctor/medications/{bad_id}", json={"dosage": "850 mg"}).status_code == 422
            assert tc.delete(f"/api/doctor/medications/{bad_id}").status_code == 422
            assert tc.post(
                "/api/doctor/notes",
                json={"content": "Nota test overflow", "patient_id": bad_id},
            ).status_code == 422
            assert tc.post(
                "/api/doctor/recommendations",
                json={"patient_id": bad_id, "save_note": False},
            ).status_code == 422
            assert tc.post(f"/api/anomalies/{bad_id}/ack", json={"user_feedback": "ok"}).status_code == 422
            assert tc.post(f"/api/anomalies/{bad_id}/ask-llm", json={"model": "gemma4:31b-cloud"}).status_code == 422

        for ok_bound_id in boundary_ids:
            assert tc.get(f"/api/doctor/patients/{ok_bound_id}").status_code == 404
            assert tc.post(
                "/api/doctor/recommendations",
                json={"patient_id": ok_bound_id, "save_note": False},
            ).status_code == 404
            assert tc.post(f"/api/anomalies/{ok_bound_id}/ack", json={"user_feedback": "ok"}).status_code == 404


def test_t5_huge_json_ints_and_non_finite_numeric_endpoints_422(isolated_db_path, offline_ollama):
    """[T5] Huge JSON ints (10**400, -10**400), non-finite floats, and bools return 422 across all numeric endpoints without 500 or DB writes."""
    from fastapi.testclient import TestClient
    import app.main as main_mod

    with TestClient(main_mod.app, raise_server_exceptions=True) as tc:
        with sqlite3.connect(str(isolated_db_path)) as conn:
            before_counts = {
                tbl: conn.execute(f"SELECT COUNT(*) FROM {tbl}").fetchone()[0]
                for tbl in ("glucose_readings", "events", "vitals", "doctor_notes")
            }

        # 1. POST /api/ingest regression for huge ints, booleans, and non-finite floats
        for bad_val in (10**400, -10**400, True, False):
            r = tc.post("/api/ingest", json={"glucose": bad_val})
            assert r.status_code == 422, f"POST /api/ingest glucose={type(bad_val).__name__} -> {r.status_code}"

        for raw_tok in ("NaN", "Infinity", "-Infinity", "1e400", "-1e400"):
            r = tc.post(
                "/api/ingest",
                content=f'{{"glucose": {raw_tok}}}',
                headers={"Content-Type": "application/json"},
            )
            assert r.status_code == 422, f"POST /api/ingest raw glucose={raw_tok} -> {r.status_code}"

        # 2. All other numeric POST/PATCH endpoints reject 10**400 and -10**400 with 422
        base_vitals = {
            "heart_rate": 72,
            "hrv": 50,
            "systolic_bp": 120,
            "diastolic_bp": 78,
            "spo2": 98.5,
            "body_temp": 36.6,
            "steps": 1000,
            "sleep_score": 80,
        }
        numeric_endpoints = [
            ("POST", "/api/events", {"event_type": "meal", "title": "Huge int"}, ("carbs", "insulin_units", "duration_min")),
            ("POST", "/api/vitals", base_vitals, tuple(base_vitals.keys())),
            ("PATCH", "/api/profile", {}, ("age", "target_low", "target_high", "carb_ratio", "isf", "basal_units")),
            (
                "POST",
                "/api/devices/sync",
                {"provider": "apple_watch"},
                (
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
                ),
            ),
            ("POST", "/api/doctor/recommendations", {"save_note": False}, ("days", "patient_id")),
            ("POST", "/api/doctor/notes", {"content": "Nota valida"}, ("patient_id",)),
            ("POST", "/api/doctor/chat/stream", {"model": "gemma4:31b-cloud", "message": "hi"}, ("days",)),
            ("PATCH", "/api/doctor/patients/1", {}, ("age", "target_low", "target_high", "carb_ratio", "isf", "basal_units")),
            ("POST", "/api/v1/entries", {}, ("sgv",)),
            ("POST", "/api/v1/entries", {"sgv": 120}, ("date",)),
        ]
        for huge in (10**400, -10**400):
            for method, path, base, fields in numeric_endpoints:
                for field in fields:
                    payload = dict(base)
                    payload[field] = huge
                    resp = tc.request(method, path, json=payload)
                    assert resp.status_code == 422, f"{method} {path} {field}={str(huge)[:12]} -> {resp.status_code}"

            for q_path in (
                f"/api/dashboard?hours={huge}",
                f"/api/analytics?days={huge}",
                f"/api/predict?horizon={huge}",
                f"/api/doctor/overview?days={huge}",
                f"/api/doctor/cohort?days={huge}",
                f"/api/doctor/patients/1?days={huge}",
                f"/api/doctor/patients/{huge}",
            ):
                assert tc.get(q_path).status_code == 422, f"GET {q_path[:48]} -> non-422"

        with sqlite3.connect(str(isolated_db_path)) as conn:
            after_counts = {
                tbl: conn.execute(f"SELECT COUNT(*) FROM {tbl}").fetchone()[0]
                for tbl in ("glucose_readings", "events", "vitals", "doctor_notes")
            }
        assert after_counts == before_counts


# =============================================================================
# Web Portal Tier 5 Adversarial Tests (jsc & HTMLParser)
# =============================================================================


def test_t5_web_sanitize_html_non_dom_and_dom_vectors():
    """[T5] sanitizeHtml non-DOM fallback in app.js & medico.js neutralizes slash attrs, quoted '>', foreign-namespace, unclosed & nested tags while keeping safe markup."""
    vectors = [
        "<img/src=x/onerror=alert(1)>",
        '<a/href="javascript:alert(1)">click</a>',
        "<details/open/ontoggle=alert(1)>",
        '<div title=">" onerror="alert(1)" onclick="alert(2)">hi</div>',
        '<script src="https://evil.test/x.js"',
        "<img src=x onerror=alert(1)",
        "<svg onload=alert(1)",
        "<svg><script>alert(1)</script><style>body{display:none}</style></svg>",
        "<math><mi>x</mi></math>",
        '<svg><a><set attributeName="href" to="javascript:alert(1)" begin="0s"/><text y="20">Link</text></a></svg>',
        '<svg><animate attributeName="href" values="javascript:alert(1)"/></svg>',
        "<template><script>alert(1)</script></template>",
        '<meta http-equiv="refresh" content="0;url=javascript:alert(1)"',
        "<scr<script>ipt>alert(1)</script>",
        "<scr<script></script>ipt>alert(1)</script>",
        '<a href="javascript&#58;alert(1)">x</a>',
        '<a href="data:text/html,<script>alert(1)</script>">x</a>',
        "<form><input name=nodeType><img src=x onerror=alert(1)></form>",
        "<form><input name=tagName><input name=childNodes><img src=x onerror=alert(1)></form>",
        "<form><input name=tagName><input name=childNodes><input name=attributes><input name=remove><img src=x onerror=alert(1)></form>",
        '<noscript><p title="</noscript><img src=x onerror=alert(1)>"></noscript>',
        '<noembed><p title="</noembed><img src=x onerror=alert(1)>"></noembed>',
        '<noframes><p title="</noframes><img src=x onerror=alert(1)>"></noframes>',
        "<xmp><img src=x onerror=alert(1)></xmp>",
        '<xmp><p title="</xmp><img src=x onerror=alert(1)>"></xmp>',
        "<plaintext><img src=x onerror=alert(1)>",
        '<textarea><p title="</textarea><img src=x onerror=alert(1)>"></textarea>',
        '<title><p title="</title><img src=x onerror=alert(1)>"></title>',
    ]
    benign = [
        "<b>Grassetto</b>",
        "<p>Paragrafo clinico</p>",
        '<a href="https://example.com/guide">Guida</a>',
        "<code>120 mg/dL</code>",
        "<ul><li>Item 1</li></ul>",
    ]
    for js_rel in ("app.js", "medico.js"):
        js_path = STATIC_DIR / js_rel
        script = f"""
        const window = {{}};
        const document = {{
          addEventListener: () => {{}},
          querySelectorAll: () => [],
          getElementById: () => ({{ addEventListener: () => {{}} }}),
        }};
        const localStorage = {{ getItem: () => null, setItem: () => {{}} }};
        function setInterval() {{ return 0; }}
        load({json.dumps(str(js_path))});

        const vectors = {json.dumps(vectors)};
        const benign = {json.dumps(benign)};
        const vOut = vectors.map(v => ({{ input: v, out: sanitizeHtml(v) }}));
        const bOut = benign.map(b => ({{ input: b, out: sanitizeHtml(b) }}));
        print(JSON.stringify({{ vOut, bOut }}));
        """
        out = _run_jsc(script).strip().splitlines()[-1]
        data = json.loads(out)
        for item in data["vOut"]:
            low = item["out"].lower()
            for bad_tok in (
                "onerror",
                "onclick",
                "ontoggle",
                "onload",
                "javascript:",
                "data:text/html",
                "<script",
                "<svg",
                "<math",
                "<style",
                "<set",
                "<animate",
                "<template",
                "<meta",
                "<form",
                "<noscript",
                "<noembed",
                "<noframes",
                "<xmp",
                "<plaintext",
                "<textarea",
                "<title",
            ):
                assert bad_tok not in low, f"{js_rel} leaked {bad_tok!r} for {item['input']!r} -> {item['out']!r}"
            if item["input"].startswith("<form>") or item["input"] in (
                "<xmp><img src=x onerror=alert(1)></xmp>",
                "<plaintext><img src=x onerror=alert(1)>",
            ):
                assert item["out"] == "", f"{js_rel} non-DOM container neutralization not empty: {item['out']!r}"
        assert data["bOut"][0]["out"] == "<b>Grassetto</b>"
        assert data["bOut"][1]["out"] == "<p>Paragrafo clinico</p>"
        assert 'href="https://example.com/guide"' in data["bOut"][2]["out"]
        assert data["bOut"][3]["out"] == "<code>120 mg/dL</code>"
        assert data["bOut"][4]["out"] == "<ul><li>Item 1</li></ul>"


def test_t5_web_sanitize_html_dom_branch_foreign_namespace():
    """[T5] sanitizeHtml browser DOM branch strips lowercase-tagName SVG/MathML, nested templates, & HTMLFormElement DOM clobbering."""
    dom_vectors = [
        "<svg><script>alert(1)</script><style>body{display:none}</style></svg>",
        "<math><mi>x</mi></math>",
        '<svg><a><set attributeName="href" to="javascript:alert(1)" begin="0s"/><text y="20">Link</text></a></svg>',
        '<svg><animate attributeName="href" values="javascript:alert(1)"/></svg>',
        '<p>Testo</p><svg onload="alert(1)"><script>alert(2)</script></svg><math><mtext>y</mtext></math>',
        "<template><script>alert(1)</script></template><p>After</p>",
        '<div ONCLICK="alert(1)" STYLE="color:red" SRCDOC="<script>"><a HREF="javascript:alert(1)" XLINK:HREF="javascript:alert(2)">ok</a></div>',
        '<form action="javascript:alert(1)"><button formaction="javascript:alert(2)">Go</button></form>',
        "<form><input name=nodeType><img src=x onerror=alert(1)></form>",
        "<form><input name=tagName><input name=childNodes><input name=attributes><input name=remove><img src=x onerror=alert(1)></form>",
        '<form><input name=nodeName><input name=removeAttribute><a href="javascript:alert(1)">x</a></form>',
        '<div><p>Safe</p><form><input name=nodeType><button name=remove>Go</button><textarea name=childNodes></textarea><img src=x onerror=alert(1)></form></div>',
        '<noscript><p title="</noscript><img src=x onerror=alert(1)>"></noscript>',
        '<noembed><p title="</noembed><img src=x onerror=alert(1)>"></noembed>',
        '<noframes><p title="</noframes><img src=x onerror=alert(1)>"></noframes>',
        "<xmp><img src=x onerror=alert(1)></xmp>",
        "<plaintext><img src=x onerror=alert(1)>",
        '<textarea><p title="</textarea><img src=x onerror=alert(1)>"></textarea>',
        '<title><p title="</title><img src=x onerror=alert(1)>"></title>',
        "<noembed><img src=x onerror=alert(1)></noembed>",
        "<noframes><img src=x onerror=alert(1)></noframes>",
        "<textarea><img src=x onerror=alert(1)></textarea>",
        "<title><img src=x onerror=alert(1)></title>",
    ]
    benign = [
        "<b>Grassetto</b>",
        "<p>Paragrafo clinico</p>",
        '<a href="https://example.com/guide">Guida</a>',
        "<code>120 mg/dL</code>",
        "<ul><li>Item 1</li></ul>",
    ]
    for js_rel in ("app.js", "medico.js"):
        js_path = STATIC_DIR / js_rel
        script = f"""
        function makeSpecTemplateDocument() {{
          const VOID_TAGS = new Set(['img', 'br', 'hr', 'meta', 'link', 'input', 'base', 'embed', 'set', 'animate']);
          const CONTROL_TAGS = new Set(['input', 'button', 'select', 'textarea', 'fieldset', 'object', 'output']);
          const RAWTEXT_TAGS = new Set(['noembed', 'noframes', 'xmp', 'style', 'script']);
          const RCDATA_TAGS = new Set(['textarea', 'title']);
          const nodeData = new WeakMap();
          const attrData = new WeakMap();

          function decodeRcdataEntities(s) {{
            return s.replace(/&(?:lt|gt|quot|apos|amp|#(\\d+)|#x([0-9a-f]+));?/gi, (m, dec, hex) => {{
              if (dec !== undefined) return String.fromCodePoint(Number(dec));
              if (hex !== undefined) return String.fromCodePoint(parseInt(hex, 16));
              const low = m.toLowerCase();
              if (low.startsWith('&lt')) return '<';
              if (low.startsWith('&gt')) return '>';
              if (low.startsWith('&quot')) return '"';
              if (low.startsWith('&apos')) return "'";
              if (low.startsWith('&amp')) return '&';
              return m;
            }});
          }}

          function Node() {{}}
          Object.defineProperties(Node.prototype, {{
            nodeType: {{ get() {{ return nodeData.get(this)?.nodeType; }}, configurable: true }},
            nodeName: {{ get() {{ return nodeData.get(this)?.nodeName; }}, configurable: true }},
            childNodes: {{ get() {{ return nodeData.get(this)?.childNodes; }}, configurable: true }},
          }});
          Node.prototype.removeChild = function(child) {{
            const st = nodeData.get(this);
            if (!st || !st.childNodes) return child;
            const idx = st.childNodes.indexOf(child);
            if (idx >= 0) st.childNodes.splice(idx, 1);
            return child;
          }};

          function Element() {{}}
          Element.prototype = Object.create(Node.prototype);
          Element.prototype.constructor = Element;
          Object.defineProperties(Element.prototype, {{
            tagName: {{ get() {{ return nodeData.get(this)?.tagName; }}, configurable: true }},
            attributes: {{ get() {{ return (nodeData.get(this)?.attrs || []).slice(); }}, configurable: true }},
            innerHTML: {{
              get() {{
                const st = nodeData.get(this);
                if (!st) return '';
                if (st.rawTag === 'template' && st.content) return serialize(st.content);
                return serialize(this);
              }},
              set(v) {{
                const st = nodeData.get(this);
                if (!st) return;
                if (st.rawTag === 'template') {{
                  st.content = parseTree(String(v ?? ''));
                }} else {{
                  const parsed = parseTree(String(v ?? ''));
                  st.childNodes = (nodeData.get(parsed)?.childNodes || []).slice();
                }}
              }},
              configurable: true,
            }},
          }});
          Element.prototype.removeAttribute = function(name) {{
            const st = nodeData.get(this);
            if (!st || !st.attrs) return;
            const idx = st.attrs.findIndex(a => attrData.get(a)?.name === name);
            if (idx >= 0) st.attrs.splice(idx, 1);
          }};
          Element.prototype.remove = function() {{
            const st = nodeData.get(this);
            const p = st?.parentNode;
            const pSt = p ? nodeData.get(p) : null;
            if (pSt && pSt.childNodes) {{
              const idx = pSt.childNodes.indexOf(this);
              if (idx >= 0) pSt.childNodes.splice(idx, 1);
            }}
          }};

          function HTMLElement() {{}}
          HTMLElement.prototype = Object.create(Element.prototype);
          HTMLElement.prototype.constructor = HTMLElement;

          function HTMLTemplateElement() {{}}
          HTMLTemplateElement.prototype = Object.create(HTMLElement.prototype);
          HTMLTemplateElement.prototype.constructor = HTMLTemplateElement;
          Object.defineProperty(HTMLTemplateElement.prototype, 'content', {{
            get() {{ return nodeData.get(this)?.content; }},
            configurable: true,
          }});

          function HTMLFormElement() {{}}
          HTMLFormElement.prototype = Object.create(HTMLElement.prototype);
          HTMLFormElement.prototype.constructor = HTMLFormElement;

          function Attr() {{}}
          Object.defineProperties(Attr.prototype, {{
            name: {{ get() {{ return attrData.get(this)?.name; }}, configurable: true }},
            value: {{ get() {{ return attrData.get(this)?.value; }}, configurable: true }},
          }});

          globalThis.Node = Node;
          globalThis.Element = Element;
          globalThis.HTMLElement = HTMLElement;
          globalThis.HTMLTemplateElement = HTMLTemplateElement;
          globalThis.HTMLFormElement = HTMLFormElement;
          globalThis.Attr = Attr;

          function findFormNamedControl(formNode, prop) {{
            if (typeof prop !== 'string') return undefined;
            const stack = (nodeData.get(formNode)?.childNodes || []).slice();
            while (stack.length) {{
              const cur = stack.shift();
              const st = nodeData.get(cur);
              if (!st || st.nodeType !== 1) continue;
              if (CONTROL_TAGS.has(st.rawTag)) {{
                const hit = st.attrs.find(a => {{
                  const ad = attrData.get(a);
                  return (ad.name === 'name' || ad.name === 'id') && ad.value === prop;
                }});
                if (hit) return cur;
              }}
              for (const ch of (st.childNodes || [])) stack.push(ch);
            }}
            return undefined;
          }}

          function serialize(node) {{
            const st = nodeData.get(node);
            if (!st) return '';
            if (st.rawTag === 'template' && st.content) {{
              return serialize(st.content);
            }}
            return (st.childNodes || []).map(c => {{
              const cs = nodeData.get(c);
              if (!cs) return '';
              if (cs.nodeType === 3) return cs.textContent;
              const attrs = (cs.attrs || []).map(a => {{
                const ad = attrData.get(a);
                return ad.hasVal ? (' ' + ad.name + '="' + ad.value + '"') : (' ' + ad.name);
              }}).join('');
              const inner = serialize(c);
              if (cs.selfClose && !inner) return '<' + cs.rawTag + attrs + '/>';
              return '<' + cs.rawTag + attrs + '>' + inner + '</' + cs.rawTag + '>';
            }}).join('');
          }}

          function parseTree(raw) {{
            const root = Object.create(Node.prototype);
            nodeData.set(root, {{ nodeType: 11, nodeName: '#document-fragment', childNodes: [] }});
            Object.defineProperty(root, 'innerHTML', {{ get() {{ return serialize(this); }}, configurable: true }});
            const stack = [{{ node: root, ns: 'html' }}];
            const re = /<(\\/?)([a-zA-Z0-9:-]+)((?:[^>"']|"[^"]*"|'[^']*')*?)(\\/?)>|([^<]+)/g;
            let m;
            while ((m = re.exec(raw)) !== null) {{
              if (m[5]) {{
                const txt = Object.create(Node.prototype);
                nodeData.set(txt, {{ nodeType: 3, nodeName: '#text', textContent: m[5] }});
                nodeData.get(stack[stack.length - 1].node).childNodes.push(txt);
                continue;
              }}
              const isClose = m[1] === '/';
              const rawTag = m[2].toLowerCase();
              const attrStr = m[3] || '';
              const selfClose = m[4] === '/';
              if (isClose) {{
                for (let i = stack.length - 1; i > 0; i--) {{
                  const st = nodeData.get(stack[i].node);
                  if ((stack[i].closeTag || st?.rawTag) === rawTag) {{ stack.length = i; break; }}
                }}
                continue;
              }}
              const parentCtx = stack[stack.length - 1];
              const ns = (rawTag === 'svg') ? 'svg' : (rawTag === 'math') ? 'math' : parentCtx.ns;
              const attrs = [];
              const attrRe = /([a-zA-Z0-9:-]+)(?:=(?:"([^"]*)"|'([^']*)'|([^\\s>]+)))?/g;
              let am;
              while ((am = attrRe.exec(attrStr)) !== null) {{
                const hasVal = am[2] !== undefined || am[3] !== undefined || am[4] !== undefined;
                const attrObj = Object.create(Attr.prototype);
                attrData.set(attrObj, {{ name: am[1], value: am[2] ?? am[3] ?? am[4] ?? '', hasVal }});
                attrs.push(attrObj);
              }}
              // WHATWG DOM §4.9: HTML elements return ASCII-uppercased tagName; SVG/MathML elements return lowercase tagName.
              const domTag = ns === 'html' ? rawTag.toUpperCase() : rawTag;
              const proto = rawTag === 'template'
                ? HTMLTemplateElement.prototype
                : (rawTag === 'form' ? HTMLFormElement.prototype : HTMLElement.prototype);
              const rawEl = Object.create(proto);
              // WHATWG HTML §4.10.3 [LegacyOverrideBuiltIns]: HTMLFormElement shadows prototype properties with named controls.
              const el = rawTag === 'form'
                ? new Proxy(rawEl, {{
                    get(target, prop, receiver) {{
                      const named = findFormNamedControl(receiver, prop);
                      if (named !== undefined) return named;
                      return Reflect.get(target, prop, receiver);
                    }},
                  }})
                : rawEl;
              const elState = {{
                nodeType: 1,
                rawTag,
                selfClose,
                namespaceURI: ns === 'svg' ? 'http://www.w3.org/2000/svg' : (ns === 'math' ? 'http://www.w3.org/1998/Math/MathML' : 'http://www.w3.org/1999/xhtml'),
                tagName: domTag,
                nodeName: domTag,
                attrs,
                childNodes: [],
                parentNode: parentCtx.node,
              }};
              nodeData.set(el, elState);
              nodeData.get(parentCtx.node).childNodes.push(el);
              if (rawTag === 'template') {{
                const tplContent = Object.create(Node.prototype);
                nodeData.set(tplContent, {{ nodeType: 11, nodeName: '#document-fragment', childNodes: [] }});
                elState.content = tplContent;
                if (!selfClose) stack.push({{ node: tplContent, ns: 'html', closeTag: 'template', owner: el }});
                continue;
              }}
              // HTML5 §13.2.6.4.7: RAWTEXT/RCDATA/PLAINTEXT close unconditionally on the first matching </tag>
              // (or EOF for plaintext); <noscript> stays in normal element mode because <template> disables scripting.
              if (ns === 'html' && rawTag === 'plaintext') {{
                const restText = raw.slice(re.lastIndex);
                if (restText) {{
                  const txt = Object.create(Node.prototype);
                  nodeData.set(txt, {{ nodeType: 3, nodeName: '#text', textContent: restText }});
                  elState.childNodes.push(txt);
                }}
                re.lastIndex = raw.length;
                continue;
              }}
              if (ns === 'html' && (RAWTEXT_TAGS.has(rawTag) || RCDATA_TAGS.has(rawTag))) {{
                const rest = raw.slice(re.lastIndex);
                const closeRe = new RegExp('</' + rawTag + '(?=[\\\\s/>])[^>]*>', 'i');
                const cm = closeRe.exec(rest);
                const rawContent = cm ? rest.slice(0, cm.index) : rest;
                const textVal = RCDATA_TAGS.has(rawTag) ? decodeRcdataEntities(rawContent) : rawContent;
                if (textVal) {{
                  const txt = Object.create(Node.prototype);
                  nodeData.set(txt, {{ nodeType: 3, nodeName: '#text', textContent: textVal }});
                  elState.childNodes.push(txt);
                }}
                if (cm) {{
                  re.lastIndex += cm.index + cm[0].length;
                }} else {{
                  re.lastIndex = raw.length;
                  stack.push({{ node: el, ns }});
                }}
                continue;
              }}
              if (!selfClose && !VOID_TAGS.has(rawTag)) {{
                stack.push({{ node: el, ns }});
              }}
            }}
            return root;
          }}
          return {{
            addEventListener: () => {{}},
            querySelectorAll: () => [],
            getElementById: () => ({{ addEventListener: () => {{}} }}),
            createElement(tag) {{
              if (String(tag).toLowerCase() !== 'template') return Object.create(HTMLElement.prototype);
              const tpl = Object.create(HTMLTemplateElement.prototype);
              nodeData.set(tpl, {{
                nodeType: 1,
                rawTag: 'template',
                tagName: 'TEMPLATE',
                nodeName: 'TEMPLATE',
                attrs: [],
                childNodes: [],
                content: parseTree(''),
              }});
              return tpl;
            }},
          }};
        }}
        var window = {{}};
        var document = makeSpecTemplateDocument();
        var localStorage = {{ getItem: () => null, setItem: () => {{}} }};
        function setInterval() {{ return 0; }}
        load({json.dumps(str(js_path))});

        // Self-check that the mock faithfully models HTMLFormElement [LegacyOverrideBuiltIns] shadowing
        const probeTpl = document.createElement('template');
        probeTpl.innerHTML = '<form><input name=nodeType><input name=tagName><input name=childNodes><input name=attributes><input name=remove></form>';
        const probeForm = probeTpl.content.childNodes[0];
        const clobberActive = (
          probeForm instanceof HTMLFormElement &&
          probeForm.nodeType !== 1 &&
          probeForm.tagName !== 'FORM' &&
          !Array.isArray(probeForm.childNodes) &&
          !Array.isArray(probeForm.attributes) &&
          typeof probeForm.remove !== 'function'
        );

        const vectors = {json.dumps(dom_vectors)};
        const benign = {json.dumps(benign)};
        const vOut = vectors.map(v => ({{ input: v, out: sanitizeHtml(v) }}));
        const bOut = benign.map(b => ({{ input: b, out: sanitizeHtml(b) }}));
        const blocked = Array.from(SANITIZE_BLOCKED_TAGS).sort();
        print(JSON.stringify({{ clobberActive, vOut, bOut, blocked }}));
        """
        out = _run_jsc(script).strip().splitlines()[-1]
        data = json.loads(out)
        assert data["clobberActive"] is True, f"{js_rel} test harness failed to model HTMLFormElement shadowing"
        assert data["vOut"][0]["out"] == "", f"{js_rel} leaked svg+script+style: {data['vOut'][0]['out']!r}"
        assert data["vOut"][1]["out"] == "", f"{js_rel} leaked math: {data['vOut'][1]['out']!r}"
        assert data["vOut"][2]["out"] == "", f"{js_rel} leaked svg+set: {data['vOut'][2]['out']!r}"
        assert data["vOut"][3]["out"] == "", f"{js_rel} leaked svg+animate: {data['vOut'][3]['out']!r}"
        assert data["vOut"][4]["out"] == "<p>Testo</p>", f"{js_rel} unexpected mixed svg/math: {data['vOut'][4]['out']!r}"
        assert data["vOut"][5]["out"] == "<p>After</p>", f"{js_rel} leaked nested template: {data['vOut'][5]['out']!r}"
        assert data["vOut"][6]["out"] == "<div><a>ok</a></div>", f"{js_rel} leaked mixed-case attrs: {data['vOut'][6]['out']!r}"
        assert data["vOut"][7]["out"] == "", f"{js_rel} leaked form: {data['vOut'][7]['out']!r}"
        assert data["vOut"][8]["out"] == "", f"{js_rel} leaked form nodeType clobbering: {data['vOut'][8]['out']!r}"
        assert data["vOut"][9]["out"] == "", f"{js_rel} leaked form multi-prop clobbering: {data['vOut'][9]['out']!r}"
        assert data["vOut"][10]["out"] == "", f"{js_rel} leaked form nodeName/removeAttribute clobbering: {data['vOut'][10]['out']!r}"
        assert data["vOut"][11]["out"] == "<div><p>Safe</p></div>", f"{js_rel} leaked nested form clobbering: {data['vOut'][11]['out']!r}"
        assert data["vOut"][12]["out"] == "", f"{js_rel} leaked noscript mXSS: {data['vOut'][12]['out']!r}"
        for idx, tag_name in ((13, "noembed"), (14, "noframes"), (17, "textarea"), (18, "title")):
            low_out = data["vOut"][idx]["out"].lower()
            assert f"<{tag_name}" not in low_out and "onerror" not in low_out, (
                f"{js_rel} leaked {tag_name} attr-breakout mXSS: {data['vOut'][idx]['out']!r}"
            )
        assert data["vOut"][15]["out"] == "", f"{js_rel} leaked xmp mXSS: {data['vOut'][15]['out']!r}"
        assert data["vOut"][16]["out"] == "", f"{js_rel} leaked plaintext mXSS: {data['vOut'][16]['out']!r}"
        assert data["vOut"][19]["out"] == "", f"{js_rel} leaked direct noembed mXSS: {data['vOut'][19]['out']!r}"
        assert data["vOut"][20]["out"] == "", f"{js_rel} leaked direct noframes mXSS: {data['vOut'][20]['out']!r}"
        assert data["vOut"][21]["out"] == "", f"{js_rel} leaked direct textarea mXSS: {data['vOut'][21]['out']!r}"
        assert data["vOut"][22]["out"] == "", f"{js_rel} leaked direct title mXSS: {data['vOut'][22]['out']!r}"
        assert data["bOut"][0]["out"] == "<b>Grassetto</b>"
        assert data["bOut"][1]["out"] == "<p>Paragrafo clinico</p>"
        assert 'href="https://example.com/guide"' in data["bOut"][2]["out"]
        assert data["bOut"][3]["out"] == "<code>120 mg/dL</code>"
        assert data["bOut"][4]["out"] == "<ul><li>Item 1</li></ul>"
        assert set(data["blocked"]) >= {
            "base",
            "embed",
            "form",
            "iframe",
            "link",
            "math",
            "meta",
            "noembed",
            "noframes",
            "noscript",
            "object",
            "plaintext",
            "script",
            "style",
            "svg",
            "template",
            "textarea",
            "title",
            "xmp",
        }


def test_t5_web_render_dashboard_clears_stale_hero_on_empty_readings():
    """[T5] renderDashboard & renderVitalsTab reset stale hero/IOB/COB/steps/vitals DOM when readings clear, and fmtGlucose rejects ''/Inf."""
    js_path = STATIC_DIR / "app.js"
    script = f"""
    const elements = {{}};
    function mkEl(id) {{
      const cls = new Set();
      return {{
        id,
        textContent: '',
        innerHTML: '',
        value: '',
        className: '',
        disabled: false,
        dataset: {{}},
        style: {{}},
        classList: {{
          add: (...c) => c.forEach(x => cls.add(x)),
          remove: (...c) => c.forEach(x => cls.delete(x)),
          contains: (c) => cls.has(c),
        }},
        addEventListener: () => {{}},
        querySelector: () => null,
        querySelectorAll: () => [],
      }};
    }}
    const document = {{
      getElementById: (id) => (elements[id] ||= mkEl(id)),
      querySelectorAll: () => [],
      addEventListener: () => {{}},
    }};
    const window = {{}};
    const localStorage = {{ getItem: () => null, setItem: () => {{}} }};
    function setInterval() {{ return 0; }}
    load({json.dumps(str(js_path))});

    state.dashboard = {{
      profile: {{ target_low: 70, target_high: 180, unit: 'mg/dL' }},
      latest_reading: {{
        timestamp: '2026-11-27T11:00:00+00:00',
        glucose: 179,
        trend_rate: 1.25,
        trend_arrow: '↗',
        iob: 2.35,
        cob: 34.0,
      }},
      readings: [{{ timestamp: '2026-11-27T11:00:00+00:00', glucose: 179 }}],
      events: [],
      latest_vital: {{ heart_rate: 72, hrv: 50, spo2: 98.5, systolic_bp: 120, diastolic_bp: 78, sleep_score: 84, steps: 6420 }},
      vitals_history: [],
      devices: [],
      anomalies: [],
    }};
    state.prediction = {{ hypo_risk_pct: 1, hyper_risk_pct: 10, points: [{{ minutes_ahead: 60, predicted: 185, p10: 160, p90: 210 }}] }};
    state.analytics = {{ gmi: 6.8, mean_glucose: 145, cv: 24, tir: {{ very_low: 0, low: 1, in_range: 78, high: 19, very_high: 2 }} }};
    renderDashboard();
    renderVitalsTab();

    // Now clear readings & vitals mid-session
    state.dashboard.latest_reading = null;
    state.dashboard.readings = [];
    state.dashboard.latest_vital = null;
    state.prediction = null;
    state.analytics = {{ error: 'Nessun dato disponibile' }};
    renderDashboard();
    renderVitalsTab();

    print(JSON.stringify({{
      heroGlucose: elements['hero-glucose'].textContent,
      heroRate: elements['hero-rate'].textContent,
      heroArrow: elements['hero-arrow'].textContent,
      cgmStatus: elements['cgm-status-badge'].textContent,
      cgmTime: elements['cgm-last-time'].textContent,
      mobGlucose: elements['mobile-header-glucose'].textContent,
      iob: elements['card-iob'].textContent,
      cob: elements['card-cob'].textContent,
      steps: elements['mini-steps'].textContent,
      vitalsHtml: elements['vitals-cards-grid'].innerHTML,
      fmtEmpty: fmtGlucose(''),
      fmtInf: fmtGlucose(Infinity),
      fmtBool: fmtGlucose(true),
      toDispEmpty: toDisplayGlucose(''),
      fmtTimeBad: fmtTime('not-a-date'),
    }}));
    """
    out = _run_jsc(script).strip().splitlines()[-1]
    res = json.loads(out)
    assert res["heroGlucose"] == "--"
    assert res["heroRate"] == "-- mg/dL/min"
    assert res["heroArrow"] == "→"
    assert res["cgmStatus"] == "--"
    assert res["cgmTime"] == "Aggiornato --"
    assert res["mobGlucose"] == "-- mg/dL"
    assert res["iob"] == "--"
    assert res["cob"] == "--"
    assert res["steps"] == "--"
    assert "Nessun dato vitale disponibile" in res["vitalsHtml"]
    assert res["fmtEmpty"] == "--"
    assert res["fmtInf"] == "--"
    assert res["fmtBool"] == "--"
    assert res["toDispEmpty"] is None
    assert res["fmtTimeBad"] == "not-a-date"


def test_t5_web_sse_partial_tokens_preserved_on_stream_error():
    """[T5] Both app.js and medico.js preserve streamed partial tokens when an SSE error event arrives mid-stream."""
    sse_payload = 'data: {"token":"Analisi parziale ","done":false}\n\ndata: {"error":"Timeout stream","done":true}\n\n'
    for js_rel, fn_name, input_id, select_id, box_id in (
        ("app.js", "handleChatSubmit", "chat-input", "ollama-model-select", "chat-messages"),
        ("medico.js", "handleMedChatSubmit", "med-chat-input", "ai-ollama-model", "med-chat-messages"),
    ):
        js_path = STATIC_DIR / js_rel
        script = f"""
        const elements = {{}};
        function mkNode(tag) {{
          const cls = new Set();
          const n = {{
            tagName: tag,
            innerHTML: '',
            textContent: '',
            value: '',
            disabled: false,
            scrollTop: 0,
            scrollHeight: 100,
            className: '',
            style: {{}},
            dataset: {{}},
            _children: [],
            classList: {{
              add: (...c) => c.forEach(x => cls.add(x)),
              remove: (...c) => c.forEach(x => cls.delete(x)),
              contains: (c) => cls.has(c),
            }},
            appendChild: (c) => {{ n._children.push(c); }},
            querySelector: (sel) => {{
              if (sel === '.prose-body' || sel === '.ai-prose') {{
                return (n._prose ||= mkNode('div'));
              }}
              return null;
            }},
            addEventListener: () => {{}},
          }};
          return n;
        }}
        const document = {{
          getElementById: (id) => (elements[id] ||= mkNode('div')),
          createElement: (tag) => mkNode(tag),
          querySelectorAll: () => [],
          addEventListener: () => {{}},
        }};
        const window = {{}};
        const localStorage = {{ getItem: () => null, setItem: () => {{}} }};
        function setInterval() {{ return 0; }}
        class TextDecoder {{
          decode(buf) {{ return String(buf ?? ''); }}
        }}
        const sseText = {json.dumps(sse_payload)};
        async function fetch() {{
          let sent = false;
          return {{
            ok: true,
            status: 200,
            body: {{
              getReader: () => ({{
                read: async () => {{
                  if (sent) return {{ done: true, value: undefined }};
                  sent = true;
                  return {{ done: false, value: sseText }};
                }}
              }})
            }}
          }};
        }}
        load({json.dumps(str(js_path))});

        (async () => {{
          document.getElementById({json.dumps(select_id)}).value = 'gemma4:31b-cloud';
          document.getElementById({json.dumps(input_id)}).value = 'Domanda test';
          await {fn_name}({{ preventDefault: () => {{}} }});
          const box = elements[{json.dumps(box_id)}];
          const lastWrap = box._children[box._children.length - 1];
          const targetNode = lastWrap._children.length ? lastWrap._children[0] : lastWrap;
          const prose = targetNode.querySelector('.prose-body') || targetNode.querySelector('.ai-prose');
          print(JSON.stringify({{ html: prose.innerHTML }}));
        }})().catch(e => {{ print('ERR:' + e.message); }});
        """
        out = _run_jsc(script).strip().splitlines()[-1]
        data = json.loads(out)
        assert "Analisi parziale" in data["html"], f"{js_rel} discarded partial tokens: {data}"
        assert "Timeout stream" in data["html"], f"{js_rel} missing stream error message: {data}"


def test_t5_web_dom_id_parity_static():
    """[T5] All static document.getElementById(...) targets in app.js & medico.js exist in index.html & medico.html."""
    import re

    class _IdCollector(HTMLParser):
        def __init__(self) -> None:
            super().__init__()
            self.ids: set[str] = set()

        def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
            for k, v in attrs:
                if k == "id" and v:
                    self.ids.add(v)

    for html_name, js_name in (("index.html", "app.js"), ("medico.html", "medico.js")):
        parser = _IdCollector()
        parser.feed((STATIC_DIR / html_name).read_text(encoding="utf-8"))
        js_text = (STATIC_DIR / js_name).read_text(encoding="utf-8")
        refs = set(re.findall(r"document\.getElementById\(['\"]([A-Za-z0-9_-]+)['\"]\)", js_text))
        missing = sorted(refs - parser.ids)
        assert missing == [], f"{js_name} references missing IDs in {html_name}: {missing}"


@pytest.mark.browser
def test_t5_web_medico_patient_switch_resets_record_panels(live_server, mock_ollama_server, cdp_browser):
    """[T5] Switching patients (#2 -> #5) in /medico resets #rec-ai-box and refreshes notes/meds/labs with zero leakage."""
    mock_ollama_server.set_reply("Raccomandazione esclusiva per Giulia Marchetti.")

    cdp_browser.clear_events()
    cdp_browser.navigate(f"{live_server}/medico", wait_load=True)
    cdp_browser.wait_for("document.querySelectorAll('#patients-tbody tr').length >= 8", timeout=15.0)

    # Open Giulia Marchetti (#2) and generate patient-scoped AI advice
    cdp_browser.eval(
        """(() => {
            const r = Array.from(document.querySelectorAll('#patients-tbody tr'))
                .find(tr => (tr.textContent || '').includes('Giulia Marchetti'));
            r?.querySelector('button')?.click();
        })()"""
    )
    cdp_browser.wait_for(
        "!document.querySelector('#view-record').classList.contains('hidden') "
        "&& mState.currentPatientId === 2",
        timeout=10.0,
    )
    cdp_browser.click("#rec-ai-btn")
    cdp_browser.wait_for(
        "!document.querySelector('#rec-ai-btn').disabled "
        "&& (document.querySelector('#rec-ai-box')?.textContent || '').includes('Giulia Marchetti')",
        timeout=12.0,
    )

    # Return to cohort and open patient #5 (Elena Esposito or 5th patient)
    cdp_browser.click("#med-tab-cohort")
    cdp_browser.wait_for("!document.querySelector('#view-cohort').classList.contains('hidden')")
    cdp_browser.eval("openPatientRecord(5)")
    cdp_browser.wait_for(
        "!document.querySelector('#view-record').classList.contains('hidden') "
        "&& mState.currentPatientId === 5",
        timeout=10.0,
    )
    p5_state = cdp_browser.eval(
        """(() => ({
            aiBox: document.querySelector('#rec-ai-box')?.textContent || '',
            notesText: document.querySelector('#rec-notes-list')?.textContent || '',
            title: document.querySelector('#rec-title')?.textContent || '',
        }))()"""
    )
    assert "Giulia Marchetti" not in p5_state["aiBox"]
    assert "Giulia Marchetti" not in p5_state["notesText"]
    assert "Giulia Marchetti" not in p5_state["title"]
    cdp_browser.assert_clean()


@pytest.mark.browser
def test_t5_web_browser_sanitize_html_dom_clobbering_and_foreign_namespace(live_server, cdp_browser):
    """[T5] Live Chromium CDP verifies sanitizeHtml() in / and /medico neutralizes HTMLFormElement DOM clobbering and SVG/template threats."""
    payloads = [
        "<form><input name=nodeType><img src=x onerror=window.__xss=1></form>",
        "<form><input name=tagName><input name=childNodes><input name=attributes><input name=remove><img src=x onerror=window.__xss=2></form>",
        '<form><input name=nodeName><input name=removeAttribute><a href="javascript:window.__xss=3">x</a></form>',
        "<svg><foreignObject><body onload=window.__xss=4><script>window.__xss=5</script></body></foreignObject></svg>",
        "<template><template><script>window.__xss=6</script></template></template><p>Safe</p>",
        '<noscript><p title="</noscript><img src=x onerror=window.__xss=7>"></noscript>',
        '<noembed><p title="</noembed><img src=x onerror=window.__xss=8>"></noembed>',
        '<noframes><p title="</noframes><img src=x onerror=window.__xss=9>"></noframes>',
        "<xmp><img src=x onerror=window.__xss=10></xmp>",
        "<plaintext><img src=x onerror=window.__xss=11>",
        '<textarea><p title="</textarea><img src=x onerror=window.__xss=12>"></textarea>',
        '<title><p title="</title><img src=x onerror=window.__xss=13>"></title>',
        "<noembed><img src=x onerror=window.__xss=14></noembed>",
        "<noframes><img src=x onerror=window.__xss=15></noframes>",
        "<textarea><img src=x onerror=window.__xss=16></textarea>",
        "<title><img src=x onerror=window.__xss=17></title>",
    ]
    for route in ("/", "/medico"):
        cdp_browser.clear_events()
        cdp_browser.navigate(f"{live_server}{route}", wait_load=True)
        res = cdp_browser.eval(
            f"""(() => {{
                window.__xss = 0;
                const payloads = {json.dumps(payloads)};
                const outputs = payloads.map(p => sanitizeHtml(p));
                const host = document.createElement('div');
                host.innerHTML = outputs.join('');
                document.body.appendChild(host);
                const xss = window.__xss;
                host.remove();
                return {{ outputs, xss }};
            }})()"""
        )
        assert res["outputs"][0] == "", f"{route} leaked nodeType clobbering: {res['outputs'][0]!r}"
        assert res["outputs"][1] == "", f"{route} leaked multi-prop clobbering: {res['outputs'][1]!r}"
        assert res["outputs"][2] == "", f"{route} leaked nodeName/removeAttribute clobbering: {res['outputs'][2]!r}"
        assert res["outputs"][3] == "", f"{route} leaked svg/foreignObject: {res['outputs'][3]!r}"
        assert res["outputs"][4] == "<p>Safe</p>", f"{route} leaked nested template: {res['outputs'][4]!r}"
        assert res["outputs"][5] == "", f"{route} leaked noscript mXSS: {res['outputs'][5]!r}"
        for idx, tag_name in ((6, "noembed"), (7, "noframes"), (10, "textarea"), (11, "title")):
            low_out = res["outputs"][idx].lower()
            assert f"<{tag_name}" not in low_out and "onerror" not in low_out, (
                f"{route} leaked {tag_name} attr-breakout mXSS: {res['outputs'][idx]!r}"
            )
        assert res["outputs"][8] == "", f"{route} leaked xmp mXSS: {res['outputs'][8]!r}"
        assert res["outputs"][9] == "", f"{route} leaked plaintext mXSS: {res['outputs'][9]!r}"
        assert res["outputs"][12] == "", f"{route} leaked direct noembed mXSS: {res['outputs'][12]!r}"
        assert res["outputs"][13] == "", f"{route} leaked direct noframes mXSS: {res['outputs'][13]!r}"
        assert res["outputs"][14] == "", f"{route} leaked direct textarea mXSS: {res['outputs'][14]!r}"
        assert res["outputs"][15] == "", f"{route} leaked direct title mXSS: {res['outputs'][15]!r}"
        assert res["xss"] == 0, f"{route} executed XSS payload"
        cdp_browser.assert_clean()
