import asyncio
import json
import os
from datetime import datetime, timedelta, timezone
from typing import Dict, Any, List, AsyncIterator, Optional
import httpx
from .database import get_db
from .analytics import (
    compute_glycemic_metrics,
    predict_glucose_ml,
    compute_endocrinology_report,
    compute_cohort_dashboard,
    build_therapeutic_decision_support,
    apply_live_patient_report,
    _fetch_latest_valid_row,
    _parse_utc_iso,
)

OLLAMA_BASE_URL = os.environ.get("OLLAMA_BASE_URL", "http://127.0.0.1:11434")
DEFAULT_MODEL = "gemma4:31b-cloud"


async def list_ollama_models() -> Dict[str, Any]:
    """Fetch available models from local Ollama instance."""
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            resp = await client.get(f"{OLLAMA_BASE_URL}/api/tags")
            resp.raise_for_status()
            data = resp.json()
            raw_models = data.get("models") if isinstance(data, dict) else []
            models = []
            for m in (raw_models or []):
                if not isinstance(m, dict):
                    continue
                raw_name = m.get("name")
                name = raw_name.strip() if isinstance(raw_name, str) else ""
                if not name:
                    continue
                models.append(
                    {
                        "name": name,
                        "size": m.get("size", 0),
                        "modified_at": m.get("modified_at", ""),
                        "family": (m.get("details") or {}).get("family", "") if isinstance(m.get("details"), dict) else "",
                    }
                )
            return {"available": True, "models": models}
    except Exception as exc:
        return {"available": False, "models": [], "error": str(exc)}


async def resolve_ollama_model(requested_model: str) -> str:
    """Resolve requested model against local Ollama /api/tags, falling back to an installed model if needed."""
    req = (requested_model or "").strip() or DEFAULT_MODEL
    try:
        async with httpx.AsyncClient(timeout=3.0) as client:
            resp = await client.get(f"{OLLAMA_BASE_URL}/api/tags")
            resp.raise_for_status()
            data = resp.json()
            raw_models = data.get("models") if isinstance(data, dict) else []
            names = [
                m.get("name").strip()
                for m in (raw_models or [])
                if isinstance(m, dict) and isinstance(m.get("name"), str) and m.get("name").strip()
            ]
            if names:
                if req in names:
                    return req
                if f"{req}:latest" in names:
                    return f"{req}:latest"
                return names[0]
    except Exception:
        pass
    return req


def build_patient_context() -> str:
    """
    Build a comprehensive, up-to-the-second clinical & metabolic context block
    to inject into the Ollama system/user prompt.
    """
    with get_db() as conn:
        profile = conn.execute("SELECT * FROM user_profile WHERE id = 1").fetchone()
        latest = _fetch_latest_valid_row(conn, "glucose_readings")
        cutoff_3h_dt = datetime.now(timezone.utc) - timedelta(hours=3)
        sql_cutoff_3h = (cutoff_3h_dt - timedelta(hours=14)).isoformat()
        raw_recent = conn.execute(
            "SELECT id, timestamp, glucose FROM glucose_readings WHERE timestamp >= ? ORDER BY timestamp ASC, id ASC",
            (sql_cutoff_3h,),
        ).fetchall()
        recent_readings = [
            r
            for r in raw_recent
            if (dt := _parse_utc_iso(r["timestamp"])) is not None and dt >= cutoff_3h_dt
        ]
        raw_events = conn.execute(
            "SELECT id, timestamp, event_type, title, carbs, glycemic_index, insulin_units, insulin_type, duration_min, intensity "
            "FROM events"
        ).fetchall()
        parsed_events = []
        for ev in raw_events:
            dt = _parse_utc_iso(ev["timestamp"])
            if dt is not None:
                parsed_events.append((dt, int(ev["id"]), ev))
        parsed_events.sort(key=lambda item: (item[0], item[1]), reverse=True)
        recent_events = [ev for _, _, ev in parsed_events[:8]]
        latest_vital = _fetch_latest_valid_row(conn, "vitals")
        open_anoms = conn.execute(
            "SELECT title, metrics_summary FROM anomalies WHERE status = 'open' ORDER BY id DESC LIMIT 3"
        ).fetchall()

    metrics_14d = compute_glycemic_metrics(days=14)
    ml_forecast = predict_glucose_ml(horizon_minutes=120)

    lines: List[str] = ["=== TELEMETRIA METABOLICA IN TEMPO REALE ==="]

    if profile:
        lines.append(
            f"Paziente: {profile['name']} ({profile['age']} anni, Diabete {profile['diabetes_type']}) | "
            f"Target: {profile['target_low']}–{profile['target_high']} mg/dL | "
            f"Rapporto I:C = 1:{profile['carb_ratio']}g | ISF = {profile['isf']} mg/dL/U | Basale = {profile['basal_units']} U/die"
        )

    if latest:
        lines.append(
            f"Lettura CGM Attuale: {latest['glucose']} mg/dL {latest['trend_arrow']} "
            f"(Velocità: {latest['trend_rate']:+.2f} mg/dL/min) | "
            f"IOB (Insulina Attiva): {latest['iob']} U | COB (Carboidrati Attivi): {latest['cob']} g | "
            f"Timestamp: {latest['timestamp']}"
        )

    if recent_readings:
        vals = [float(r["glucose"]) for r in recent_readings]
        lines.append(
            f"Ultime 3 ore ({len(vals)} letture): Media {sum(vals)/len(vals):.1f} mg/dL, "
            f"Min {min(vals):.1f}, Max {max(vals):.1f}"
        )

    if "error" not in metrics_14d:
        tir = metrics_14d["tir"]
        proj = metrics_14d["a1c_projection"]
        lines.append(
            f"Metriche 14 giorni: Media {metrics_14d['mean_glucose']} mg/dL | "
            f"GMI {metrics_14d['gmi']}% | eA1c {metrics_14d['ea1c']}% ({metrics_14d['a1c_ifcc']} mmol/mol) | "
            f"CV {metrics_14d['cv']}% | SD {metrics_14d['sd']} | MAGE {metrics_14d['mage']} | "
            f"TIR (70-180): {tir['in_range']}% | Sotto range (<70): {tir['low'] + tir['very_low']:.1f}% | "
            f"Sopra range (>180): {tir['high'] + tir['very_high']:.1f}%"
        )
        lines.append(
            f"Proiezione ML A1c/GMI: Attuale {proj['current_gmi']}% -> 30gg {proj['projected_30d']}% -> "
            f"60gg {proj['projected_60d']}% -> 90gg {proj['projected_90d']}% (Trend: {proj['trend_direction']})"
        )
        if metrics_14d.get("patterns"):
            pats = "; ".join(f"{p['title']}: {p['description']}" for p in metrics_14d["patterns"])
            lines.append(f"Pattern clinici rilevati: {pats}")

    if ml_forecast.get("points"):
        pts_str = ", ".join(
            f"+{p['minutes_ahead']}m: {p['predicted']} mg/dL [{p['p10']}–{p['p90']}]"
            for p in ml_forecast["points"]
        )
        lines.append(
            f"Previsione ML ({ml_forecast['model_name']}): {pts_str} | "
            f"Rischio Ipoglicemia 60m: {ml_forecast['hypo_risk_pct']}% | "
            f"Rischio Iperglicemia 60m: {ml_forecast['hyper_risk_pct']}%"
        )

    if latest_vital:
        v_keys = latest_vital.keys()
        stress = latest_vital["stress_level"] if "stress_level" in v_keys else 28
        sleep_h = latest_vital["sleep_hours"] if "sleep_hours" in v_keys else 7.4
        deep_min = latest_vital["deep_sleep_min"] if "deep_sleep_min" in v_keys else 95
        cal = latest_vital["active_calories"] if "active_calories" in v_keys else 320
        rhr = latest_vital["resting_hr"] if "resting_hr" in v_keys else 60
        dev_src = latest_vital["device_source"] if "device_source" in v_keys else "apple_watch"
        lines.append(
            f"Smart Device ({dev_src}) & Parametri Vitali: FC {latest_vital['heart_rate']} bpm (Riposo {rhr} bpm) | "
            f"HRV {latest_vital['hrv']} ms | Stress {stress}/100 | "
            f"Sonno {sleep_h}h (Deep {deep_min}m, Score {latest_vital['sleep_score']}/100) | "
            f"Calorie Attive {cal} kcal | Passi {latest_vital['steps']} | "
            f"PA {latest_vital['systolic_bp']}/{latest_vital['diastolic_bp']} mmHg | SpO2 {latest_vital['spo2']}%"
        )

    if open_anoms:
        lines.append("Anomalie Aperte: " + " | ".join(f"{a['title']} ({a['metrics_summary']})" for a in open_anoms))

    if recent_events:
        ev_strs = []
        for ev in recent_events:
            if ev["event_type"] == "meal":
                ev_strs.append(f"[{ev['timestamp'][:16]}] Pasto: {ev['title']} ({ev['carbs']}g CHO, IG {ev['glycemic_index']})")
            elif ev["event_type"] == "insulin":
                ev_strs.append(f"[{ev['timestamp'][:16]}] Insulina: {ev['title']} ({ev['insulin_units']}U {ev['insulin_type']})")
            elif ev["event_type"] == "exercise":
                ev_strs.append(f"[{ev['timestamp'][:16]}] Attività: {ev['title']} ({ev['duration_min']} min, {ev['intensity']})")
        lines.append("Eventi recenti: " + " | ".join(ev_strs))

    return "\n".join(lines)


SYSTEM_PROMPT = """Sei GlucoAI, un assistente virtuale avanzato specializzato in monitoraggio continuo del glucosio (CGM), nutrizione metabolica e gestione pratica del diabete.
Rispondi sempre in italiano in modo chiaro, empatico, strutturato e basato sui dati in tempo reale del paziente forniti nel contesto.
Linee guida operative:
1. Analizza sempre la glicemia attuale, la freccia di trend, IOB (insulina attiva), COB (carboidrati attivi), le previsioni ML e i parametri vitali prima di dare consigli.
2. Quando l'utente chiede consigli su cibo o pasti: suggerisci opzioni concrete con stima dei carboidrati, indice glicemico, ordine di assunzione (fibre/proteine prima dei carboidrati) e eventuale strategia di pre-bolo basata su I:C e trend attuale.
3. Quando l'utente chiede consigli sugli orari dell'insulina: tieni conto dell'IOB per evitare "insulin stacking", suggerisci finestre di pre-bolo realistiche (es. 10-20 min prima se glicemia stabile/in salita, posticipato o ridotto se trend in discesa o basso), e ricorda che modifiche terapeutiche definitive vanno concordate con il diabetologo.
4. Sii conciso ma completo, usa elenchi puntati leggibili su mobile e segnala subito eventuali rischi di ipoglicemia o iperglicemia imminente."""


async def _stream_ollama_chat_messages(
    model: str,
    messages: List[Dict[str, str]],
    temperature: float = 0.4,
) -> AsyncIterator[str]:
    """Shared resilient SSE streaming helper for Ollama /api/chat."""
    effective_model = await resolve_ollama_model(model)
    timeout = httpx.Timeout(120.0, connect=10.0)
    sent_any_token = False
    sent_terminal = False
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            async with client.stream(
                "POST",
                f"{OLLAMA_BASE_URL}/api/chat",
                json={
                    "model": effective_model,
                    "messages": messages,
                    "stream": True,
                    "options": {"temperature": temperature},
                },
            ) as resp:
                if resp.status_code >= 400:
                    err_detail = f"HTTP {resp.status_code}"
                    try:
                        body_bytes = await resp.aread()
                        body_text = body_bytes.decode("utf-8", errors="replace").strip()
                        if body_text:
                            try:
                                err_json = json.loads(body_text)
                                if isinstance(err_json, dict) and err_json.get("error"):
                                    err_detail = str(err_json["error"])
                                else:
                                    err_detail = body_text[:300]
                            except json.JSONDecodeError:
                                err_detail = body_text[:300]
                    except Exception:
                        pass
                    sent_terminal = True
                    yield f"data: {json.dumps({'error': f'Errore connessione Ollama: {err_detail}', 'done': True})}\n\n"
                    return
                resp.raise_for_status()
                async for line in resp.aiter_lines():
                    if not line:
                        continue
                    try:
                        chunk = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if not isinstance(chunk, dict):
                        continue
                    if chunk.get("error"):
                        sent_terminal = True
                        yield f"data: {json.dumps({'error': str(chunk['error']), 'done': True})}\n\n"
                        return
                    msg = chunk.get("message")
                    raw_content = msg.get("content") if isinstance(msg, dict) else None
                    content = raw_content if isinstance(raw_content, str) else ""
                    done = bool(chunk.get("done", False))
                    if content:
                        sent_any_token = True
                        yield f"data: {json.dumps({'token': content, 'done': False})}\n\n"
                    if done:
                        sent_terminal = True
                        if sent_any_token:
                            yield f"data: {json.dumps({'token': '', 'done': True})}\n\n"
                        else:
                            yield f"data: {json.dumps({'error': 'Nessuna risposta ricevuta da Ollama.', 'done': True})}\n\n"
                        return

        if not sent_terminal:
            if sent_any_token:
                yield f"data: {json.dumps({'token': '', 'done': True})}\n\n"
            else:
                yield f"data: {json.dumps({'error': 'Nessuna risposta ricevuta da Ollama.', 'done': True})}\n\n"
    except Exception as exc:
        yield f"data: {json.dumps({'error': f'Errore connessione Ollama: {exc}', 'done': True})}\n\n"


async def stream_ollama_chat(model: str, user_message: str, history: List[Dict[str, str]]) -> AsyncIterator[str]:
    """Stream chat completion chunks from Ollama /api/chat as SSE data lines."""
    try:
        context_block = await asyncio.to_thread(build_patient_context)
    except Exception as exc:
        yield f"data: {json.dumps({'error': f'Errore preparazione contesto: {exc}', 'done': True})}\n\n"
        return

    messages: List[Dict[str, str]] = [
        {"role": "system", "content": f"{SYSTEM_PROMPT}\n\n{context_block}"}
    ]
    # Include last 8 turns of conversation for continuity
    for msg in history[-8:]:
        if msg.get("role") in ("user", "assistant") and msg.get("content"):
            messages.append({"role": msg["role"], "content": msg["content"]})

    messages.append({"role": "user", "content": user_message})

    async for sse_line in _stream_ollama_chat_messages(model, messages, temperature=0.4):
        yield sse_line


async def chat_ollama_sync(model: str, user_message: str, history: List[Dict[str, str]]) -> str:
    """Non-streaming fallback chat completion via Ollama /api/chat."""
    context_block = await asyncio.to_thread(build_patient_context)
    effective_model = await resolve_ollama_model(model)
    messages: List[Dict[str, str]] = [
        {"role": "system", "content": f"{SYSTEM_PROMPT}\n\n{context_block}"}
    ]
    for msg in history[-8:]:
        if msg.get("role") in ("user", "assistant") and msg.get("content"):
            messages.append({"role": msg["role"], "content": msg["content"]})
    messages.append({"role": "user", "content": user_message})

    async with httpx.AsyncClient(timeout=120.0) as client:
        resp = await client.post(
            f"{OLLAMA_BASE_URL}/api/chat",
            json={"model": effective_model, "messages": messages, "stream": False, "options": {"temperature": 0.4}},
        )
        resp.raise_for_status()
        data = resp.json()
        msg = data.get("message") if isinstance(data, dict) else None
        raw_content = msg.get("content") if isinstance(msg, dict) else None
        return raw_content if isinstance(raw_content, str) else ""


async def generate_anomaly_checkin(model: str, anomaly: Dict[str, Any]) -> str:
    """
    Use Ollama LLM to proactively ask the patient if there were changes in
    alimentazione, sonno, or stress based on a detected CGM/wearable anomaly.
    """
    prompt = (
        f"È stata rilevata la seguente anomalia multimodale (CGM + Smart Device):\n"
        f"- Titolo: {anomaly['title']}\n"
        f"- Dettagli: {anomaly['metrics_summary']}\n\n"
        f"Formula un breve messaggio proattivo e cordiale rivolto ad Antonio Latela (max 4-5 righe) in cui:\n"
        f"1. Segnali in modo chiaro i valori anomali rilevati da CGM e smartwatch.\n"
        f"2. Chiedi esplicitamente se ci sono stati cambiamenti recenti in **alimentazione** (pasti/carboidrati non registrati), **sonno** o **stress/attività fisica**.\n"
        f"3. Offri un primo suggerimento pratico in attesa della sua risposta."
    )
    try:
        context_block = await asyncio.to_thread(build_patient_context)
        effective_model = await resolve_ollama_model(model)
        async with httpx.AsyncClient(timeout=45.0) as client:
            resp = await client.post(
                f"{OLLAMA_BASE_URL}/api/chat",
                json={
                    "model": effective_model,
                    "messages": [
                        {"role": "system", "content": f"{SYSTEM_PROMPT}\n\n{context_block}"},
                        {"role": "user", "content": prompt},
                    ],
                    "stream": False,
                    "options": {"temperature": 0.4},
                },
            )
            resp.raise_for_status()
            data = resp.json()
            msg = data.get("message") if isinstance(data, dict) else None
            raw_content = msg.get("content") if isinstance(msg, dict) else None
            text = raw_content.strip() if isinstance(raw_content, str) else ""
            if text:
                return text
    except Exception:
        pass

    # Fallback if Ollama is unavailable
    return (
        f"⚠️ **Anomalia rilevata: {anomaly['title']}**\n"
        f"{anomaly['metrics_summary']}\n\n"
        f"Ciao Antonio, ho notato questa variazione rispetto alla tua baseline. "
        f"Ci sono stati cambiamenti recenti nella tua **alimentazione**, qualità del **sonno** o livello di **stress/attività**?"
    )


DOCTOR_SYSTEM_PROMPT = """Sei un Consulente AI di Supporto Decisionale Clinico (CDSS) per Medici Endocrinologi e Diabetologi.
Analizza i KPI endocrinologici avanzati del paziente (GRI, TITR 70-140, TIR, TBR/TAR, GMI/eA1c, CV%, MAGE, MODD, CONGA-2h, LBGI/HBGI/ADRR, TDD con rapporto Basale/Bolo, escursione post-prandiale Δ2h, stabilità notturna) insieme ai dati dei sensori wearable (HRV, stress, sonno) e alle anomalie aperte.
Fornisci al medico una sintesi clinica strutturata in italiano con:
1. **Valutazione Endocrinologica Sintetica** (compenso glicometabolico, rischio ipo/iper, variabilità intra/inter-giornaliera).
2. **Consigli Terapeutici Mirati** (titolazione basale, ottimizzazione rapporto I:C, ISF, timing pre-bolo, gestione fenomeni notturni/alba).
3. **Correlazione Stile di Vita & Wearable** (impatto stress/cortisolo, debito di sonno, attività fisica).
4. **Prossimi Step di Follow-up** (esami o verifiche consigliate).
Usa linguaggio medico preciso ma conciso, con elenchi puntati."""


def _build_doctor_recommendation_bundle(
    patient_id: Optional[int],
    days: int,
) -> Dict[str, Any]:
    """Load patient-scoped clinical data (gating live CGM/analytics strictly on is_live_patient)."""
    with get_db() as conn:
        if patient_id is not None:
            row = conn.execute(
                "SELECT * FROM hospital_patients WHERE id = ?",
                (patient_id,),
            ).fetchone()
            if not row:
                raise ValueError("Paziente non trovato")
        else:
            row = conn.execute(
                "SELECT * FROM hospital_patients WHERE is_live_patient = 1 ORDER BY id ASC LIMIT 1"
            ).fetchone()
            if not row:
                row = conn.execute(
                    "SELECT * FROM hospital_patients ORDER BY id ASC LIMIT 1"
                ).fetchone()
            if not row:
                raise ValueError("Nessun paziente disponibile")

        patient = dict(row)
        resolved_id = int(patient["id"])
        is_live = bool(patient.get("is_live_patient"))

        try:
            alerts = json.loads(patient.get("alerts_json") or "[]")
            if not isinstance(alerts, list):
                alerts = []
        except Exception:
            alerts = []

        labs = [
            dict(l)
            for l in conn.execute(
                "SELECT * FROM patient_labs WHERE patient_id = ? ORDER BY test_date DESC, id DESC",
                (resolved_id,),
            ).fetchall()
        ]
        meds = [
            dict(m)
            for m in conn.execute(
                "SELECT * FROM patient_medications WHERE patient_id = ? ORDER BY active DESC, id ASC",
                (resolved_id,),
            ).fetchall()
        ]
        if is_live or resolved_id == 1:
            notes_rows = conn.execute(
                "SELECT * FROM doctor_notes WHERE patient_id = ? OR patient_id IS NULL ORDER BY id DESC LIMIT 10",
                (resolved_id,),
            ).fetchall()
        else:
            notes_rows = conn.execute(
                "SELECT * FROM doctor_notes WHERE patient_id = ? ORDER BY id DESC LIMIT 10",
                (resolved_id,),
            ).fetchall()
        notes = [dict(n) for n in notes_rows]

        if is_live:
            lv = _fetch_latest_valid_row(
                conn,
                "vitals",
                "heart_rate, hrv, spo2, systolic_bp, diastolic_bp, stress_level, sleep_hours",
            )
            lg = _fetch_latest_valid_row(conn, "glucose_readings", "glucose, trend_arrow")
            prof = conn.execute("SELECT * FROM user_profile WHERE id = 1").fetchone()
        else:
            lv = None
            lg = None
            prof = None

    live_report: Optional[Dict[str, Any]] = None
    live_ctx = ""
    if is_live:
        live_report = compute_endocrinology_report(days=days)
        live_ctx = build_patient_context()
        alerts = apply_live_patient_report(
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
        live_report=live_report if (live_report and "error" not in live_report) else None,
    )

    return {
        "patient": patient,
        "alerts": alerts,
        "labs": labs,
        "meds": meds,
        "notes": notes,
        "live_report": live_report,
        "live_ctx": live_ctx,
        "decision_support": decision_support,
        "is_live": is_live,
    }


async def generate_doctor_recommendations(
    model: str,
    custom_query: str | None = None,
    days: int = 14,
    patient_id: int | None = None,
) -> str:
    """Generate specialized patient-scoped endocrinological therapeutic recommendations via Ollama."""
    bundle = await asyncio.to_thread(_build_doctor_recommendation_bundle, patient_id, days)
    patient = bundle["patient"]
    alerts = bundle["alerts"]
    labs = bundle["labs"]
    meds = bundle["meds"]
    notes = bundle["notes"]
    live_report = bundle["live_report"]
    live_ctx = bundle["live_ctx"]
    decision_support = bundle["decision_support"]
    is_live = bundle["is_live"]

    summary_lines = [
        f"=== COMPENDIO ENDOCRINOLOGICO ({days} giorni) - Paziente: {patient['full_name']} ({patient['age']} anni, {patient['diabetes_type']}) ===",
        f"Medico: {patient.get('physician', '')} | Reparto: {patient.get('unit_ward', '')} | Istituto: {patient.get('institute', '')}",
        f"Glicemia attuale: {patient['current_glucose']} mg/dL {patient['trend_arrow']} | Sensore attivo: {patient['sensor_active_pct']}%",
        f"GRI: {patient['gri']} ({patient['gri_zone']}) | TITR (70-140): {patient['titr']}% | TIR (70-180): {patient['tir']}% | "
        f"TBR (<70): {patient['tbr']}% | TAR (>180): {patient['tar']}%",
        f"GMI: {patient['gmi']}% | CV: {patient['cv']}% | TDD: {patient['tdd']} U/die | "
        f"Basale: {patient['basal_units']} U | I:C 1:{patient['carb_ratio']}g | ISF {patient['isf']} mg/dL/U | "
        f"Target: {patient['target_low']}–{patient['target_high']} mg/dL",
        f"Wearables & Vitali: Stress {patient['stress_level']}/100 | Sonno {patient['sleep_hours']}h | "
        f"FC {patient.get('hr', 72)} bpm | HRV {patient.get('hrv', 48)} ms | "
        f"PA {patient.get('bp_sys', 120)}/{patient.get('bp_dia', 78)} mmHg | SpO2 {patient.get('spo2', 98.2)}%",
    ]

    if is_live and live_report and "error" not in live_report:
        k = live_report["endocrinology_kpis"]
        b = live_report["base_metrics"]
        summary_lines.extend([
            f"Dettaglio CGM Live: eA1c {b['ea1c']}% ({b['a1c_ifcc']} mmol/mol) | Proiezione 90g {b['a1c_projection']['projected_90d']}% | "
            f"SD {b['sd']} | MAGE {b['mage']} | MODD {k['modd']} | CONGA-2h {k['conga_2h']}",
            f"Indici Rischio: LBGI {b['lbgi']} | HBGI {b['hbgi']} | BGRI {k['bgri']} | ADRR {k['adrr']}",
            f"Dinamica: Δ Post-Prandiale 2h +{k['post_prandial_delta']} mg/dL | Notte (00-06) Media {k['nocturnal_mean']} mg/dL "
            f"(Min {k['nocturnal_min']}, CV {k['nocturnal_cv']}%)",
        ])

    if meds:
        meds_str = "; ".join(
            f"{m['name']} ({m['dosage']}, {m['schedule']}, {'attiva' if m.get('active', 1) else 'sospesa'})"
            for m in meds
        )
        summary_lines.append(f"Terapia Farmacologica: {meds_str}")

    if labs:
        labs_str = "; ".join(
            f"{l['test_name']} {l['value']} {l['unit']} (rif {l.get('ref_range', '')}, stato: {l['status']})"
            for l in labs[:8]
        )
        summary_lines.append(f"Esami di Laboratorio: {labs_str}")

    if alerts:
        alerts_str = "; ".join(f"[{a.get('priority', 'info').upper()}] {a.get('title', '')}: {a.get('detail', '')}" for a in alerts)
        summary_lines.append(f"Alert Clinici: {alerts_str}")

    if patient.get("clinical_notes"):
        summary_lines.append(f"Anamnesi / Note Cliniche: {patient['clinical_notes']}")

    if notes:
        notes_str = " | ".join(f"[{n['category']}] {n['content'][:160]}" for n in notes[:3])
        summary_lines.append(f"Note Mediche Recenti: {notes_str}")

    cdss_opts = decision_support.get("options") or []
    if cdss_opts:
        cdss_str = "; ".join(f"{o['title']}: {o['action']}" for o in cdss_opts)
        summary_lines.append(f"Opzioni CDSS: {cdss_str}")

    endo_summary = "\n".join(summary_lines)
    system_content = f"{DOCTOR_SYSTEM_PROMPT}\n\n{endo_summary}"
    if is_live and live_ctx:
        system_content += f"\n\n{live_ctx}"

    user_prompt = custom_query.strip() if custom_query and custom_query.strip() else (
        "Genera una valutazione endocrinologica completa e consigli terapeutici pratici basati su tutti i KPI, esami, terapia e alert attuali del paziente."
    )

    try:
        effective_model = await resolve_ollama_model(model)
        async with httpx.AsyncClient(timeout=60.0) as client:
            resp = await client.post(
                f"{OLLAMA_BASE_URL}/api/chat",
                json={
                    "model": effective_model,
                    "messages": [
                        {"role": "system", "content": system_content},
                        {"role": "user", "content": user_prompt},
                    ],
                    "stream": False,
                    "options": {"temperature": 0.3},
                },
            )
            resp.raise_for_status()
            data = resp.json()
            msg = data.get("message") if isinstance(data, dict) else None
            raw_content = msg.get("content") if isinstance(msg, dict) else None
            text = raw_content.strip() if isinstance(raw_content, str) else ""
            if text:
                return text
    except Exception:
        pass

    fallback_lines = [
        f"### Sintesi Clinica Automatica — {patient['full_name']} ({patient['age']} anni, {patient['diabetes_type']})",
        f"- **Compenso Glicometabolico**: Glicemia attuale **{patient['current_glucose']} mg/dL {patient['trend_arrow']}**, "
        f"GMI **{patient['gmi']}%**, TIR **{patient['tir']}%**, TITR **{patient['titr']}%**, "
        f"TBR **{patient['tbr']}%**, TAR **{patient['tar']}%**, GRI **{patient['gri']} ({patient['gri_zone']})**.",
    ]
    if is_live and live_report and "error" not in live_report:
        k = live_report["endocrinology_kpis"]
        fallback_lines.append(
            f"- **Variabilità & Terapia**: CV **{patient['cv']}%**, MODD **{k['modd']} mg/dL**, "
            f"Δ Post-Prandiale **+{k['post_prandial_delta']} mg/dL**; TDD **{patient['tdd']} U/die** "
            f"(Basale {patient['basal_units']} U, I:C 1:{patient['carb_ratio']}g, ISF {patient['isf']} mg/dL/U, "
            f"Target {patient['target_low']}–{patient['target_high']} mg/dL)."
        )
    else:
        fallback_lines.append(
            f"- **Variabilità & Terapia**: CV **{patient['cv']}%**, TDD **{patient['tdd']} U/die** "
            f"(Basale {patient['basal_units']} U, I:C 1:{patient['carb_ratio']}g, ISF {patient['isf']} mg/dL/U, "
            f"Target {patient['target_low']}–{patient['target_high']} mg/dL)."
        )
    fallback_lines.append(
        f"- **Wearable & Parametri Vitali**: Stress **{patient['stress_level']}/100**, Sonno **{patient['sleep_hours']}h**, "
        f"FC **{patient.get('hr', 72)} bpm**, HRV **{patient.get('hrv', 48)} ms**, "
        f"PA **{patient.get('bp_sys', 120)}/{patient.get('bp_dia', 78)} mmHg**, SpO2 **{patient.get('spo2', 98.2)}%**."
    )
    active_meds = [f"{m['name']} ({m['dosage']}, {m['schedule']})" for m in meds if m.get("active", 1)]
    if active_meds:
        fallback_lines.append(f"- **Terapia Attiva**: {'; '.join(active_meds[:4])}.")
    if labs:
        abnormal_labs = [l for l in labs if str(l.get("status", "")).lower() != "normale"]
        shown_labs = abnormal_labs[:3] if abnormal_labs else labs[:3]
        labs_txt = "; ".join(f"{l['test_name']} {l['value']} {l['unit']} [{l['status']}]" for l in shown_labs)
        fallback_lines.append(f"- **Esami Principali**: {labs_txt}.")
    if alerts:
        alerts_txt = "; ".join(f"{a.get('title', '')}: {a.get('detail', '')}" for a in alerts[:3])
        fallback_lines.append(f"- **Alert Clinici**: {alerts_txt}")
    if cdss_opts:
        opts_txt = " | ".join(f"{o['title']}: {o['action']}" for o in cdss_opts[:3])
        fallback_lines.append(f"- **Suggerimenti CDSS**: {opts_txt}")
    return "\n".join(fallback_lines)


def build_doctor_cohort_context(
    scope: str = "institute",
    physician: str = "Dr.ssa Elena Conti",
    days: int = 14,
) -> str:
    """Build cumulative hospital/physician cohort + per-patient alerts context for the Physician AI Assistant."""
    cohort = compute_cohort_dashboard(scope=scope, physician=physician, days=days)
    s = cohort["summary"]
    lines = [
        f"=== CONTESTO OSPEDALIERO / COORTE ({s['institute']}) ===",
        f"Vista attiva: {'Tutto Istituto' if scope == 'institute' else 'Pazienti di ' + physician} | Finestra: {days} giorni",
        f"KPI Cumulativi: Pazienti totali {s['total_patients']} | Con Alert {s['patients_with_alerts']} | "
        f"Alert Critici {s['critical_alerts_total']} | A Target (TIR>=70%) {s['patients_on_target_pct']}% | "
        f"Media TIR {s['avg_tir']}% | Media TITR {s['avg_titr']}% | Media GMI {s['avg_gmi']}% | Media GRI {s['avg_gri']} | Media CV {s['avg_cv']}%",
        "Distribuzione Zone GRI: " + ", ".join(f"{k}: {v}" for k, v in s["gri_zone_distribution"].items()),
        "=== ELENCO PAZIENTI & ALERT ===",
    ]
    for pt in cohort["patients"]:
        alerts_txt = "; ".join(f"[{a['priority'].upper()}] {a['title']}" for a in pt["alerts"]) if pt["alerts"] else "Nessun alert"
        lines.append(
            f"- {pt['full_name']} ({pt['age']}a, {pt['diabetes_type']}, Medico: {pt['physician']}, Reparto: {pt['unit_ward']}): "
            f"Glicemia {pt['current_glucose']} {pt['trend_arrow']} | TIR {pt['tir']}% | TITR {pt['titr']}% | TBR {pt['tbr']}% | "
            f"GMI {pt['gmi']}% | CV {pt['cv']}% | GRI {pt['gri']} ({pt['gri_zone']}) | TDD {pt['tdd']}U | "
            f"Stress {pt['stress_level']}/100 | Sonno {pt['sleep_hours']}h | Alert: {alerts_txt}"
        )
    lines.append("\n=== DETTAGLIO LIVE PAZIENTE PRINCIPALE ===")
    lines.append(build_patient_context())
    return "\n".join(lines)


async def stream_doctor_chat(
    model: str,
    user_message: str,
    history: List[Dict[str, str]],
    scope: str = "institute",
    physician: str = "Dr.ssa Elena Conti",
    days: int = 14,
) -> AsyncIterator[str]:
    """Stream Ollama responses for the Physician Backoffice Virtual Assistant."""
    try:
        cohort_ctx = await asyncio.to_thread(
            build_doctor_cohort_context,
            scope=scope,
            physician=physician,
            days=days,
        )
    except Exception as exc:
        yield f"data: {json.dumps({'error': f'Errore preparazione contesto coorte: {exc}', 'done': True})}\n\n"
        return

    system_msg = (
        f"{DOCTOR_SYSTEM_PROMPT}\n\n"
        f"Inoltre hai accesso completo ai dati cumulativi dell'ospedale/coorte e agli alert di ogni paziente. "
        f"Rispondi alle richieste del medico su singoli pazienti, confronti tra coorti, priorità di visita e KPI endocrinologici.\n\n"
        f"{cohort_ctx}"
    )

    messages: List[Dict[str, str]] = [{"role": "system", "content": system_msg}]
    for msg in history[-8:]:
        if msg.get("role") in ("user", "assistant") and msg.get("content"):
            messages.append({"role": msg["role"], "content": msg["content"]})
    messages.append({"role": "user", "content": user_message})

    async for sse_line in _stream_ollama_chat_messages(model, messages, temperature=0.3):
        yield sse_line
