"""Tier 4 Opaque-Box Real-World Clinical & Stakeholder Showcase Scenarios (8 scenarios: T4-01 .. T4-08)."""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
APP_DIR = REPO_ROOT / "app"
IOS_ROOT = REPO_ROOT / "ios" / "GlucoPulse"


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


def _http_status(url: str, timeout: float = 10.0) -> int:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    req = urllib.request.Request(url, method="GET")
    with opener.open(req, timeout=timeout) as resp:
        return int(resp.status)


def _parse_sse_frames(raw_text: str) -> list[dict[str, Any]]:
    frames: list[dict[str, Any]] = []
    for raw_line in raw_text.splitlines():
        line = raw_line.strip()
        if line.startswith("data: "):
            frames.append(json.loads(line[6:].strip()))
    return frames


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


# =============================================================================
# T4-01 .. T4-08: End-to-End Clinical & Showcase User Journeys
# =============================================================================


@pytest.mark.browser
def test_t4_01_post_prandial_hyperglycemia_and_coaching(live_server, mock_ollama_server, cdp_browser):
    """[T4-01] Acute post-prandial hyperglycemia logging, ML hyper risk, and Ollama pre-bolus coaching on /."""
    coaching_reply = (
        "Picco post-prandiale a 238 mg/dL rilevato: con COB e IOB attivi, "
        "considera un pre-bolo anticipato di 15 minuti per i pasti ad alto indice glicemico."
    )
    mock_ollama_server.set_reply(coaching_reply)

    cdp_browser.clear_events()
    cdp_browser.navigate(live_server.url("/"), wait_load=True)
    cdp_browser.wait_for("document.querySelector('#hero-glucose')?.textContent?.trim() !== '--'", timeout=15.0)
    _http_json(live_server.url("/api/profile"), method="PATCH", payload={"simulation_paused": True})

    # 1. Log high-GI meal via Quick Log modal
    cdp_browser.click("button[onclick=\"openLogModal('meal')\"]")
    cdp_browser.wait_for("!document.querySelector('#log-modal').classList.contains('hidden')", timeout=5.0)
    cdp_browser.fill("#modal-form input[name='title']", "Risotto e Dolce")
    cdp_browser.fill("#modal-form input[name='carbs']", "90")
    cdp_browser.select("#modal-form select[name='glycemic_index']", "high")
    cdp_browser.click("#modal-form button[type='submit']")
    cdp_browser.wait_for("document.querySelector('#log-modal').classList.contains('hidden')", timeout=10.0)

    # 2. Log rapid insulin bolus via Quick Log modal
    cdp_browser.click("button[onclick=\"openLogModal('insulin')\"]")
    cdp_browser.wait_for("!document.querySelector('#log-modal').classList.contains('hidden')", timeout=5.0)
    cdp_browser.fill("#modal-form input[name='title']", "Bolo Pre-Pasto")
    cdp_browser.fill("#modal-form input[name='insulin_units']", "6.0")
    cdp_browser.select("#modal-form select[name='insulin_type']", "rapid")
    cdp_browser.click("#modal-form button[type='submit']")
    cdp_browser.wait_for("document.querySelector('#log-modal').classList.contains('hidden')", timeout=10.0)

    # 3. Log elevated post-meal glucose via Quick Log modal
    cdp_browser.click("button[onclick=\"openLogModal('reading')\"]")
    cdp_browser.wait_for("!document.querySelector('#log-modal').classList.contains('hidden')", timeout=5.0)
    cdp_browser.fill("#modal-form input[name='glucose']", "238")
    cdp_browser.click("#modal-form button[type='submit']")
    cdp_browser.wait_for(
        "document.querySelector('#log-modal').classList.contains('hidden') "
        "&& document.querySelector('#hero-glucose').textContent.trim() === '238'",
        timeout=10.0,
    )

    assert "Alto" in cdp_browser.eval("document.querySelector('#cgm-status-badge').textContent")
    assert float(cdp_browser.eval("document.querySelector('#card-cob').textContent.trim()")) > 0.0
    assert float(cdp_browser.eval("document.querySelector('#card-iob').textContent.trim()")) > 0.0
    events_txt = cdp_browser.eval("document.querySelector('#recent-events-list').textContent")
    assert "Risotto e Dolce" in events_txt
    assert "Bolo Pre-Pasto" in events_txt
    hyper_pct = float(cdp_browser.eval("document.querySelector('#card-hyper-risk').textContent.trim().replace('%','')"))
    assert hyper_pct > 0.0

    # 4. Ask GlucoAI for pre-bolus coaching with live clinical context
    mock_ollama_server.requests.clear()
    cdp_browser.click('#desktop-nav [data-tab="assistant"]')
    cdp_browser.wait_for(
        "!document.querySelector('#tab-assistant').classList.contains('hidden') "
        "&& Boolean(document.querySelector('#ollama-model-select')?.value)",
        timeout=10.0,
    )
    cdp_browser.fill("#chat-input", "Quando fare il pre-bolo dopo questo picco post-prandiale?")
    cdp_browser.click("#chat-send-btn")
    cdp_browser.wait_for(
        f"!document.querySelector('#chat-send-btn').disabled "
        f"&& document.querySelector('#chat-messages').textContent.includes({json.dumps(coaching_reply)})",
        timeout=15.0,
    )

    chat_reqs = [r for r in mock_ollama_server.requests if r["path"] in ("/api/chat", "/api/generate")]
    assert chat_reqs
    ctx_blob = json.dumps(chat_reqs[-1]["body"])
    assert "238" in ctx_blob
    assert "IOB" in ctx_blob and "COB" in ctx_blob
    cdp_browser.assert_clean()


@pytest.mark.browser
def test_t4_02_wearable_stress_sleep_anomaly_loop(live_server, mock_ollama_server, cdp_browser):
    """[T4-02] Wearable stress/sleep anomaly simulation -> banner -> Ask LLM -> normalize & acknowledge."""
    anom_question = "Ho notato stress elevato (82/100) e sonno ridotto (4.8h) con glicemia a 218: hai saltato il riposo?"
    mock_ollama_server.set_reply(anom_question)

    cdp_browser.clear_events()
    cdp_browser.navigate(live_server.url("/"), wait_load=True)
    cdp_browser.wait_for("document.querySelector('#hero-glucose')?.textContent?.trim() !== '--'", timeout=15.0)
    _http_json(live_server.url("/api/profile"), method="PATCH", payload={"simulation_paused": True})

    cdp_browser.click('#desktop-nav [data-tab="vitals"]')
    cdp_browser.wait_for("!document.querySelector('#tab-vitals').classList.contains('hidden')", timeout=5.0)

    cdp_browser.click("button[onclick='simulateWearableAnomaly()']")
    cdp_browser.wait_for(
        "document.querySelector('#vitals-cards-grid').textContent.includes('96') "
        "&& document.querySelector('#vitals-cards-grid').textContent.includes('82') "
        "&& document.querySelector('#anomalies-list').textContent.includes('Aperta')",
        timeout=15.0,
    )

    cdp_browser.click('#desktop-nav [data-tab="dashboard"]')
    cdp_browser.wait_for(
        "!document.querySelector('#anomaly-banner').classList.contains('hidden')",
        timeout=10.0,
    )

    cdp_browser.click("#anomaly-ask-btn")
    cdp_browser.wait_for(
        "!document.querySelector('#tab-assistant').classList.contains('hidden') "
        f"&& document.querySelector('#chat-messages').textContent.includes({json.dumps(anom_question)})",
        timeout=15.0,
    )

    # Normalize glucose and vitals so ackLatestAnomaly() does not immediately re-open the anomaly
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

    cdp_browser.click('#desktop-nav [data-tab="dashboard"]')
    cdp_browser.eval("refreshAll()")
    cdp_browser.wait_for("document.querySelector('#hero-glucose').textContent.trim() === '115'", timeout=10.0)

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
    cdp_browser.wait_for("document.querySelector('#anomaly-banner').classList.contains('hidden')", timeout=5.0)

    st_a, anom_json = _http_json(live_server.url("/api/anomalies"))
    assert st_a == 200
    open_anoms = [a for a in anom_json["anomalies"] if a["status"] == "open"]
    assert open_anoms == [], f"Expected zero open anomalies after ack loop, got {open_anoms}"
    open_types = {a["anomaly_type"] for a in open_anoms}
    assert "stress_hyperglycemia" not in open_types
    cdp_browser.assert_clean()


@pytest.mark.browser
def test_t4_03_nocturnal_hypo_prevention_and_doctor_intervention(live_server, mock_ollama_server, cdp_browser):
    """[T4-03] Nightscout nocturnal hypo (56 DoubleDown) -> /medico doctor adjustment -> / patient sync."""
    advice = "Ipoglicemia notturna severa: ridurre basale a 16 U e allentare rapporto I:C a 1:12.5."
    mock_ollama_server.set_reply(advice)
    _http_json(live_server.url("/api/profile"), method="PATCH", payload={"simulation_paused": True})

    st_ns, ns_json = _http_json(
        live_server.url("/api/v1/entries"),
        method="POST",
        payload={"sgv": 56, "direction": "DoubleDown", "device": "Nightscout_Nocturnal"},
    )
    assert st_ns == 200 and ns_json["ingested"] == 1

    cdp_browser.clear_events()
    cdp_browser.navigate(live_server.url("/medico"), wait_load=True)
    cdp_browser.wait_for("document.querySelectorAll('#patients-tbody tr').length >= 8", timeout=15.0)

    row_check = cdp_browser.eval(
        """(() => {
            const tr = Array.from(document.querySelectorAll('#patients-tbody tr'))
                .find(r => r.textContent.includes('Antonio Latela'));
            if (!tr) return null;
            return {
                text: tr.textContent,
                dotClass: tr.querySelector('span.rounded-full')?.className || '',
            };
        })()"""
    )
    assert row_check is not None
    assert "56" in row_check["text"]
    assert "⇊" in row_check["text"]
    assert "bg-rose-500" in row_check["dotClass"]

    cdp_browser.click("button[onclick*='openPatientRecord(1)']")
    cdp_browser.wait_for(
        "!document.querySelector('#view-record').classList.contains('hidden') "
        "&& document.querySelector('#rec-title').textContent.includes('Antonio Latela')",
        timeout=10.0,
    )
    assert cdp_browser.eval("document.querySelector('#rec-alerts-box').children.length") >= 1
    assert cdp_browser.eval("document.querySelector('#rec-cdss-cards').children.length") >= 1

    cdp_browser.click("#rec-ai-btn")
    cdp_browser.wait_for(
        f"!document.querySelector('#rec-ai-btn').disabled "
        f"&& document.querySelector('#rec-ai-box').textContent.includes({json.dumps(advice)})",
        timeout=15.0,
    )

    cdp_browser.fill("#ed-ic", "12.5")
    cdp_browser.fill("#ed-basal", "16")
    cdp_browser.click("#view-record form[onsubmit^='savePatientRecord'] button[type='submit']")
    cdp_browser.wait_for(
        "!document.querySelector('#rec-save-btn').disabled "
        "&& typeof mState !== 'undefined' "
        "&& Number(mState.currentRecord?.patient?.carb_ratio) === 12.5 "
        "&& Number(mState.currentRecord?.patient?.basal_units) === 16 "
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
    assert pat["patient"]["carb_ratio"] == pytest.approx(12.5)
    assert pat["patient"]["basal_units"] == pytest.approx(16.0)

    # Verify live patient portal reflects Nightscout hypo, alert banner, and adjusted I:C
    cdp_browser.navigate(live_server.url("/"), wait_load=True)
    cdp_browser.wait_for("document.querySelector('#hero-glucose')?.textContent?.trim() !== '--'", timeout=15.0)
    assert cdp_browser.eval("document.querySelector('#hero-glucose').textContent.trim()") == "56"
    assert cdp_browser.eval("document.querySelector('#hero-arrow').textContent.trim()") == "⇊"
    assert cdp_browser.eval("!document.querySelector('#anomaly-banner').classList.contains('hidden')") is True

    cdp_browser.click('#desktop-nav [data-tab="settings"]')
    cdp_browser.wait_for("!document.querySelector('#tab-settings').classList.contains('hidden')", timeout=5.0)
    assert cdp_browser.eval("Number(document.querySelector('#prof-ic').value)") == pytest.approx(12.5)
    cdp_browser.assert_clean()


@pytest.mark.browser
def test_t4_04_endocrinologist_morning_triage_cohort(live_server, mock_ollama_server, cdp_browser):
    """[T4-04] Endocrinologist morning triage: cohort KPIs, scope toggle, status filter, search, and AI chat."""
    triage_reply = "Priorità mattutina: Lorenzo De Luca e Roberto Ferri mostrano TAR elevato e GRI alto."
    mock_ollama_server.set_reply(triage_reply)

    cdp_browser.clear_events()
    cdp_browser.navigate(live_server.url("/medico"), wait_load=True)
    cdp_browser.wait_for("document.querySelectorAll('#patients-tbody tr').length >= 8", timeout=15.0)

    gri_values = cdp_browser.eval(
        "Array.from(document.querySelectorAll('#patients-tbody tr')).map(tr => "
        "Number(tr.querySelectorAll('td')[4]?.querySelector('span')?.textContent?.trim()))"
    )
    assert len(gri_values) >= 8 and all(type(v) in (int, float) for v in gri_values), (
        f"Expected numeric GRI column values, got {gri_values}"
    )
    assert all(gri_values[i] >= gri_values[i + 1] for i in range(len(gri_values) - 1)), (
        f"Expected cohort rows sorted descending by GRI, got {gri_values}"
    )

    assert cdp_browser.eval("document.querySelectorAll('#cohort-kpis > div').length") == 6
    assert cdp_browser.eval("document.querySelectorAll('#gri-zone-badges > span').length") >= 1

    # Scope toggle: my_patients (Dr.ssa Elena Conti -> 4 patients) vs institute (8 patients)
    cdp_browser.click("#scope-mine")
    cdp_browser.wait_for(
        "document.querySelector('#cohort-heading').textContent.includes('Elena Conti') "
        "&& document.querySelectorAll('#patients-tbody tr').length === 4",
        timeout=10.0,
    )
    cdp_browser.click("#scope-inst")
    cdp_browser.wait_for("document.querySelectorAll('#patients-tbody tr').length === 8", timeout=10.0)

    # Filter critical patients and search specific patient
    cdp_browser.select("#patient-filter", "critical")
    crit_dots = cdp_browser.eval(
        "Array.from(document.querySelectorAll('#patients-tbody tr span.rounded-full')).map(s => s.className)"
    )
    assert len(crit_dots) >= 1 and all("bg-rose-500" in c for c in crit_dots)

    cdp_browser.select("#patient-filter", "all")
    cdp_browser.fill("#patient-search", "Lorenzo")
    cdp_browser.wait_for("document.querySelectorAll('#patients-tbody tr').length === 1", timeout=5.0)
    assert "Lorenzo De Luca" in cdp_browser.eval("document.querySelector('#patients-tbody tr').textContent")
    cdp_browser.fill("#patient-search", "")

    # Physician AI Assistant view
    cdp_browser.click("#med-tab-ai")
    cdp_browser.wait_for(
        "!document.querySelector('#view-ai').classList.contains('hidden') "
        "&& Boolean(document.querySelector('#ai-ollama-model')?.value)",
        timeout=10.0,
    )
    cdp_browser.fill("#med-chat-input", "Quali pazienti della coorte hanno priorità critica oggi?")
    cdp_browser.click("#med-chat-btn")
    cdp_browser.wait_for(
        f"!document.querySelector('#med-chat-btn').disabled "
        f"&& document.querySelector('#med-chat-messages').textContent.includes({json.dumps(triage_reply)})",
        timeout=15.0,
    )
    cdp_browser.assert_clean()


@pytest.mark.browser
def test_t4_05_t2d_regimen_escalation_and_lab_tracking(live_server, mock_ollama_server, cdp_browser):
    """[T4-05] T2D regimen escalation on Lorenzo De Luca (#5): lab + Semaglutide updates CDSS & persists."""
    esc_reply = "Avvio Semaglutide appropriato per Lorenzo De Luca dato HbA1c 9.1% e TAR elevato."
    mock_ollama_server.set_reply(esc_reply)

    cdp_browser.clear_events()
    cdp_browser.navigate(live_server.url("/medico"), wait_load=True)
    cdp_browser.wait_for("document.querySelectorAll('#patients-tbody tr').length >= 8", timeout=15.0)

    cdp_browser.fill("#patient-search", "Lorenzo De Luca")
    cdp_browser.wait_for(
        "document.querySelectorAll('#patients-tbody tr').length === 1 "
        "&& document.querySelector('#patients-tbody tr').textContent.includes('Lorenzo De Luca')",
        timeout=5.0,
    )
    cdp_browser.click("#patients-tbody tr:first-child button")
    cdp_browser.wait_for(
        "!document.querySelector('#view-record').classList.contains('hidden') "
        "&& document.querySelector('#rec-title').textContent.includes('Lorenzo De Luca')",
        timeout=10.0,
    )

    assert "Valutare Aggiunta GLP-1 RA o SGLT2-inibitore" in cdp_browser.eval(
        "document.querySelector('#rec-cdss-cards').textContent"
    )

    cdp_browser.fill("#lab-name", "HbA1c")
    cdp_browser.fill("#lab-date", "2026-11-24")
    cdp_browser.fill("#lab-val", "9.1")
    cdp_browser.fill("#lab-unit", "%")
    cdp_browser.click("form[onsubmit='addLab(event)'] button[type='submit']")
    cdp_browser.wait_for("document.querySelector('#rec-labs-list').textContent.includes('9.1')", timeout=10.0)

    cdp_browser.fill("#med-name", "Semaglutide")
    cdp_browser.select("#med-cat", "altro")
    cdp_browser.fill("#med-dose", "0.5 mg")
    cdp_browser.fill("#med-sched", "1x/settimana")
    cdp_browser.click("form[onsubmit='addMedication(event)'] button[type='submit']")
    cdp_browser.wait_for(
        "document.querySelector('#rec-meds-list').textContent.includes('Semaglutide') "
        "&& !document.querySelector('#rec-cdss-cards').textContent.includes('Valutare Aggiunta GLP-1 RA o SGLT2-inibitore')",
        timeout=10.0,
    )

    # Reload and verify persistence
    cdp_browser.navigate(live_server.url("/medico"), wait_load=True)
    cdp_browser.wait_for("document.querySelectorAll('#patients-tbody tr').length >= 8", timeout=15.0)
    cdp_browser.fill("#patient-search", "Lorenzo De Luca")
    cdp_browser.wait_for(
        "document.querySelectorAll('#patients-tbody tr').length === 1 "
        "&& document.querySelector('#patients-tbody tr').textContent.includes('Lorenzo De Luca')",
        timeout=5.0,
    )
    cdp_browser.click("#patients-tbody tr:first-child button")
    cdp_browser.wait_for(
        "!document.querySelector('#view-record').classList.contains('hidden') "
        "&& document.querySelector('#rec-labs-list').textContent.includes('9.1') "
        "&& document.querySelector('#rec-meds-list').textContent.includes('Semaglutide')",
        timeout=10.0,
    )
    assert "Valutare Aggiunta GLP-1 RA o SGLT2-inibitore" not in cdp_browser.eval(
        "document.querySelector('#rec-cdss-cards').textContent"
    )

    mock_ollama_server.requests.clear()
    cdp_browser.click("#rec-ai-btn")
    cdp_browser.wait_for(
        f"!document.querySelector('#rec-ai-btn').disabled "
        f"&& document.querySelector('#rec-ai-box').textContent.includes({json.dumps(esc_reply)})",
        timeout=15.0,
    )
    llm_reqs = [r for r in mock_ollama_server.requests if r["path"] in ("/api/chat", "/api/generate")]
    assert llm_reqs
    blob = json.dumps(llm_reqs[-1]["body"])
    assert "Lorenzo De Luca" in blob
    assert "Semaglutide" in blob
    cdp_browser.assert_clean()


@pytest.mark.browser
def test_t4_06_international_unit_switch_showcase(live_server, cdp_browser):
    """[T4-06] Full mg/dL <-> mmol/L round-trip with dirty-form polling resilience, reload persistence, and analytics."""
    cdp_browser.clear_events()
    cdp_browser.navigate(live_server.url("/"), wait_load=True)
    cdp_browser.wait_for("document.querySelector('#hero-glucose')?.textContent?.trim() !== '--'", timeout=15.0)
    _http_json(live_server.url("/api/profile"), method="PATCH", payload={"simulation_paused": True})

    # Pause sim so numeric reading stays deterministic across conversion comparison
    mg_val = float(cdp_browser.eval("document.querySelector('#hero-glucose').textContent.trim()"))
    assert mg_val > 35.0

    # Dirty-form resilience: change #prof-unit and trigger refreshAll() BEFORE clicking save
    cdp_browser.click('#desktop-nav [data-tab="settings"]')
    cdp_browser.wait_for("!document.querySelector('#tab-settings').classList.contains('hidden')", timeout=5.0)
    cdp_browser.select("#prof-unit", "mmol/L")
    cdp_browser.eval("refreshAll()")
    assert cdp_browser.eval("document.querySelector('#prof-unit').value") == "mmol/L", (
        "refreshAll() polling overwrote unsaved #prof-unit selection in Settings"
    )

    cdp_browser.click("#profile-form button[type='submit']")
    cdp_browser.wait_for("typeof state !== 'undefined' && state.unit === 'mmol/L'", timeout=10.0)

    cdp_browser.click('#desktop-nav [data-tab="dashboard"]')
    cdp_browser.wait_for("document.querySelector('#hero-unit').textContent.trim() === 'mmol/L'", timeout=10.0)
    mmol_val = float(cdp_browser.eval("document.querySelector('#hero-glucose').textContent.trim()"))
    assert mmol_val == pytest.approx(mg_val / 18.0182, abs=0.2)
    assert "mmol/L/min" in cdp_browser.eval("document.querySelector('#hero-rate').textContent")
    assert "70-180" not in cdp_browser.eval("document.querySelector('#tir-legend').textContent")

    # Reload persistence + Analytics tab in mmol/L
    cdp_browser.navigate(live_server.url("/"), wait_load=True)
    cdp_browser.wait_for("document.querySelector('#hero-unit')?.textContent?.trim() === 'mmol/L'", timeout=15.0)
    cdp_browser.click('#desktop-nav [data-tab="analytics"]')
    cdp_browser.wait_for(
        "!document.querySelector('#tab-analytics').classList.contains('hidden') "
        "&& document.querySelector('#an-gmi')?.textContent?.trim() !== '--%'",
        timeout=10.0,
    )
    assert cdp_browser.eval("document.querySelector('#an-a1c-90').textContent.trim()") != "--%"
    assert cdp_browser.eval("document.querySelectorAll('#patterns-grid > div').length") >= 1

    agp_check = cdp_browser.eval(
        """(() => {
            if (typeof Chart === 'undefined') return { chartAvailable: false };
            const vals = (state.charts.agp?.data?.datasets?.slice(-1)?.[0]?.data || []).filter(v => v !== null);
            return { chartAvailable: true, agpMax: vals.length ? Math.max(...vals) : null, hasA1c: Boolean(state.charts.a1c) };
        })()"""
    )
    if agp_check["chartAvailable"]:
        assert agp_check["agpMax"] is not None and agp_check["agpMax"] < 35.0
        assert agp_check["hasA1c"] is True

    # Round-trip back to mg/dL
    cdp_browser.click('#desktop-nav [data-tab="settings"]')
    cdp_browser.wait_for("!document.querySelector('#tab-settings').classList.contains('hidden')", timeout=5.0)
    cdp_browser.select("#prof-unit", "mg/dL")
    cdp_browser.click("#profile-form button[type='submit']")
    cdp_browser.wait_for("typeof state !== 'undefined' && state.unit === 'mg/dL'", timeout=10.0)

    cdp_browser.click('#desktop-nav [data-tab="dashboard"]')
    cdp_browser.wait_for("document.querySelector('#hero-unit').textContent.trim() === 'mg/dL'", timeout=10.0)
    assert float(cdp_browser.eval("document.querySelector('#hero-glucose').textContent.trim()")) > 35.0
    cdp_browser.assert_clean()


@pytest.mark.browser
def test_t4_07_offline_resilient_conference_demo(live_server_factory, offline_ollama_url, cdp_browser):
    """[T4-07] Live conference demo resilience across / and /medico with Ollama unreachable."""
    srv = live_server_factory(ollama_url=offline_ollama_url)

    # 1. Patient portal / across all operational tabs
    cdp_browser.clear_events()
    cdp_browser.navigate(srv.url("/"), wait_load=True)
    cdp_browser.wait_for("document.querySelector('#hero-glucose')?.textContent?.trim() !== '--'", timeout=15.0)

    prev_ts = cdp_browser.eval("state.dashboard?.latest_reading?.timestamp")
    cdp_browser.click("button[onclick='triggerManualSim()']")
    cdp_browser.wait_for(
        f"state.dashboard?.latest_reading?.timestamp && state.dashboard.latest_reading.timestamp !== {json.dumps(prev_ts)}",
        timeout=10.0,
    )

    cdp_browser.click('#desktop-nav [data-tab="analytics"]')
    cdp_browser.wait_for("document.querySelector('#an-gmi')?.textContent?.trim() !== '--%'", timeout=10.0)
    assert cdp_browser.eval("document.querySelectorAll('#patterns-grid > div').length") >= 1

    cdp_browser.click('#desktop-nav [data-tab="vitals"]')
    cdp_browser.wait_for("document.querySelectorAll('#smart-devices-grid > div').length === 4", timeout=10.0)
    assert cdp_browser.eval("document.querySelectorAll('#vitals-cards-grid > div').length") >= 8

    cdp_browser.click('#desktop-nav [data-tab="assistant"]')
    cdp_browser.wait_for(
        "!document.querySelector('#tab-assistant').classList.contains('hidden') "
        "&& !document.querySelector('#ollama-model-select').textContent.includes('Caricamento modelli')",
        timeout=10.0,
    )
    assert cdp_browser.eval("document.querySelector('#ollama-model-select').value") == ""
    assert cdp_browser.eval(
        "!document.querySelector('#ollama-status-badge').classList.contains('hidden') "
        "&& document.querySelector('#ollama-status-badge').offsetParent !== null"
    ) is True
    assert "Offline" in cdp_browser.eval("document.querySelector('#ollama-status-badge').innerText")
    cdp_browser.fill("#chat-input", "Test demo offline")
    cdp_browser.click("#chat-send-btn")
    cdp_browser.wait_for(
        "!document.querySelector('#chat-send-btn').disabled "
        "&& !document.querySelector('#app-toast').classList.contains('hidden') "
        "&& document.querySelector('#app-toast').textContent.includes('Ollama offline')",
        timeout=10.0,
    )
    assert _http_json(srv.url("/api/assistant/history"))[1]["messages"] == []
    cdp_browser.assert_clean()

    # 2. Doctor portal /medico cohort + offline warning + recommendation fallback + offline chat guard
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

    cdp_browser.fill("#med-chat-input", "Stato coorte offline")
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
        payload={"model": "gemma4:31b-cloud", "message": "Stato coorte offline"},
    )
    assert st_sse == 200
    assert sse_frames, "Expected SSE frames from /api/doctor/chat/stream when Ollama is offline"
    assert any("error" in frame for frame in sse_frames), f"Expected SSE error frame, got {sse_frames}"
    assert sse_frames[-1].get("done") is True


@pytest.mark.browser
@pytest.mark.ios
def test_t4_08_full_cross_portal_ios_ecosystem_and_r3_compliance(live_server, mock_ollama_server, cdp_browser):
    """[T4-08] iPhone QuickLog + HealthKit + Nightscout -> / -> /medico live propagation + iOS & R3 compliance."""
    _http_json(live_server.url("/api/profile"), method="PATCH", payload={"simulation_paused": True})
    # Part A: Simulated iOS QuickLogSheet + HealthKitManager + Nightscout Bridge
    assert _http_json(
        live_server.url("/api/events"),
        method="POST",
        payload={"event_type": "meal", "title": "Cena Showcase iOS", "carbs": 55, "insulin_units": 0, "duration_min": 0},
    )[0] == 200
    assert _http_json(
        live_server.url("/api/events"),
        method="POST",
        payload={"event_type": "insulin", "title": "Bolo Pre-Cena iOS", "carbs": 0, "insulin_units": 5.5, "duration_min": 0},
    )[0] == 200
    assert _http_json(
        live_server.url("/api/ingest"),
        method="POST",
        payload={"glucose": 168.0, "source": "ios_manual"},
    )[0] == 200
    assert _http_json(
        live_server.url("/api/ingest"),
        method="POST",
        payload={"glucose": 172.0, "source": "apple_healthkit"},
    )[0] == 200
    assert _http_json(
        live_server.url("/api/devices/sync"),
        method="POST",
        payload={
            "provider": "apple_watch",
            "heart_rate": 84,
            "hrv": 41,
            "steps": 6420,
            "active_calories": 380,
            "sleep_hours": 7.1,
        },
    )[0] == 200
    st_ns, ns_res = _http_json(
        live_server.url("/api/v1/entries"),
        method="POST",
        payload={"sgv": 179.0, "direction": "FortyFiveUp", "device": "xDrip_iOS_Bridge"},
    )
    assert st_ns == 200 and ns_res["ingested"] == 1

    # Patient Portal (/) propagation
    cdp_browser.clear_events()
    cdp_browser.navigate(live_server.url("/"), wait_load=True)
    cdp_browser.wait_for(
        "document.querySelector('#hero-glucose')?.textContent?.trim() === '179' "
        "&& document.querySelector('#card-ml-60')?.textContent?.trim() !== '--' "
        "&& Boolean(document.querySelector('#mainGlucoseChart'))",
        timeout=15.0,
    )
    assert cdp_browser.eval("document.querySelector('#hero-arrow').textContent.trim()") == "↗"
    ev_text = cdp_browser.eval("document.querySelector('#recent-events-list').textContent")
    assert "Cena Showcase iOS" in ev_text and "Bolo Pre-Cena iOS" in ev_text
    steps_text = cdp_browser.eval("document.querySelector('#mini-steps').textContent.trim()")
    assert "6.420" in steps_text or "6420" in steps_text

    cdp_browser.click('#desktop-nav [data-tab="vitals"]')
    cdp_browser.wait_for(
        "document.querySelector('#vitals-cards-grid').textContent.includes('84') "
        "&& document.querySelector('#vitals-cards-grid').textContent.includes('41') "
        "&& document.querySelector('#vitals-cards-grid').textContent.includes('7.1')",
        timeout=10.0,
    )
    assert "Connesso" in cdp_browser.eval("document.querySelector('#smart-devices-grid').textContent")
    cdp_browser.assert_clean()

    # Doctor Backoffice (/medico) propagation
    cdp_browser.clear_events()
    cdp_browser.navigate(live_server.url("/medico"), wait_load=True)
    cdp_browser.wait_for("document.querySelectorAll('#patients-tbody tr').length >= 8", timeout=15.0)

    antonio_row = cdp_browser.eval(
        """(() => {
            const tr = Array.from(document.querySelectorAll('#patients-tbody tr'))
                .find(r => r.textContent.includes('Antonio Latela'));
            return tr ? tr.textContent : null;
        })()"""
    )
    assert antonio_row is not None
    assert "(LIVE)" in antonio_row and "179" in antonio_row and "↗" in antonio_row

    cdp_browser.click("button[onclick*='openPatientRecord(1)']")
    cdp_browser.wait_for(
        "!document.querySelector('#view-record').classList.contains('hidden') "
        "&& document.querySelector('#rec-title').textContent.includes('Antonio Latela')",
        timeout=10.0,
    )
    assert cdp_browser.eval("!document.querySelector('#rec-live-badge').classList.contains('hidden')") is True
    sensor_text = cdp_browser.eval("document.querySelector('#rec-sensor-grid').textContent")
    assert "179 ↗" in sensor_text
    assert "84 / 41" in sensor_text
    assert "7.1h" in sensor_text

    canvas_ok = cdp_browser.eval(
        "['recAgpChart','recTirChart','recRadarChart'].every(id => { "
        "const c = document.getElementById(id); return c && c.width > 0 && c.height > 0; })"
    )
    assert canvas_ok is True
    cdp_browser.assert_clean()

    # Part B: Static iOS Xcode project, scheme, tests, entitlements & API alignment checks (static only)
    pbxproj = (IOS_ROOT / "GlucoPulse.xcodeproj" / "project.pbxproj").read_text(encoding="utf-8")
    xcscheme = (IOS_ROOT / "GlucoPulse.xcodeproj" / "xcshareddata" / "xcschemes" / "GlucoPulse.xcscheme").read_text(
        encoding="utf-8"
    )
    info_plist = (IOS_ROOT / "GlucoPulse" / "Info.plist").read_text(encoding="utf-8")
    entitlements = (IOS_ROOT / "GlucoPulse" / "GlucoPulse.entitlements").read_text(encoding="utf-8")
    api_client = (IOS_ROOT / "GlucoPulse" / "APIClient.swift").read_text(encoding="utf-8")
    hk_mgr = (IOS_ROOT / "GlucoPulse" / "HealthKitManager.swift").read_text(encoding="utf-8")
    models_tests = (IOS_ROOT / "GlucoPulseTests" / "ModelsTests.swift").read_text(encoding="utf-8")
    api_tests = (IOS_ROOT / "GlucoPulseTests" / "APIClientTests.swift").read_text(encoding="utf-8")

    assert "com.apple.product-type.application" in pbxproj
    assert "com.apple.product-type.bundle.unit-test" in pbxproj
    assert 'SUPPORTED_PLATFORMS = "iphoneos iphonesimulator"' in pbxproj
    for swift_file in (
        "GlucoPulseApp.swift",
        "Models.swift",
        "APIClient.swift",
        "HealthKitManager.swift",
        "DashboardView.swift",
        "AnalyticsView.swift",
        "HealthKitView.swift",
        "AssistantView.swift",
        "QuickLogSheet.swift",
        "ModelsTests.swift",
        "APIClientTests.swift",
    ):
        assert swift_file in pbxproj, f"Missing {swift_file} in project.pbxproj"

    assert "GlucoPulse.app" in xcscheme and "GlucoPulseTests.xctest" in xcscheme
    assert 'skipped = "NO"' in xcscheme
    assert "XCTestCase" in models_tests and "XCTestCase" in api_tests
    assert "NSHealthShareUsageDescription" in info_plist and "NSAppTransportSecurity" in info_plist
    assert "com.apple.developer.healthkit" in entitlements
    for endpoint in (
        "/api/dashboard",
        "/api/predict",
        "/api/analytics",
        "/api/ollama/models",
        "/api/ingest",
        "/api/events",
        "/api/devices/sync",
        "/api/anomalies/",
        "/api/assistant/history",
        "/api/assistant/chat/stream",
    ):
        assert endpoint in api_client, f"Missing {endpoint} in APIClient.swift"
    assert ".sleepAnalysis" in hk_mgr
    assert not re.search(r"(?:quantityType|categoryType)\([^)]+\)!", hk_mgr)

    # Part C: R3 Scope & Stack Preservation Checks
    for open_path in ("/", "/medico", "/api/dashboard?hours=1", "/api/doctor/cohort"):
        assert _http_status(live_server.url(open_path)) == 200

    for html_name in ("index.html", "medico.html"):
        html_txt = (APP_DIR / "static" / html_name).read_text(encoding="utf-8").lower()
        assert 'type="password"' not in html_txt

    forbidden_re = re.compile(
        r"WidgetKit|ActivityKit|LiveActivities|watchOS|WatchKit|WKInterface|"
        r"Auth0|Keycloak|fastapi-users|pyjwt|DexcomShare|LibreLink|Medtronic|"
        r"photoplethysmography|ppg_pipeline",
        re.IGNORECASE,
    )
    scan_paths = list(APP_DIR.rglob("*.py")) + list(APP_DIR.rglob("*.js")) + list(APP_DIR.rglob("*.html"))
    scan_paths += list((IOS_ROOT / "GlucoPulse").rglob("*.swift"))
    scan_paths.append(IOS_ROOT / "GlucoPulse.xcodeproj" / "project.pbxproj")
    for path in scan_paths:
        content = path.read_text(encoding="utf-8", errors="replace")
        match = forbidden_re.search(content)
        assert not match, f"Forbidden R3 symbol {match.group(0)!r} found in {path}"

    reqs = (REPO_ROOT / "requirements.txt").read_text(encoding="utf-8").lower()
    for banned_dep in ("playwright", "selenium", "fastapi-users", "pyjwt"):
        assert banned_dep not in reqs
