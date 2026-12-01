"""Tier 3 Opaque-Box Pairwise E2E Tests (15 tests: T3-01 .. T3-15)."""

from __future__ import annotations

import json
import math
import re
import sqlite3
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
IOS_ROOT = REPO_ROOT / "ios" / "GlucoPulse"
SWIFT_ISO8601_RE = re.compile(
    r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}"
    r"(?:(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})|\.\d{6})?$"
)


# ---------------------------------------------------------------------------
# Opaque-Box HTTP & Validation Helpers (stdlib only, no app.* imports)
# ---------------------------------------------------------------------------


def _http_json(
    url: str,
    method: str = "GET",
    payload: dict[str, Any] | list[Any] | None = None,
    timeout: float = 10.0,
) -> tuple[int, Any]:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    data: bytes | None = None
    headers: dict[str, str] = {}
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with opener.open(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return resp.status, json.loads(raw) if raw else None
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        try:
            body = json.loads(raw) if raw else None
        except json.JSONDecodeError:
            body = raw
        return exc.code, body


def _http_sse(
    url: str,
    payload: dict[str, Any],
    timeout: float = 10.0,
) -> tuple[int, list[dict[str, Any]]]:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with opener.open(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8", errors="replace")
        return resp.status, _parse_sse_frames(raw)


def _is_strict_int(val: Any) -> bool:
    return type(val) is int


def _is_strict_double(val: Any) -> bool:
    return type(val) in (int, float) and math.isfinite(float(val))


def _is_strict_bool(val: Any) -> bool:
    return type(val) is bool


def _is_swift_iso8601(val: Any) -> bool:
    if not isinstance(val, str) or not SWIFT_ISO8601_RE.match(val):
        return False
    try:
        datetime.fromisoformat(val)
    except ValueError:
        return False
    return True


def _parse_sse_frames(raw_text: str) -> list[dict[str, Any]]:
    frames: list[dict[str, Any]] = []
    for raw_line in raw_text.splitlines():
        line = raw_line.strip()
        if line.startswith("data: "):
            frames.append(json.loads(line[6:].strip()))
    return frames


def _assert_swift_glucose_reading(item: dict[str, Any]) -> None:
    assert _is_swift_iso8601(item.get("timestamp")), f"Bad ISO timestamp: {item}"
    assert _is_strict_double(item.get("glucose"))
    assert _is_strict_double(item.get("trend_rate"))
    assert isinstance(item.get("trend_arrow"), str) and item["trend_arrow"]
    assert _is_strict_double(item.get("iob"))
    assert _is_strict_double(item.get("cob"))
    assert isinstance(item.get("source"), str) and item["source"]


def _assert_swift_vital_snapshot(item: dict[str, Any]) -> None:
    assert _is_swift_iso8601(item.get("timestamp"))
    for int_field in ("heart_rate", "hrv", "systolic_bp", "diastolic_bp", "steps", "sleep_score"):
        assert _is_strict_int(item.get(int_field)), f"{int_field}={item.get(int_field)!r}"
    for dbl_field in ("spo2", "body_temp"):
        assert _is_strict_double(item.get(dbl_field)), f"{dbl_field}={item.get(dbl_field)!r}"
    for opt_int in ("stress_level", "deep_sleep_min", "active_calories", "resting_hr"):
        if item.get(opt_int) is not None:
            assert _is_strict_int(item[opt_int]), f"{opt_int}={item[opt_int]!r}"
    if item.get("sleep_hours") is not None:
        assert _is_strict_double(item["sleep_hours"])
    if item.get("device_source") is not None:
        assert isinstance(item["device_source"], str)


def _assert_swift_dashboard(payload: dict[str, Any]) -> None:
    prof = payload.get("profile")
    assert isinstance(prof, dict)
    for int_field in ("id", "age", "target_low", "target_high", "simulation_paused"):
        assert _is_strict_int(prof.get(int_field)), f"profile.{int_field}={prof.get(int_field)!r}"
    for str_field in ("name", "diabetes_type", "unit", "simulation_scenario"):
        assert isinstance(prof.get(str_field), str)
    for dbl_field in ("carb_ratio", "isf", "basal_units"):
        assert _is_strict_double(prof.get(dbl_field))
    for opt_int in ("urgent_low", "urgent_high"):
        if prof.get(opt_int) is not None:
            assert _is_strict_int(prof[opt_int])

    if payload.get("latest_reading") is not None:
        _assert_swift_glucose_reading(payload["latest_reading"])
    readings = payload.get("readings")
    assert isinstance(readings, list)
    for r in readings:
        _assert_swift_glucose_reading(r)

    if payload.get("latest_vital") is not None:
        _assert_swift_vital_snapshot(payload["latest_vital"])

    anomalies = payload.get("anomalies")
    if anomalies is not None:
        assert isinstance(anomalies, list)
        for anom in anomalies:
            assert _is_strict_int(anom.get("id"))
            assert _is_swift_iso8601(anom.get("timestamp")), f"Bad anomaly timestamp: {anom.get('timestamp')!r}"
            for s in ("anomaly_type", "severity", "title", "metrics_summary", "status"):
                assert isinstance(anom.get(s), str)

    assert _is_strict_int(payload.get("next_reading_in_seconds"))


def _assert_swift_prediction(payload: dict[str, Any]) -> None:
    assert isinstance(payload.get("model_name"), str)
    if payload.get("anchor_timestamp") is not None:
        assert _is_swift_iso8601(payload["anchor_timestamp"])
    if payload.get("anchor_glucose") is not None:
        assert _is_strict_double(payload["anchor_glucose"])
    assert _is_strict_double(payload.get("hypo_risk_pct"))
    assert _is_strict_double(payload.get("hyper_risk_pct"))
    pts = payload.get("points")
    assert isinstance(pts, list)
    for pt in pts:
        assert _is_strict_int(pt.get("minutes_ahead"))
        assert _is_swift_iso8601(pt.get("timestamp")), f"Bad forecast point timestamp: {pt.get('timestamp')!r}"
        assert _is_strict_double(pt.get("predicted"))
        assert _is_strict_double(pt.get("p10"))
        assert _is_strict_double(pt.get("p90"))


def _assert_swift_analytics(payload: dict[str, Any]) -> None:
    for dbl_field in ("mean_glucose", "sd", "cv", "gmi", "ea1c", "a1c_ifcc", "mage"):
        assert _is_strict_double(payload.get(dbl_field)), f"{dbl_field}={payload.get(dbl_field)!r}"
    for opt_dbl in ("lbgi", "hbgi"):
        if payload.get(opt_dbl) is not None:
            assert _is_strict_double(payload[opt_dbl])
    tir = payload.get("tir")
    assert isinstance(tir, dict)
    for k in ("very_low", "low", "in_range", "high", "very_high"):
        assert _is_strict_double(tir.get(k))
    proj = payload.get("a1c_projection")
    assert isinstance(proj, dict)
    for k in ("current_gmi", "projected_30d", "projected_60d", "projected_90d"):
        assert _is_strict_double(proj.get(k))
    assert isinstance(proj.get("trend_direction"), str)


# =============================================================================
# T3-01 .. T3-03, T3-05, T3-10, T3-15: Sandbox-Compatible Pairwise Tests
# =============================================================================


def test_t3_01_nightscout_to_ml_forecast(client):
    """[T3-01] F3 Nightscout rising batch updates F7 ML forecast anchor/hyper risk and dashboard."""
    # Pause background 30s ticker so it cannot overwrite the Nightscout reading mid-test
    assert client.patch("/api/profile", json={"simulation_paused": True}).status_code == 200

    base_pred = client.get("/api/predict?horizon=120")
    assert base_pred.status_code == 200
    base_data = base_pred.json()
    assert base_data["anchor_glucose"] is not None
    base_hyper_risk = base_data["hyper_risk_pct"]

    now = datetime.now(timezone.utc).replace(microsecond=0)
    entries = [
        {
            "sgv": 192,
            "dateString": (now + timedelta(minutes=1)).isoformat(),
            "direction": "DoubleUp",
            "device": "xDrip",
        },
        {
            "sgv": 206,
            "dateString": (now + timedelta(minutes=6)).isoformat(),
            "direction": "DoubleUp",
            "device": "xDrip",
        },
        {
            "sgv": 224,
            "dateString": (now + timedelta(minutes=11)).isoformat(),
            "direction": "DoubleUp",
            "device": "xDrip",
        },
    ]
    ns_resp = client.post("/api/v1/entries", json=entries)
    assert ns_resp.status_code == 200
    assert ns_resp.json() == {"status": "ok", "ingested": 3}

    pred_resp = client.get("/api/predict?horizon=120")
    assert pred_resp.status_code == 200
    pred = pred_resp.json()
    assert pred["anchor_glucose"] == 224.0
    assert pred["anchor_timestamp"] == entries[-1]["dateString"]
    assert pred["hyper_risk_pct"] > max(base_hyper_risk, 50.0)
    assert len(pred["points"]) == 6

    dash_resp = client.get("/api/dashboard?hours=1")
    assert dash_resp.status_code == 200
    latest = dash_resp.json()["latest_reading"]
    assert latest["glucose"] == 224.0
    assert latest["source"] == "xDrip"
    assert latest["trend_arrow"] == "⇈"


def test_t3_02_meal_insulin_events_to_simulator(client):
    """[T3-02] F4 meal + rapid insulin events propagate into F2 simulator & manual IOB/COB."""
    base_sim = client.post("/api/ingest")
    assert base_sim.status_code == 200
    base_reading = base_sim.json()["reading"]
    iob_0 = base_reading["iob"]
    cob_0 = base_reading["cob"]

    ev_ts = (datetime.now(timezone.utc).replace(microsecond=0) - timedelta(minutes=10)).isoformat()
    meal_resp = client.post(
        "/api/events",
        json={
            "event_type": "meal",
            "title": "Cena Alta Carboidrati",
            "carbs": 80,
            "glycemic_index": "high",
            "timestamp": ev_ts,
        },
    )
    assert meal_resp.status_code == 200

    ins_resp = client.post(
        "/api/events",
        json={
            "event_type": "insulin",
            "title": "Bolo Rapido",
            "insulin_units": 8.0,
            "insulin_type": "rapid",
            "timestamp": ev_ts,
        },
    )
    assert ins_resp.status_code == 200

    sim_resp = client.post("/api/ingest")
    assert sim_resp.status_code == 200
    sim_body = sim_resp.json()
    assert sim_body["status"] == "simulated"
    assert sim_body["reading"]["cob"] > cob_0
    assert sim_body["reading"]["iob"] > iob_0
    assert sim_body["reading"]["cob"] >= 70.0
    assert sim_body["reading"]["iob"] >= 7.0

    manual_resp = client.post("/api/ingest", json={"glucose": 158.0, "source": "cgm_manual"})
    assert manual_resp.status_code == 200
    manual_body = manual_resp.json()
    assert manual_body["status"] == "ingested"
    assert manual_body["reading"]["cob"] > 0.0
    assert manual_body["reading"]["iob"] > 0.0

    dash_resp = client.get("/api/dashboard?hours=1")
    assert dash_resp.status_code == 200
    dash = dash_resp.json()
    titles = {ev["title"] for ev in dash["events"]}
    assert {"Cena Alta Carboidrati", "Bolo Rapido"}.issubset(titles)
    assert dash["latest_reading"]["iob"] > 0.0
    assert dash["latest_reading"]["cob"] > 0.0


def test_t3_03_device_sync_anomalies_ask_llm(client, mock_ollama):
    """[T3-03] F5 Garmin stress/sleep sync + hyperglycemia triggers anomalies and F8 ask-llm."""
    expected_q = "Hai registrato pasti extra, sonno ridotto o stress oggi?"
    mock_ollama.reply_text = expected_q

    sync_resp = client.post(
        "/api/devices/sync",
        json={
            "provider": "garmin",
            "stress_level": 86,
            "hrv": 20,
            "sleep_hours": 4.5,
            "sleep_score": 48,
            "heart_rate": 94,
        },
    )
    assert sync_resp.status_code == 200

    ing_resp = client.post("/api/ingest", json={"glucose": 230.0, "source": "cgm_stress_test"})
    assert ing_resp.status_code == 200

    anom_resp = client.get("/api/anomalies")
    assert anom_resp.status_code == 200
    anomalies = anom_resp.json()["anomalies"]
    open_by_type = {a["anomaly_type"]: a for a in anomalies if a["status"] == "open"}
    assert "stress_hyperglycemia" in open_by_type
    assert "sleep_glycemic_shift" in open_by_type

    stress_anom = open_by_type["stress_hyperglycemia"]
    ask_resp = client.post(
        f"/api/anomalies/{stress_anom['id']}/ask-llm",
        json={"model": "mock-gluco:latest"},
    )
    assert ask_resp.status_code == 200
    ask_data = ask_resp.json()
    assert ask_data["status"] == "ok"
    assert ask_data["question"] == expected_q

    assert mock_ollama.requests
    last_req_text = json.dumps(mock_ollama.requests[-1]["body"])
    assert stress_anom["title"] in last_req_text or "stress" in last_req_text.lower()

    updated_anoms = client.get("/api/anomalies").json()["anomalies"]
    matched = [a for a in updated_anoms if a["id"] == stress_anom["id"]]
    assert matched and matched[0]["llm_question"] == expected_q

    hist_resp = client.get("/api/assistant/history")
    assert hist_resp.status_code == 200
    msgs = hist_resp.json()["messages"]
    assert any(m["role"] == "assistant" and m["content"] == expected_q for m in msgs)


def test_t3_05_patient_edit_cdss_doctor_advice(client, mock_ollama):
    """[T3-05] F6 non-live patient #5 edit + GLP-1 med updates CDSS and scopes F8 doctor advice."""
    init_rec = client.get("/api/doctor/patients/5")
    assert init_rec.status_code == 200
    init_data = init_rec.json()
    assert init_data["patient"]["full_name"] == "Lorenzo De Luca"
    init_titles = [opt["title"] for opt in init_data["decision_support"]["options"]]
    assert "Valutare Aggiunta GLP-1 RA o SGLT2-inibitore" in init_titles

    base_dash_prof = client.get("/api/dashboard?hours=1").json()["profile"]

    patch_resp = client.patch(
        "/api/doctor/patients/5",
        json={
            "target_low": 80,
            "target_high": 175,
            "basal_units": 24.0,
            "clinical_notes": "Escalation GLP-1 RA in corso",
        },
    )
    assert patch_resp.status_code == 200
    after_dash_prof = client.get("/api/dashboard?hours=1").json()["profile"]
    assert after_dash_prof["target_low"] == base_dash_prof["target_low"]
    assert after_dash_prof["target_high"] == base_dash_prof["target_high"]
    assert after_dash_prof["basal_units"] == base_dash_prof["basal_units"]

    med_resp = client.post(
        "/api/doctor/patients/5/medications",
        json={
            "name": "Semaglutide (Ozempic)",
            "category": "glp1_ra",
            "dosage": "0.5 mg",
            "schedule": "1x/settimana",
            "active": True,
        },
    )
    assert med_resp.status_code == 200

    updated_rec = client.get("/api/doctor/patients/5").json()
    assert updated_rec["patient"]["clinical_notes"] == "Escalation GLP-1 RA in corso"
    assert updated_rec["patient"]["basal_units"] == 24.0
    assert any(m["name"] == "Semaglutide (Ozempic)" for m in updated_rec["medications"])
    updated_titles = [opt["title"] for opt in updated_rec["decision_support"]["options"]]
    assert "Valutare Aggiunta GLP-1 RA o SGLT2-inibitore" not in updated_titles

    advice_text = "Ottimo avvio di Semaglutide per Lorenzo De Luca."
    mock_ollama.reply_text = advice_text
    rec_resp = client.post(
        "/api/doctor/recommendations",
        json={
            "model": "mock-gluco:latest",
            "patient_id": 5,
            "days": 14,
            "save_note": True,
        },
    )
    assert rec_resp.status_code == 200
    rec_json = rec_resp.json()
    assert rec_json["patient_id"] == 5
    assert rec_json["recommendation"] == advice_text

    req_blob = json.dumps(mock_ollama.requests[-1]["body"])
    assert "Lorenzo De Luca" in req_blob
    assert "Semaglutide" in req_blob

    p5_notes = client.get("/api/doctor/patients/5").json()["notes"]
    p1_notes = client.get("/api/doctor/patients/1").json()["notes"]
    assert any(advice_text in n["content"] for n in p5_notes)
    assert not any(advice_text in n["content"] for n in p1_notes)


def test_t3_10_events_analytics_patterns_doctor_overview(client):
    """[T3-10] F4 post-lunch spike + bolus triggers F7 pattern and updates F6 doctor overview."""
    base_ov = client.get("/api/doctor/overview?days=1")
    assert base_ov.status_code == 200
    base_kpis = base_ov.json()["report"]["endocrinology_kpis"]

    now_raw = datetime.now(timezone.utc)
    target_lunch_dt: datetime | None = None
    for day_offset in (0, -1):
        base_day = (now_raw + timedelta(days=day_offset)).replace(minute=0, second=0, microsecond=0)
        for hr in (13, 14, 15):
            for minute in (0, 10, 15, 20, 24):
                cand = base_day.replace(hour=hr, minute=minute)
                bolus_ts = cand - timedelta(minutes=5)
                last_entry_ts = cand + timedelta(minutes=35)
                if (
                    bolus_ts >= (now_raw - timedelta(hours=23, minutes=50))
                    and last_entry_ts <= (now_raw - timedelta(minutes=91))
                ):
                    target_lunch_dt = cand
                    break
            if target_lunch_dt is not None:
                break
        if target_lunch_dt is not None:
            break
    assert target_lunch_dt is not None, f"Could not find deterministic lunch slot for now={now_raw}"

    meal_resp = client.post(
        "/api/events",
        json={
            "event_type": "meal",
            "title": "Pranzo Glicemico",
            "carbs": 95,
            "glycemic_index": "high",
            "timestamp": target_lunch_dt.isoformat(),
        },
    )
    assert meal_resp.status_code == 200

    bolus_resp = client.post(
        "/api/events",
        json={
            "event_type": "insulin",
            "title": "Bolo Pranzo Extra",
            "insulin_units": 14.0,
            "insulin_type": "rapid",
            "timestamp": (target_lunch_dt - timedelta(minutes=5)).isoformat(),
        },
    )
    assert bolus_resp.status_code == 200

    entries = [
        {
            "sgv": 75,
            "dateString": (target_lunch_dt + timedelta(minutes=5)).isoformat(),
            "direction": "Flat",
            "device": "xDrip",
        }
    ]
    for step_15s in range(60):
        entries.append(
            {
                "sgv": 360,
                "dateString": (target_lunch_dt + timedelta(minutes=20, seconds=step_15s * 15)).isoformat(),
                "direction": "SingleUp",
                "device": "xDrip",
            }
        )
    ns_resp = client.post("/api/v1/entries", json=entries)
    assert ns_resp.status_code == 200
    assert ns_resp.json()["ingested"] == 61

    an_resp = client.get("/api/analytics?days=1")
    assert an_resp.status_code == 200
    pattern_ids = {p["id"] for p in an_resp.json()["patterns"]}
    assert "post_lunch_spike" in pattern_ids

    ov_resp = client.get("/api/doctor/overview?days=1")
    assert ov_resp.status_code == 200
    ov_json = ov_resp.json()
    kpis = ov_json["report"]["endocrinology_kpis"]
    assert kpis["tdd"] > base_kpis["tdd"]
    assert kpis["bolus_pct"] > base_kpis["bolus_pct"]
    assert kpis["post_prandial_delta"] > base_kpis["post_prandial_delta"]
    assert kpis["post_prandial_delta"] > 60.0


def test_t3_15_ios_codable_contracts_and_ingestion_parity(client, isolated_db_path, mock_ollama):
    """[T3-15] F11 iOS Models.swift/QuickLog/HealthKit payloads decode cleanly from F3/F4/F5/F7/F8 APIs."""
    models_text = (IOS_ROOT / "GlucoPulse" / "Models.swift").read_text(encoding="utf-8")
    for struct_name in (
        "struct UserProfile: Codable",
        "struct GlucoseReading: Codable",
        "struct VitalSnapshot: Codable",
        "struct AnomalyItem: Codable",
        "struct DashboardResponse: Codable",
        "struct ForecastPoint: Codable",
        "struct PredictionResponse: Codable",
        "struct TIRBreakdown: Codable",
        "struct A1cProjection: Codable",
        "struct AnalyticsResponse: Codable",
        "enum AnalyticsResult: Decodable",
        "struct OllamaModel: Codable",
        "struct OllamaModelsResponse: Codable",
        "struct ChatHistoryItem: Codable",
        "struct ChatHistoryResponse: Codable",
    ):
        assert struct_name in models_text, f"Missing {struct_name} in Models.swift"

    # QuickLogSheet outgoing payloads (ios_manual mmol->mg/dL, meal, insulin, exercise, +30s sim)
    mmol_val_mg = round(10.0 * 18.0182, 3)
    r_ios = client.post("/api/ingest", json={"glucose": mmol_val_mg, "source": "ios_manual"})
    assert r_ios.status_code == 200
    assert r_ios.json()["reading"]["glucose"] == pytest.approx(180.2, abs=0.1)
    assert r_ios.json()["reading"]["source"] == "ios_manual"

    for ev_payload in (
        {"event_type": "meal", "title": "Pranzo iOS", "carbs": 55.0, "insulin_units": 0.0, "duration_min": 0},
        {"event_type": "insulin", "title": "Bolo iOS", "carbs": 0.0, "insulin_units": 5.5, "duration_min": 0},
        {"event_type": "exercise", "title": "Corsa iOS", "carbs": 0.0, "insulin_units": 0.0, "duration_min": 35},
    ):
        ev_r = client.post("/api/events", json=ev_payload)
        assert ev_r.status_code == 200

    sim_r = client.post("/api/ingest")
    assert sim_r.status_code == 200
    assert sim_r.json()["status"] == "simulated"

    # HealthKitManager outgoing payloads (apple_healthkit + apple_watch with explicit 0/0.0 + empty demo)
    hk_bg = client.post("/api/ingest", json={"glucose": 222.0, "source": "apple_healthkit"})
    assert hk_bg.status_code == 200

    aw_zero = client.post(
        "/api/devices/sync",
        json={
            "provider": "apple_watch",
            "heart_rate": 88,
            "hrv": 22,
            "steps": 0,
            "active_calories": 0,
            "sleep_hours": 0.0,
        },
    )
    assert aw_zero.status_code == 200
    aw_tel = aw_zero.json()["telemetry"]
    assert aw_tel["steps"] == 0
    assert aw_tel["active_calories"] == 0
    assert aw_tel["sleep_hours"] == 0.0

    # Validate DashboardResponse, PredictionResponse, AnalyticsResponse against Swift Codable rules
    dash = client.get("/api/dashboard?hours=24")
    assert dash.status_code == 200
    dash_json = dash.json()
    _assert_swift_dashboard(dash_json)
    sources = {r["source"] for r in dash_json["readings"]}
    assert {"ios_manual", "apple_healthkit"}.issubset(sources)
    assert dash_json["latest_vital"]["device_source"] == "apple_watch"
    assert dash_json["latest_vital"]["steps"] == 0
    assert dash_json["latest_vital"]["active_calories"] == 0
    assert dash_json["latest_vital"]["sleep_hours"] == 0.0

    # Empty Watch Demo sync after explicit 0 sync
    aw_demo = client.post("/api/devices/sync", json={"provider": "apple_watch"})
    assert aw_demo.status_code == 200

    pred = client.get("/api/predict?horizon=120")
    assert pred.status_code == 200
    _assert_swift_prediction(pred.json())

    an = client.get("/api/analytics?days=14")
    assert an.status_code == 200
    _assert_swift_analytics(an.json())

    # Online OllamaModelsResponse, anomaly ask/ack, SSE chat stream & ChatHistoryResponse
    mock_ollama.reply_text = "Risposta Swift Codable valida."
    models_online = client.get("/api/ollama/models")
    assert models_online.status_code == 200
    mo_json = models_online.json()
    assert _is_strict_bool(mo_json["available"]) and mo_json["available"] is True
    assert isinstance(mo_json["models"], list) and len(mo_json["models"]) >= 1
    assert all(isinstance(m["name"], str) for m in mo_json["models"])

    open_anoms = [a for a in (dash_json.get("anomalies") or []) if a["status"] == "open"]
    assert open_anoms, "Expected open anomaly from hk_bg=222 + aw_zero hrv=22"
    aid = open_anoms[0]["id"]
    ask_r = client.post(f"/api/anomalies/{aid}/ask-llm", json={"model": "mock-gluco:latest"})
    assert ask_r.status_code == 200
    assert isinstance(ask_r.json().get("question"), str) and ask_r.json()["question"]
    ack_r = client.post(f"/api/anomalies/{aid}/ack", json={"user_feedback": "Verificato da app iOS"})
    assert ack_r.status_code == 200

    stream_r = client.post(
        "/api/assistant/chat/stream",
        json={"model": "mock-gluco:latest", "message": "Analizza trend"},
    )
    assert stream_r.status_code == 200
    frames = _parse_sse_frames(stream_r.text)
    assert any("token" in f for f in frames)
    assert frames[-1].get("done") is True

    hist = client.get("/api/assistant/history")
    assert hist.status_code == 200
    hist_json = hist.json()
    assert isinstance(hist_json.get("messages"), list) and len(hist_json["messages"]) >= 2
    for msg in hist_json["messages"]:
        if msg.get("id") is not None:
            assert _is_strict_int(msg["id"])
        if msg.get("timestamp") is not None:
            assert isinstance(msg["timestamp"], str)
        if msg.get("model") is not None:
            assert isinstance(msg["model"], str)
        assert isinstance(msg.get("role"), str)
        assert isinstance(msg.get("content"), str)

    # 422 FastAPI validation detail structure expected by APIClient.extractErrorMessage
    bad_ingest = client.post("/api/ingest", json={"glucose": 10})
    assert bad_ingest.status_code == 422
    bad_json = bad_ingest.json()
    assert isinstance(bad_json.get("detail"), list)
    assert all(isinstance(item.get("msg"), str) for item in bad_json["detail"])

    # Offline OllamaModelsResponse parity
    mock_ollama.fail_status = 503
    models_offline = client.get("/api/ollama/models")
    assert models_offline.status_code == 200
    mof_json = models_offline.json()
    assert _is_strict_bool(mof_json["available"]) and mof_json["available"] is False
    assert mof_json["models"] == []
    assert isinstance(mof_json.get("error"), str) and mof_json["error"]

    # Empty DB AnalyticsResult.unavailable ({error}) & InsufficientData PredictionResponse
    conn = sqlite3.connect(str(isolated_db_path))
    try:
        conn.execute("DELETE FROM glucose_readings")
        conn.commit()
    finally:
        conn.close()

    empty_an = client.get("/api/analytics?days=14")
    assert empty_an.status_code == 200
    empty_an_json = empty_an.json()
    assert isinstance(empty_an_json.get("error"), str) and empty_an_json["error"]

    empty_pred = client.get("/api/predict?horizon=120")
    assert empty_pred.status_code == 200
    empty_pred_json = empty_pred.json()
    assert empty_pred_json["model_name"] == "InsufficientData"
    assert empty_pred_json.get("anchor_timestamp") is None
    assert empty_pred_json.get("anchor_glucose") is None
    assert empty_pred_json["points"] == []
    _assert_swift_prediction(empty_pred_json)


# =============================================================================
# T3-04, T3-06..T3-09, T3-11..T3-14: Browser-Integrated Pairwise Tests
# =============================================================================


@pytest.mark.browser
def test_t3_04_profile_sync_patient_and_doctor_portals(live_server, cdp_browser):
    """[T3-04] Bidirectional profile & target sync between /medico (#1 Antonio Latela) and / Settings."""
    cdp_browser.clear_events()
    cdp_browser.navigate(live_server.url("/medico"), wait_load=True)
    cdp_browser.wait_for("document.querySelectorAll('#patients-tbody tr').length >= 8", timeout=15.0)

    cdp_browser.fill("#patient-search", "Antonio Latela")
    cdp_browser.wait_for(
        "document.querySelectorAll('#patients-tbody tr').length === 1 "
        "&& document.querySelector('#patients-tbody tr').textContent.includes('Antonio Latela')",
        timeout=5.0,
    )
    cdp_browser.click("#patients-tbody tr:first-child button")
    cdp_browser.wait_for(
        "!document.querySelector('#view-record').classList.contains('hidden') "
        "&& document.querySelector('#rec-title').textContent.includes('Antonio Latela')",
        timeout=10.0,
    )

    cdp_browser.fill("#ed-tlow", "75")
    cdp_browser.fill("#ed-thigh", "165")
    cdp_browser.fill("#ed-ic", "9.0")
    cdp_browser.click("#view-record form[onsubmit^='savePatientRecord'] button[type='submit']")
    cdp_browser.wait_for(
        "!document.querySelector('#rec-save-btn').disabled "
        "&& typeof mState !== 'undefined' "
        "&& mState.currentRecord?.patient?.target_low === 75 "
        "&& mState.currentRecord?.patient?.target_high === 165 "
        "&& !document.querySelector('#rec-save-status').classList.contains('hidden') "
        "&& document.querySelector('#rec-save-status').textContent.includes('Salvato!')",
        timeout=10.0,
    )
    assert "Cartella clinica salvata" in cdp_browser.eval(
        "document.querySelector('#medico-notice').textContent"
    )
    assert not cdp_browser.dialogs, f"Unexpected alert dialogs: {cdp_browser.dialogs}"

    st_pat, pat = _http_json(live_server.url("/api/doctor/patients/1"))
    assert st_pat == 200
    assert pat["patient"]["target_low"] == 75
    assert pat["patient"]["target_high"] == 165
    assert pat["patient"]["carb_ratio"] == pytest.approx(9.0)

    status, dash = _http_json(live_server.url("/api/dashboard?hours=1"))
    assert status == 200
    assert dash["profile"]["target_low"] == 75
    assert dash["profile"]["target_high"] == 165
    assert dash["profile"]["carb_ratio"] == pytest.approx(9.0)

    cdp_browser.navigate(live_server.url("/"), wait_load=True)
    cdp_browser.wait_for("document.querySelector('#hero-glucose')?.textContent?.trim() !== '--'", timeout=15.0)
    cdp_browser.click('#desktop-nav [data-tab="settings"]')
    cdp_browser.wait_for("!document.querySelector('#tab-settings').classList.contains('hidden')", timeout=5.0)

    assert cdp_browser.eval("Number(document.querySelector('#prof-tlow').value)") == 75
    assert cdp_browser.eval("Number(document.querySelector('#prof-thigh').value)") == 165
    assert cdp_browser.eval("Number(document.querySelector('#prof-ic').value)") == pytest.approx(9.0)

    # Reverse sync: / Settings -> /medico
    cdp_browser.fill("#prof-tlow", "72")
    cdp_browser.fill("#prof-thigh", "172")
    cdp_browser.fill("#prof-ic", "10")
    cdp_browser.click("#profile-form button[type='submit']")
    cdp_browser.wait_for(
        "typeof state !== 'undefined' && state.profile?.target_low === 72 && state.profile?.target_high === 172",
        timeout=10.0,
    )

    cdp_browser.navigate(live_server.url("/medico"), wait_load=True)
    cdp_browser.wait_for("document.querySelectorAll('#patients-tbody tr').length >= 8", timeout=15.0)
    cdp_browser.fill("#patient-search", "Antonio Latela")
    cdp_browser.wait_for(
        "document.querySelectorAll('#patients-tbody tr').length === 1 "
        "&& document.querySelector('#patients-tbody tr').textContent.includes('Antonio Latela')",
        timeout=5.0,
    )
    cdp_browser.click("#patients-tbody tr:first-child button")
    cdp_browser.wait_for("!document.querySelector('#view-record').classList.contains('hidden')", timeout=10.0)
    assert cdp_browser.eval("Number(document.querySelector('#ed-tlow').value)") == 72
    assert cdp_browser.eval("Number(document.querySelector('#ed-thigh').value)") == 172
    assert cdp_browser.eval("Number(document.querySelector('#ed-ic').value)") == pytest.approx(10.0)
    cdp_browser.assert_clean()


@pytest.mark.browser
def test_t3_06_simulator_cohort_sync_medico(live_server, cdp_browser):
    """[T3-06] Hypoglycemia ingestion propagates to /medico Antonio Latela row, hypo alert, and cohort KPI."""
    _http_json(live_server.url("/api/profile"), method="PATCH", payload={"simulation_paused": True})
    st_base, cohort_base = _http_json(live_server.url("/api/doctor/cohort?scope=institute&days=14"))
    assert st_base == 200
    base_critical = int(cohort_base["summary"]["critical_alerts_total"])

    st_ing, _ = _http_json(
        live_server.url("/api/ingest"),
        method="POST",
        payload={"glucose": 58.0, "source": "sim_test"},
    )
    assert st_ing == 200

    # Trigger multimodal anomaly detection (POST /api/ingest & GET /api/doctor/cohort do not run it)
    st_anom, _ = _http_json(live_server.url("/api/anomalies"))
    assert st_anom == 200

    cdp_browser.clear_events()
    cdp_browser.navigate(live_server.url("/medico"), wait_load=True)
    cdp_browser.wait_for("document.querySelectorAll('#patients-tbody tr').length >= 8", timeout=15.0)

    row_info = cdp_browser.eval(
        """(() => {
            const rows = Array.from(document.querySelectorAll('#patients-tbody tr'));
            const target = rows.find(r => r.textContent.includes('Antonio Latela'));
            if (!target) return null;
            const tds = target.querySelectorAll('td');
            const dot = tds[0]?.querySelector('span.rounded-full')?.className || '';
            return {
                glucoseCell: tds[1]?.textContent?.trim() || '',
                alertCell: tds[6]?.textContent?.trim() || '',
                dotClass: dot,
                kpiCritical: document.querySelectorAll('#cohort-kpis > div')[1]?.querySelector('p.font-mono-num')?.textContent?.trim() || '',
            };
        })()"""
    )
    assert row_info is not None
    assert "58" in row_info["glucoseCell"]
    assert "Allerta Calo / Ipoglicemia" in row_info["alertCell"]
    assert "bg-rose-500" in row_info["dotClass"]
    assert int(row_info["kpiCritical"]) >= base_critical + 1
    cdp_browser.assert_clean()


@pytest.mark.browser
def test_t3_07_unit_mmol_analytics_patient_portal(live_server, cdp_browser):
    """[T3-07] Switching to mmol/L converts hero, ML cards, rate, TIR legend, and Chart.js scales."""
    cdp_browser.clear_events()
    cdp_browser.navigate(live_server.url("/"), wait_load=True)
    cdp_browser.wait_for("document.querySelector('#hero-glucose')?.textContent?.trim() !== '--'", timeout=15.0)

    # Pause periodic simulation ticks via API so settings submission has no interference
    _http_json(live_server.url("/api/profile"), method="PATCH", payload={"simulation_paused": True})

    cdp_browser.click('#desktop-nav [data-tab="settings"]')
    cdp_browser.wait_for("!document.querySelector('#tab-settings').classList.contains('hidden')", timeout=5.0)
    cdp_browser.select("#prof-unit", "mmol/L")
    cdp_browser.click("#profile-form button[type='submit']")
    cdp_browser.wait_for("typeof state !== 'undefined' && state.unit === 'mmol/L'", timeout=10.0)

    cdp_browser.click('#desktop-nav [data-tab="dashboard"]')
    cdp_browser.wait_for("document.querySelector('#hero-unit')?.textContent?.trim() === 'mmol/L'", timeout=10.0)

    hero_g = float(cdp_browser.eval("document.querySelector('#hero-glucose').textContent.trim()"))
    assert 1.0 <= hero_g <= 35.0
    assert cdp_browser.eval("document.querySelector('#card-ml-60').textContent.trim()").endswith("mmol/L")
    assert cdp_browser.eval("document.querySelector('#mini-mean').textContent.trim()").endswith("mmol/L")

    # M3 target mmol/L conversions on #hero-rate & #tir-legend
    hero_rate = cdp_browser.eval("document.querySelector('#hero-rate').textContent.trim()")
    assert "mmol/L/min" in hero_rate, f"Expected mmol/L/min rate conversion, got {hero_rate!r}"

    tir_legend = cdp_browser.eval("document.querySelector('#tir-legend').textContent")
    assert "70-180" not in tir_legend, f"TIR legend still in mg/dL: {tir_legend!r}"
    assert "3.9" in tir_legend and "10.0" in tir_legend, f"Expected mmol/L thresholds in TIR legend: {tir_legend!r}"

    cdp_browser.click('#desktop-nav [data-tab="analytics"]')
    cdp_browser.wait_for(
        "!document.querySelector('#tab-analytics').classList.contains('hidden') "
        "&& document.querySelector('#an-gmi')?.textContent?.trim() !== '--%'",
        timeout=10.0,
    )

    chart_check = cdp_browser.eval(
        """(() => {
            if (typeof Chart === 'undefined') return { chartAvailable: false };
            const mainVals = (state.charts.main?.data?.datasets?.[0]?.data || []).filter(v => v !== null && v !== undefined);
            const agpVals = (state.charts.agp?.data?.datasets?.slice(-1)?.[0]?.data || []).filter(v => v !== null && v !== undefined);
            return {
                chartAvailable: true,
                mainMax: mainVals.length ? Math.max(...mainVals) : null,
                agpMax: agpVals.length ? Math.max(...agpVals) : null,
            };
        })()"""
    )
    if chart_check["chartAvailable"]:
        assert chart_check["mainMax"] is not None and chart_check["mainMax"] < 35.0
        assert chart_check["agpMax"] is not None and chart_check["agpMax"] < 35.0

    cdp_browser.assert_clean()


@pytest.mark.browser
def test_t3_08_anomaly_ack_banner_and_context(live_server, cdp_browser):
    """[T3-08] Anomaly banner displays open anomaly in context and stays hidden after normalization + ack."""
    _http_json(live_server.url("/api/profile"), method="PATCH", payload={"simulation_paused": True})
    st_sync, _ = _http_json(
        live_server.url("/api/devices/sync"),
        method="POST",
        payload={
            "provider": "garmin",
            "stress_level": 84,
            "hrv": 21,
            "sleep_hours": 4.7,
            "sleep_score": 49,
            "heart_rate": 95,
        },
    )
    assert st_sync == 200
    st_ing, _ = _http_json(
        live_server.url("/api/ingest"),
        method="POST",
        payload={"glucose": 228.0, "source": "cgm_anom_test"},
    )
    assert st_ing == 200

    cdp_browser.clear_events()
    cdp_browser.navigate(live_server.url("/"), wait_load=True)
    cdp_browser.wait_for(
        "!document.querySelector('#anomaly-banner').classList.contains('hidden') "
        "&& document.querySelector('#anomaly-banner-title').textContent.trim() !== '--'",
        timeout=15.0,
    )

    st_ctx1, ctx1 = _http_json(live_server.url("/api/assistant/context"))
    assert st_ctx1 == 200
    assert "Anomalie Aperte" in ctx1["context"]

    # Normalize glucose and vitals BEFORE ack so detect_multimodal_anomalies() does not re-open on refreshAll()
    assert _http_json(
        live_server.url("/api/devices/sync"),
        method="POST",
        payload={
            "provider": "garmin",
            "heart_rate": 72,
            "hrv": 55,
            "stress_level": 28,
            "sleep_hours": 7.5,
            "sleep_score": 85,
        },
    )[0] == 200
    assert _http_json(
        live_server.url("/api/ingest"),
        method="POST",
        payload={"glucose": 115.0, "source": "cgm_norm"},
    )[0] == 200

    for _ in range(5):
        if cdp_browser.eval("document.querySelector('#anomaly-banner').classList.contains('hidden')"):
            break
        prev_anom_id = cdp_browser.eval("state.latestOpenAnomalyId")
        cdp_browser.click("#anomaly-banner button[onclick='ackLatestAnomaly()']")
        cdp_browser.wait_for(
            f"document.querySelector('#anomaly-banner').classList.contains('hidden') "
            f"|| (state.latestOpenAnomalyId !== null && state.latestOpenAnomalyId !== {json.dumps(prev_anom_id)})",
            timeout=10.0,
        )
    cdp_browser.wait_for(
        "document.querySelector('#anomaly-banner').classList.contains('hidden')",
        timeout=5.0,
    )

    st_a, anom_json = _http_json(live_server.url("/api/anomalies"))
    assert st_a == 200
    open_anoms = [a for a in anom_json["anomalies"] if a["status"] == "open"]
    assert open_anoms == [], f"Expected zero open anomalies after ack loop, got {open_anoms}"

    st_ctx2, ctx2 = _http_json(live_server.url("/api/assistant/context"))
    assert st_ctx2 == 200
    assert "Anomalie Aperte" not in ctx2["context"]
    cdp_browser.assert_clean()


@pytest.mark.browser
def test_t3_09_chat_stream_history_persistence_reload(live_server, mock_ollama_server, cdp_browser):
    """[T3-09] Assistant SSE stream renders response and persists chronologically across page reload."""
    expected_reply = "Consiglio personalizzato GlucoPulse: mantieni idratazione."
    user_prompt = "Come interpreti la mia glicemia attuale?"
    mock_ollama_server.set_reply(expected_reply)

    cdp_browser.clear_events()
    cdp_browser.navigate(live_server.url("/"), wait_load=True)
    cdp_browser.wait_for("document.querySelector('#hero-glucose')?.textContent?.trim() !== '--'", timeout=15.0)

    cdp_browser.click('#desktop-nav [data-tab="assistant"]')
    cdp_browser.wait_for(
        "!document.querySelector('#tab-assistant').classList.contains('hidden') "
        "&& Boolean(document.querySelector('#ollama-model-select')?.value)",
        timeout=10.0,
    )

    cdp_browser.fill("#chat-input", user_prompt)
    cdp_browser.click("#chat-send-btn")
    cdp_browser.wait_for(
        f"!document.querySelector('#chat-send-btn').disabled "
        f"&& document.querySelector('#chat-messages').textContent.includes({json.dumps(expected_reply)})",
        timeout=15.0,
    )

    # Reload and verify history restoration in chronological order
    cdp_browser.navigate(live_server.url("/"), wait_load=True)
    cdp_browser.wait_for("document.querySelector('#hero-glucose')?.textContent?.trim() !== '--'", timeout=15.0)
    cdp_browser.click('#desktop-nav [data-tab="assistant"]')
    cdp_browser.wait_for(
        f"document.querySelector('#chat-messages').textContent.includes({json.dumps(user_prompt)}) "
        f"&& document.querySelector('#chat-messages').textContent.includes({json.dumps(expected_reply)})",
        timeout=10.0,
    )

    chat_text = cdp_browser.eval("document.querySelector('#chat-messages').textContent")
    assert chat_text.index(user_prompt) < chat_text.index(expected_reply)

    st_hist, hist = _http_json(live_server.url("/api/assistant/history"))
    assert st_hist == 200
    roles = [(m["role"], m["content"]) for m in hist["messages"]]
    assert ("user", user_prompt) in roles
    assert ("assistant", expected_reply) in roles
    cdp_browser.assert_clean()


@pytest.mark.browser
def test_t3_11_device_toggle_sync_vitals_tab(live_server, cdp_browser):
    """[T3-11] Toggling Oura Ring and syncing sleep metrics updates #tab-vitals devices and vitals cards."""
    cdp_browser.clear_events()
    cdp_browser.navigate(live_server.url("/"), wait_load=True)
    cdp_browser.wait_for("document.querySelector('#hero-glucose')?.textContent?.trim() !== '--'", timeout=15.0)

    cdp_browser.click('#desktop-nav [data-tab="vitals"]')
    cdp_browser.wait_for(
        "!document.querySelector('#tab-vitals').classList.contains('hidden') "
        "&& document.querySelector('#smart-devices-grid').textContent.includes('Oura Ring')",
        timeout=10.0,
    )

    cdp_browser.click('button[data-device-action="toggle"][data-provider="oura"]')
    cdp_browser.wait_for(
        "(() => { "
        "const btn = document.querySelector('button[data-device-action=\"toggle\"][data-provider=\"oura\"]'); "
        "return btn && btn.textContent.trim() === 'Scollega' && btn.closest('.rounded-xl').textContent.includes('Connesso'); "
        "})()",
        timeout=10.0,
    )

    st_sync, _ = _http_json(
        live_server.url("/api/devices/sync"),
        method="POST",
        payload={"provider": "oura", "deep_sleep_min": 115, "sleep_score": 91},
    )
    assert st_sync == 200

    cdp_browser.navigate(live_server.url("/"), wait_load=True)
    cdp_browser.wait_for("document.querySelector('#hero-glucose')?.textContent?.trim() !== '--'", timeout=15.0)
    cdp_browser.click('#desktop-nav [data-tab="vitals"]')
    cdp_browser.wait_for(
        "document.querySelector('#vitals-cards-grid').textContent.includes('115 min') "
        "&& document.querySelector('#vitals-cards-grid').textContent.includes('91 /100')",
        timeout=10.0,
    )

    oura_card_text = cdp_browser.eval(
        "document.querySelector('button[data-device-action=\"toggle\"][data-provider=\"oura\"]').closest('.rounded-xl').textContent"
    )
    assert "Connesso" in oura_card_text
    assert "Ultimo sync:" in oura_card_text
    assert "Ultimo sync: Mai" not in oura_card_text
    cdp_browser.assert_clean()


@pytest.mark.browser
def test_t3_12_labs_meds_crud_doctor_recs_medico(live_server, mock_ollama_server, cdp_browser):
    """[T3-12] /medico labs & meds CRUD persists for Roberto Ferri (#3) and scopes #rec-ai-btn recommendation."""
    rec_text = "Piano terapeutico aggiornato per Roberto Ferri con Empagliflozin."
    mock_ollama_server.set_reply(rec_text)

    cdp_browser.clear_events()
    cdp_browser.navigate(live_server.url("/medico"), wait_load=True)
    cdp_browser.wait_for("document.querySelectorAll('#patients-tbody tr').length >= 8", timeout=15.0)

    cdp_browser.fill("#patient-search", "Roberto Ferri")
    cdp_browser.wait_for(
        "document.querySelectorAll('#patients-tbody tr').length === 1 "
        "&& document.querySelector('#patients-tbody tr').textContent.includes('Roberto Ferri')",
        timeout=5.0,
    )
    cdp_browser.click("#patients-tbody tr:first-child button")
    cdp_browser.wait_for(
        "!document.querySelector('#view-record').classList.contains('hidden') "
        "&& document.querySelector('#rec-title').textContent.includes('Roberto Ferri')",
        timeout=10.0,
    )

    cdp_browser.fill("#lab-name", "HbA1c")
    cdp_browser.fill("#lab-date", "2026-11-24")
    cdp_browser.fill("#lab-val", "8.9")
    cdp_browser.fill("#lab-unit", "%")
    cdp_browser.click("form[onsubmit='addLab(event)'] button[type='submit']")
    cdp_browser.wait_for("document.querySelector('#rec-labs-list').textContent.includes('8.9')", timeout=10.0)

    cdp_browser.fill("#med-name", "Empagliflozin (SGLT2i)")
    cdp_browser.select("#med-cat", "orale")
    cdp_browser.fill("#med-dose", "10 mg")
    cdp_browser.fill("#med-sched", "Mattina")
    cdp_browser.click("form[onsubmit='addMedication(event)'] button[type='submit']")
    cdp_browser.wait_for("document.querySelector('#rec-meds-list').textContent.includes('Empagliflozin')", timeout=10.0)

    # Reload and reopen Roberto Ferri to verify persistence in SQLite
    cdp_browser.navigate(live_server.url("/medico"), wait_load=True)
    cdp_browser.wait_for("document.querySelectorAll('#patients-tbody tr').length >= 8", timeout=15.0)
    cdp_browser.fill("#patient-search", "Roberto Ferri")
    cdp_browser.wait_for(
        "document.querySelectorAll('#patients-tbody tr').length === 1 "
        "&& document.querySelector('#patients-tbody tr').textContent.includes('Roberto Ferri')",
        timeout=5.0,
    )
    cdp_browser.click("#patients-tbody tr:first-child button")
    cdp_browser.wait_for(
        "!document.querySelector('#view-record').classList.contains('hidden') "
        "&& document.querySelector('#rec-labs-list').textContent.includes('8.9') "
        "&& document.querySelector('#rec-meds-list').textContent.includes('Empagliflozin')",
        timeout=10.0,
    )

    mock_ollama_server.requests.clear()
    cdp_browser.click("#rec-ai-btn")
    cdp_browser.wait_for(
        f"!document.querySelector('#rec-ai-btn').disabled "
        f"&& document.querySelector('#rec-ai-box').textContent.includes({json.dumps(rec_text)})",
        timeout=15.0,
    )

    llm_reqs = [r for r in mock_ollama_server.requests if r["path"] in ("/api/chat", "/api/generate")]
    assert llm_reqs, "Expected Ollama request from #rec-ai-btn"
    prompt_blob = json.dumps(llm_reqs[-1]["body"])
    assert "Roberto Ferri" in prompt_blob
    assert "8.9" in prompt_blob
    assert "Empagliflozin" in prompt_blob
    cdp_browser.assert_clean()


@pytest.mark.browser
def test_t3_13_hypo_risk_scenario_ml_risk_patient_portal(live_server, cdp_browser):
    """[T3-13] Selecting hypo_risk and triggering manual ticks lowers glucose and elevates #card-hypo-risk."""
    st_ing, _ = _http_json(
        live_server.url("/api/ingest"),
        method="POST",
        payload={"glucose": 78.0, "source": "cgm_seed"},
    )
    assert st_ing == 200
    st_pred, base_pred = _http_json(live_server.url("/api/predict?horizon=120"))
    assert st_pred == 200
    base_hypo = float(base_pred["hypo_risk_pct"])

    cdp_browser.clear_events()
    cdp_browser.navigate(live_server.url("/"), wait_load=True)
    cdp_browser.wait_for("document.querySelector('#hero-glucose')?.textContent?.trim() !== '--'", timeout=15.0)

    cdp_browser.select("#scenario-select", "hypo_risk")
    cdp_browser.wait_for("state.profile?.simulation_scenario === 'hypo_risk'", timeout=5.0)

    for _ in range(5):
        prev_ts = cdp_browser.eval("state.dashboard?.latest_reading?.timestamp")
        cdp_browser.click("button[onclick='triggerManualSim()']")
        cdp_browser.wait_for(
            f"state.dashboard?.latest_reading?.timestamp && state.dashboard.latest_reading.timestamp !== {json.dumps(prev_ts)}",
            timeout=10.0,
        )

    final_g = float(cdp_browser.eval("document.querySelector('#hero-glucose').textContent.trim()"))
    risk_txt = cdp_browser.eval("document.querySelector('#card-hypo-risk').textContent.trim()")
    final_hypo = float(risk_txt.rstrip("%"))

    assert final_g < 78.0
    assert final_hypo > base_hypo or final_hypo >= 25.0
    assert cdp_browser.eval("Boolean(document.querySelector('#mainGlucoseChart'))") is True
    cdp_browser.assert_clean()


@pytest.mark.browser
def test_t3_14_ollama_offline_patient_and_doctor_portals(live_server_factory, offline_ollama_url, cdp_browser):
    """[T3-14] Unreachable Ollama keeps / and /medico clean, leaves zero orphan msgs, shows offline warning, and renders fallbacks."""
    srv = live_server_factory(ollama_url=offline_ollama_url)
    st_m, models_data = _http_json(srv.url("/api/ollama/models"))
    assert st_m == 200
    assert models_data["available"] is False

    # Patient portal /
    cdp_browser.clear_events()
    cdp_browser.navigate(srv.url("/"), wait_load=True)
    cdp_browser.wait_for("document.querySelector('#hero-glucose')?.textContent?.trim() !== '--'", timeout=15.0)

    cdp_browser.click('#desktop-nav [data-tab="assistant"]')
    cdp_browser.wait_for(
        "!document.querySelector('#tab-assistant').classList.contains('hidden') "
        "&& !document.querySelector('#ollama-model-select').textContent.includes('Caricamento modelli')",
        timeout=10.0,
    )
    sel_val = cdp_browser.eval("document.querySelector('#ollama-model-select').value")
    assert sel_val == ""
    assert cdp_browser.eval(
        "!document.querySelector('#ollama-status-badge').classList.contains('hidden') "
        "&& document.querySelector('#ollama-status-badge').offsetParent !== null"
    ) is True
    assert "Offline" in cdp_browser.eval("document.querySelector('#ollama-status-badge').innerText")

    cdp_browser.fill("#chat-input", "Messaggio con Ollama offline")
    cdp_browser.click("#chat-send-btn")
    cdp_browser.wait_for(
        "!document.querySelector('#chat-send-btn').disabled "
        "&& !document.querySelector('#app-toast').classList.contains('hidden') "
        "&& document.querySelector('#app-toast').textContent.includes('Ollama offline')",
        timeout=10.0,
    )

    st_h, hist = _http_json(srv.url("/api/assistant/history"))
    assert st_h == 200
    assert hist["messages"] == []
    cdp_browser.assert_clean()

    # Doctor portal /medico
    cdp_browser.clear_events()
    cdp_browser.navigate(srv.url("/medico"), wait_load=True)
    cdp_browser.wait_for("document.querySelectorAll('#patients-tbody tr').length >= 8", timeout=15.0)

    cdp_browser.click("#patients-tbody tr:first-child button")
    cdp_browser.wait_for("!document.querySelector('#view-record').classList.contains('hidden')", timeout=10.0)
    assert cdp_browser.eval("document.querySelector('#rec-ollama-status').offsetParent !== null") is True
    assert "Offline" in cdp_browser.eval("document.querySelector('#rec-ollama-status').innerText")
    assert cdp_browser.eval("document.querySelector('#rec-ollama-model').value") == ""

    cdp_browser.click("#rec-ai-btn")
    cdp_browser.wait_for(
        "!document.querySelector('#rec-ai-btn').disabled "
        "&& document.querySelector('#rec-ai-box').textContent.includes('Sintesi Clinica Automatica')",
        timeout=15.0,
    )

    cdp_browser.click("#med-tab-ai")
    cdp_browser.wait_for("!document.querySelector('#view-ai').classList.contains('hidden')", timeout=5.0)
    assert cdp_browser.eval("document.querySelector('#ai-ollama-model').value") == ""
    assert cdp_browser.eval(
        "!document.querySelector('#ai-offline-banner').classList.contains('hidden') "
        "&& document.querySelector('#ai-offline-banner').offsetParent !== null"
    ) is True
    assert cdp_browser.eval("document.querySelector('#ai-ollama-status').offsetParent !== null") is True
    assert "Offline" in cdp_browser.eval("document.querySelector('#ai-ollama-status').innerText")

    cdp_browser.fill("#med-chat-input", "Verifica offline SSE")
    cdp_browser.click("#med-chat-btn")
    cdp_browser.wait_for(
        "!document.querySelector('#med-chat-btn').disabled "
        "&& !document.querySelector('#medico-notice').classList.contains('hidden') "
        "&& document.querySelector('#medico-notice').textContent.includes('Ollama offline')",
        timeout=10.0,
    )
    assert "Errore connessione Ollama" not in cdp_browser.eval(
        "document.querySelector('#med-chat-messages').textContent"
    )
    cdp_browser.assert_clean()

    st_sse, sse_frames = _http_sse(
        srv.url("/api/doctor/chat/stream"),
        payload={"model": "gemma4:31b-cloud", "message": "Verifica offline SSE"},
    )
    assert st_sse == 200
    assert sse_frames, "Expected SSE frames from /api/doctor/chat/stream when Ollama is offline"
    assert any("error" in frame for frame in sse_frames), f"Expected SSE error frame, got {sse_frames}"
    assert sse_frames[-1].get("done") is True
