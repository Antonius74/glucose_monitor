import json
import os
from datetime import datetime, timedelta, timezone
from typing import Dict, Any, List, AsyncIterator
import httpx
from .database import get_db
from .analytics import (
    compute_glycemic_metrics,
    predict_glucose_ml,
    compute_endocrinology_report,
    compute_cohort_dashboard,
)

OLLAMA_BASE_URL = os.environ.get("OLLAMA_BASE_URL", "http://127.0.0.1:11434")


async def list_ollama_models() -> Dict[str, Any]:
    """Fetch available models from local Ollama instance."""
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            resp = await client.get(f"{OLLAMA_BASE_URL}/api/tags")
            resp.raise_for_status()
            data = resp.json()
            models = [
                {
                    "name": m.get("name"),
                    "size": m.get("size", 0),
                    "modified_at": m.get("modified_at", ""),
                    "family": (m.get("details") or {}).get("family", ""),
                }
                for m in data.get("models", [])
            ]
            return {"available": True, "models": models}
    except Exception as exc:
        return {"available": False, "models": [], "error": str(exc)}


def build_patient_context() -> str:
    """
    Build a comprehensive, up-to-the-second clinical & metabolic context block
    to inject into the Ollama system/user prompt.
    """
    with get_db() as conn:
        profile = conn.execute("SELECT * FROM user_profile WHERE id = 1").fetchone()
        latest = conn.execute("SELECT * FROM glucose_readings ORDER BY timestamp DESC LIMIT 1").fetchone()
        cutoff_3h = (datetime.now(timezone.utc) - timedelta(hours=3)).isoformat()
        recent_readings = conn.execute(
            "SELECT timestamp, glucose FROM glucose_readings WHERE timestamp >= ? ORDER BY timestamp ASC",
            (cutoff_3h,),
        ).fetchall()
        recent_events = conn.execute(
            "SELECT timestamp, event_type, title, carbs, glycemic_index, insulin_units, insulin_type, duration_min, intensity "
            "FROM events ORDER BY timestamp DESC LIMIT 8"
        ).fetchall()
        latest_vital = conn.execute("SELECT * FROM vitals ORDER BY timestamp DESC LIMIT 1").fetchone()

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

    with get_db() as conn:
        open_anoms = conn.execute(
            "SELECT title, metrics_summary FROM anomalies WHERE status = 'open' ORDER BY id DESC LIMIT 3"
        ).fetchall()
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


async def stream_ollama_chat(model: str, user_message: str, history: List[Dict[str, str]]) -> AsyncIterator[str]:
    """Stream chat completion chunks from Ollama /api/chat as SSE data lines."""
    context_block = build_patient_context()

    messages: List[Dict[str, str]] = [
        {"role": "system", "content": f"{SYSTEM_PROMPT}\n\n{context_block}"}
    ]
    # Include last 8 turns of conversation for continuity
    for msg in history[-8:]:
        if msg.get("role") in ("user", "assistant") and msg.get("content"):
            messages.append({"role": msg["role"], "content": msg["content"]})

    messages.append({"role": "user", "content": user_message})

    payload = {
        "model": model,
        "messages": messages,
        "stream": True,
        "options": {"temperature": 0.4},
    }

    try:
        async with httpx.AsyncClient(timeout=120.0) as client:
            async with client.stream("POST", f"{OLLAMA_BASE_URL}/api/chat", json=payload) as resp:
                resp.raise_for_status()
                async for line in resp.aiter_lines():
                    if not line:
                        continue
                    try:
                        chunk = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    content = (chunk.get("message") or {}).get("content", "")
                    done = chunk.get("done", False)
                    if content:
                        yield f"data: {json.dumps({'token': content, 'done': False})}\n\n"
                    if done:
                        yield f"data: {json.dumps({'token': '', 'done': True})}\n\n"
                        break
    except Exception as exc:
        yield f"data: {json.dumps({'error': f'Errore connessione Ollama: {exc}', 'done': True})}\n\n"


async def chat_ollama_sync(model: str, user_message: str, history: List[Dict[str, str]]) -> str:
    """Non-streaming fallback chat completion via Ollama /api/chat."""
    context_block = build_patient_context()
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
            json={"model": model, "messages": messages, "stream": False, "options": {"temperature": 0.4}},
        )
        resp.raise_for_status()
        data = resp.json()
        return (data.get("message") or {}).get("content", "")


async def generate_anomaly_checkin(model: str, anomaly: Dict[str, Any]) -> str:
    """
    Use Ollama LLM to proactively ask the patient if there were changes in
    alimentazione, sonno, or stress based on a detected CGM/wearable anomaly.
    """
    context_block = build_patient_context()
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
        async with httpx.AsyncClient(timeout=45.0) as client:
            resp = await client.post(
                f"{OLLAMA_BASE_URL}/api/chat",
                json={
                    "model": model,
                    "messages": [
                        {"role": "system", "content": f"{SYSTEM_PROMPT}\n\n{context_block}"},
                        {"role": "user", "content": prompt},
                    ],
                    "stream": False,
                    "options": {"temperature": 0.4},
                },
            )
            resp.raise_for_status()
            text = (resp.json().get("message") or {}).get("content", "").strip()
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


async def generate_doctor_recommendations(
    model: str, custom_query: str | None = None, days: int = 14
) -> str:
    """Generate specialized endocrinological therapeutic recommendations via Ollama."""
    report = compute_endocrinology_report(days=days)
    context_block = build_patient_context()
    if "error" in report:
        return "Dati insufficienti per generare raccomandazioni cliniche."

    k = report["endocrinology_kpis"]
    b = report["base_metrics"]
    w = report["wearable_summary"]
    p = report["patient"]

    endo_summary = (
        f"=== COMPENDIO ENDOCRINOLOGICO ({days} giorni) - Paziente: {p['name']} ({p['diabetes_type']}) ===\n"
        f"GRI: {k['gri']} ({k['gri_zone']}) | TITR (70-140): {k['titr_70_140']}% | TIR (70-180): {b['tir']['in_range']}%\n"
        f"TBR (<70): {b['tir']['low'] + b['tir']['very_low']:.1f}% (L2 <54: {b['tir']['very_low']}%) | "
        f"TAR (>180): {b['tir']['high'] + b['tir']['very_high']:.1f}% (L2 >250: {b['tir']['very_high']}%)\n"
        f"GMI: {b['gmi']}% | eA1c: {b['ea1c']}% ({b['a1c_ifcc']} mmol/mol) | Proiezione 90g: {b['a1c_projection']['projected_90d']}%\n"
        f"Variabilità: CV {b['cv']}% | SD {b['sd']} | MAGE {b['mage']} | MODD {k['modd']} | CONGA-2h {k['conga_2h']}\n"
        f"Indici Rischio: LBGI {b['lbgi']} | HBGI {b['hbgi']} | BGRI {k['bgri']} | ADRR {k['adrr']}\n"
        f"Terapia Insulinica: TDD {k['tdd']} U/die (Basale {k['avg_basal_day']}U [{k['basal_pct']}%] / Boli {k['avg_bolus_day']}U [{k['bolus_pct']}%]) | "
        f"I:C 1:{p['carb_ratio']} | ISF {p['isf']} mg/dL/U\n"
        f"Dinamica: Δ Post-Prandiale 2h +{k['post_prandial_delta']} mg/dL | Notte (00-06) Media {k['nocturnal_mean']} mg/dL (Min {k['nocturnal_min']}, CV {k['nocturnal_cv']}%)\n"
        f"Wearables: Stress medio {w['avg_stress']}/100 | Sonno medio {w['avg_sleep_hours']}h | HRV medio {w['avg_hrv']} ms | Sensore attivo {k['sensor_active_pct']}%"
    )

    user_prompt = custom_query.strip() if custom_query and custom_query.strip() else (
        "Genera una valutazione endocrinologica completa e consigli terapeutici pratici basati su tutti i KPI e le notifiche cliniche attuali."
    )

    try:
        async with httpx.AsyncClient(timeout=60.0) as client:
            resp = await client.post(
                f"{OLLAMA_BASE_URL}/api/chat",
                json={
                    "model": model,
                    "messages": [
                        {"role": "system", "content": f"{DOCTOR_SYSTEM_PROMPT}\n\n{endo_summary}\n\n{context_block}"},
                        {"role": "user", "content": user_prompt},
                    ],
                    "stream": False,
                    "options": {"temperature": 0.3},
                },
            )
            resp.raise_for_status()
            text = (resp.json().get("message") or {}).get("content", "").strip()
            if text:
                return text
    except Exception:
        pass

    return (
        f"### Sintesi Clinica Automatica ({p['name']})\n"
        f"- **Compenso**: GMI **{b['gmi']}%**, TIR **{b['tir']['in_range']}%**, TITR **{k['titr_70_140']}%**, GRI **{k['gri']} ({k['gri_zone']})**.\n"
        f"- **Variabilità**: CV **{b['cv']}%**, MODD **{k['modd']} mg/dL**, Δ Post-Prandiale **+{k['post_prandial_delta']} mg/dL**.\n"
        f"- **Suggerimento Terapeutico**: Verificare il timing del pre-bolo ai pasti principali e monitorare l'impatto dello stress ({w['avg_stress']}/100) sulla sensibilità insulinica."
    )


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
    cohort_ctx = build_doctor_cohort_context(scope=scope, physician=physician, days=days)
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

    try:
        async with httpx.AsyncClient(timeout=120.0) as client:
            async with client.stream(
                "POST",
                f"{OLLAMA_BASE_URL}/api/chat",
                json={"model": model, "messages": messages, "stream": True, "options": {"temperature": 0.3}},
            ) as resp:
                resp.raise_for_status()
                async for line in resp.aiter_lines():
                    if not line:
                        continue
                    try:
                        chunk = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    content = (chunk.get("message") or {}).get("content", "")
                    done = chunk.get("done", False)
                    if content:
                        yield f"data: {json.dumps({'token': content, 'done': False})}\n\n"
                    if done:
                        yield f"data: {json.dumps({'token': '', 'done': True})}\n\n"
                        break
    except Exception as exc:
        yield f"data: {json.dumps({'error': f'Errore connessione Ollama: {exc}', 'done': True})}\n\n"
