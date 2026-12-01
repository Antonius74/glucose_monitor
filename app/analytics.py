import hashlib
import math
import threading
import time
from collections import OrderedDict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Dict, Any, List, Tuple, Optional
import numpy as np
from sklearn.ensemble import HistGradientBoostingRegressor
from . import database as db_mod
from .database import get_db, _parse_utc_iso, _fetch_latest_valid_row


_PREDICT_CACHE: OrderedDict[Tuple[Any, ...], Tuple[float, Dict[str, Any]]] = OrderedDict()
_PREDICT_CACHE_LOCK = threading.Lock()
_PREDICT_CACHE_MAXSIZE = 64
_PREDICT_CACHE_TTL_SEC = 60.0


def _copy_prediction_result(res: Dict[str, Any]) -> Dict[str, Any]:
    """Return a defensive copy of a cached prediction dict."""
    copied = dict(res)
    if "points" in copied and isinstance(copied["points"], list):
        copied["points"] = [dict(p) for p in copied["points"]]
    return copied


def _compute_mage(values: np.ndarray, sd: float) -> float:
    """Compute Mean Amplitude of Glycemic Excursions (MAGE) using 1-SD threshold."""
    if len(values) < 5 or sd <= 0:
        return 0.0
    # Find local extrema
    extrema: List[float] = []
    for i in range(1, len(values) - 1):
        if (values[i] > values[i - 1] and values[i] >= values[i + 1]) or (
            values[i] < values[i - 1] and values[i] <= values[i + 1]
        ):
            extrema.append(float(values[i]))
    if len(extrema) < 2:
        return 0.0
    excursions = [abs(extrema[i] - extrema[i - 1]) for i in range(1, len(extrema)) if abs(extrema[i] - extrema[i - 1]) > sd]
    return round(float(np.mean(excursions)), 1) if excursions else 0.0


def _compute_lbgi_hbgi(values: np.ndarray) -> Tuple[float, float]:
    """Compute Kovatchev Low Blood Glucose Index (LBGI) and High Blood Glucose Index (HBGI)."""
    if len(values) == 0:
        return 0.0, 0.0
    # Clamp to valid physiological log range
    g = np.clip(values, 20.0, 600.0)
    f_bg = 1.509 * (np.log(g) ** 1.084 - 5.381)
    r_bg = 10.0 * (f_bg ** 2)
    rl = np.where(f_bg < 0, r_bg, 0.0)
    rh = np.where(f_bg > 0, r_bg, 0.0)
    return round(float(np.mean(rl)), 2), round(float(np.mean(rh)), 2)


def compute_glycemic_metrics(days: int = 14) -> Dict[str, Any]:
    """Compute clinical CGM metrics (GMI, eA1c, TIR, CV, MAGE, LBGI/HBGI, AGP, patterns)."""
    with get_db() as conn:
        profile = conn.execute("SELECT * FROM user_profile WHERE id = 1").fetchone()
        t_low = profile["target_low"] if profile else 70
        t_high = profile["target_high"] if profile else 180
        u_low = profile["urgent_low"] if profile else 54
        u_high = profile["urgent_high"] if profile else 250

        cutoff_dt = datetime.now(timezone.utc) - timedelta(days=days)
        sql_cutoff = (cutoff_dt - timedelta(hours=14)).isoformat()
        rows = conn.execute(
            "SELECT id, timestamp, glucose, trend_rate, iob, cob FROM glucose_readings "
            "WHERE timestamp >= ? ORDER BY timestamp ASC, id ASC",
            (sql_cutoff,),
        ).fetchall()

        parsed_rows: List[Tuple[datetime, Any]] = []
        for r in rows:
            dt = _parse_utc_iso(r["timestamp"])
            if dt is not None and dt >= cutoff_dt:
                parsed_rows.append((dt, r))

        if not parsed_rows:
            return {"error": "Nessun dato disponibile"}

        parsed_rows.sort(key=lambda item: (item[0], item[1]["id"]))
        values = np.array([float(r["glucose"]) for _, r in parsed_rows], dtype=float)
        timestamps = [dt for dt, _ in parsed_rows]

        mean_g = float(np.mean(values))
        sd_g = float(np.std(values))
        cv_g = (sd_g / mean_g * 100.0) if mean_g > 0 else 0.0
        gmi = 3.31 + 0.02392 * mean_g
        ea1c = (mean_g + 46.7) / 28.7
        a1c_ifcc = (ea1c - 2.15) * 10.929
        mage = _compute_mage(values, sd_g)
        lbgi, hbgi = _compute_lbgi_hbgi(values)

        n = len(values)
        eff_u_low = min(u_low, t_low)
        eff_u_high = max(u_high, t_high)
        very_low = float(np.sum(values < eff_u_low) / n * 100.0)
        low = float(np.sum((values >= eff_u_low) & (values < t_low)) / n * 100.0)
        in_range = float(np.sum((values >= t_low) & (values <= t_high)) / n * 100.0)
        high = float(np.sum((values > t_high) & (values <= eff_u_high)) / n * 100.0)
        very_high = float(np.sum(values > eff_u_high) / n * 100.0)

        # AGP hourly percentiles (0..23)
        hourly_buckets: Dict[int, List[float]] = {h: [] for h in range(24)}
        daily_means: Dict[str, List[float]] = {}
        for ts, val in zip(timestamps, values):
            hourly_buckets[ts.hour].append(float(val))
            day_key = ts.strftime("%Y-%m-%d")
            daily_means.setdefault(day_key, []).append(float(val))

        agp = []
        for h in range(24):
            arr = np.array(hourly_buckets[h]) if hourly_buckets[h] else np.array([mean_g])
            agp.append(
                {
                    "hour": h,
                    "label": f"{h:02d}:00",
                    "p10": round(float(np.percentile(arr, 10)), 1),
                    "p25": round(float(np.percentile(arr, 25)), 1),
                    "p50": round(float(np.percentile(arr, 50)), 1),
                    "p75": round(float(np.percentile(arr, 75)), 1),
                    "p90": round(float(np.percentile(arr, 90)), 1),
                }
            )

        # Daily trend for 90-day A1c projection
        sorted_days = sorted(daily_means.keys())
        daily_series = [
            {
                "date": d,
                "mean_glucose": round(float(np.mean(daily_means[d])), 1),
                "gmi": round(3.31 + 0.02392 * float(np.mean(daily_means[d])), 2),
                "tir": round(float(np.mean([(t_low <= v <= t_high) for v in daily_means[d]]) * 100.0), 1),
            }
            for d in sorted_days
        ]

        # A1c ML projection (30, 60, 90 days)
        a1c_projection = _project_a1c_trajectory(daily_series, gmi)

        # Pattern detection
        patterns = _detect_clinical_patterns(agp, values, timestamps, cv_g, in_range, t_low, t_high)

        return {
            "days": days,
            "readings_count": n,
            "mean_glucose": round(mean_g, 1),
            "median_glucose": round(float(np.median(values)), 1),
            "min_glucose": round(float(np.min(values)), 1),
            "max_glucose": round(float(np.max(values)), 1),
            "sd": round(sd_g, 1),
            "cv": round(cv_g, 1),
            "gmi": round(gmi, 2),
            "ea1c": round(ea1c, 2),
            "a1c_ifcc": round(a1c_ifcc, 1),
            "mage": mage,
            "lbgi": lbgi,
            "hbgi": hbgi,
            "tir": {
                "very_low": round(very_low, 1),
                "low": round(low, 1),
                "in_range": round(in_range, 1),
                "high": round(high, 1),
                "very_high": round(very_high, 1),
            },
            "agp": agp,
            "daily_series": daily_series,
            "a1c_projection": a1c_projection,
            "patterns": patterns,
        }


def _project_a1c_trajectory(daily_series: List[Dict[str, Any]], current_gmi: float) -> Dict[str, Any]:
    """Project 30, 60, 90-day GMI/A1c using weighted linear trend over recent daily means."""
    if len(daily_series) < 3:
        return {
            "current_gmi": round(current_gmi, 2),
            "projected_30d": round(current_gmi, 2),
            "projected_60d": round(current_gmi, 2),
            "projected_90d": round(current_gmi, 2),
            "trend_direction": "stable",
            "slope_per_week": 0.0,
        }

    y = np.array([d["gmi"] for d in daily_series], dtype=float)
    x = np.arange(len(y), dtype=float)
    # Exponentially weight recent days more heavily
    weights = np.exp(np.linspace(-1.0, 0.0, len(y)))
    coeffs = np.polyfit(x, y, 1, w=weights)
    slope_per_day = float(coeffs[0])
    # Dampen long-term extrapolation to stay physiologically realistic
    damped_slope = max(-0.015, min(0.015, slope_per_day))

    p30 = max(5.2, min(11.0, current_gmi + damped_slope * 15.0))
    p60 = max(5.2, min(11.0, current_gmi + damped_slope * 25.0))
    p90 = max(5.2, min(11.0, current_gmi + damped_slope * 32.0))

    if damped_slope > 0.003:
        direction = "rising"
    elif damped_slope < -0.003:
        direction = "improving"
    else:
        direction = "stable"

    return {
        "current_gmi": round(current_gmi, 2),
        "projected_30d": round(p30, 2),
        "projected_60d": round(p60, 2),
        "projected_90d": round(p90, 2),
        "trend_direction": direction,
        "slope_per_week": round(damped_slope * 7.0, 3),
    }


def _detect_clinical_patterns(
    agp: List[Dict[str, Any]],
    values: np.ndarray,
    timestamps: List[datetime],
    cv: float,
    tir: float,
    t_low: int,
    t_high: int,
) -> List[Dict[str, str]]:
    """Detect actionable clinical patterns from CGM & AGP data."""
    patterns: List[Dict[str, str]] = []

    # 1. Dawn phenomenon check (03:00 vs 07:00 median)
    h3 = next((a["p50"] for a in agp if a["hour"] == 3), None)
    h7 = next((a["p50"] for a in agp if a["hour"] == 7), None)
    if h3 is not None and h7 is not None and (h7 - h3) >= 18.0:
        patterns.append(
            {
                "id": "dawn_phenomenon",
                "severity": "warning",
                "title": "Fenomeno dell'Alba Rilevato",
                "description": f"La mediana glicemica sale di +{round(h7 - h3)} mg/dL tra le 03:00 e le 07:00.",
            }
        )

    # 2. Nocturnal hypoglycemia check (00:00 - 06:00)
    night_lows = sum(1 for ts, v in zip(timestamps, values) if 0 <= ts.hour < 6 and v < t_low)
    if night_lows >= 3:
        patterns.append(
            {
                "id": "nocturnal_hypo",
                "severity": "danger",
                "title": "Rischio Ipoglicemia Notturna",
                "description": f"Rilevati {night_lows} campioni sotto {t_low} mg/dL nella fascia 00:00–06:00.",
            }
        )

    # 3. Glycemic variability
    if cv > 36.0:
        patterns.append(
            {
                "id": "high_variability",
                "severity": "warning",
                "title": "Variabilità Glicemica Elevata",
                "description": f"CV% attuale pari a {cv:.1f}% (obiettivo clinico < 36%). Considerare pre-bolo anticipato.",
            }
        )
    else:
        patterns.append(
            {
                "id": "stable_variability",
                "severity": "success",
                "title": "Stabilità Glicemica Ottimale",
                "description": f"CV% pari a {cv:.1f}% e Time in Range al {tir:.1f}%.",
            }
        )

    # 4. Afternoon/Post-lunch peak check (13:00 - 16:00)
    post_lunch = [a["p75"] for a in agp if 13 <= a["hour"] <= 15]
    if post_lunch and max(post_lunch) > t_high:
        patterns.append(
            {
                "id": "post_lunch_spike",
                "severity": "info",
                "title": "Picco Post-Prandiale Pomeridiano",
                "description": f"Il 75° percentile raggiunge {round(max(post_lunch))} mg/dL dopo pranzo (13:00–15:00).",
            }
        )

    return patterns


def predict_glucose_ml(horizon_minutes: int = 120) -> Dict[str, Any]:
    """
    Train a scikit-learn HistGradientBoostingRegressor on the user's 5-minute resampled
    CGM history and forecast glucose up to +180 minutes (+15..+180)
    with P10/P90 uncertainty bands and hypo/hyper risk probabilities.
    """
    with get_db() as conn:
        all_rows = conn.execute(
            "SELECT id, timestamp, glucose, iob, cob FROM glucose_readings ORDER BY id ASC"
        ).fetchall()

    hasher = hashlib.blake2b(digest_size=16)
    for r in all_rows:
        g_val = float(r["glucose"]) if r["glucose"] is not None else None
        g_repr = f"{g_val:.17g}" if g_val is not None else "None"
        hasher.update(
            f"{int(r['id'])}|{r['timestamp']!r}|{g_repr}|{r['iob']!r}|{r['cob']!r}\n".encode("utf-8")
        )

    cache_key = (
        str(Path(db_mod.DB_PATH).resolve()),
        hasher.hexdigest(),
        int(horizon_minutes),
    )

    now_mono = time.monotonic()
    with _PREDICT_CACHE_LOCK:
        cached = _PREDICT_CACHE.get(cache_key)
        if cached is not None:
            cached_at, cached_val = cached
            if (now_mono - cached_at) < _PREDICT_CACHE_TTL_SEC:
                _PREDICT_CACHE.move_to_end(cache_key)
                return _copy_prediction_result(cached_val)
            del _PREDICT_CACHE[cache_key]

    cutoff_dt = datetime.now(timezone.utc) - timedelta(days=14)
    rows = all_rows

    def _insufficient() -> Dict[str, Any]:
        return {
            "horizon_minutes": horizon_minutes,
            "points": [],
            "hypo_risk_pct": 0.0,
            "hyper_risk_pct": 0.0,
            "model_name": "InsufficientData",
        }

    def _store_and_return(res: Dict[str, Any]) -> Dict[str, Any]:
        with _PREDICT_CACHE_LOCK:
            _PREDICT_CACHE[cache_key] = (time.monotonic(), res)
            _PREDICT_CACHE.move_to_end(cache_key)
            while len(_PREDICT_CACHE) > _PREDICT_CACHE_MAXSIZE:
                _PREDICT_CACHE.popitem(last=False)
        return _copy_prediction_result(res)

    parsed_rows: List[Tuple[datetime, Any]] = []
    for r in rows:
        dt = _parse_utc_iso(r["timestamp"])
        if dt is not None and dt >= cutoff_dt:
            parsed_rows.append((dt, r))

    if len(parsed_rows) < 60:
        return _store_and_return(_insufficient())

    parsed_rows.sort(key=lambda item: (item[0], item[1]["id"]))

    # Resample onto uniform 5-minute grid by taking nearest/bucketed points
    buckets: Dict[int, Tuple[datetime, float, float, float]] = {}
    for dt, r in parsed_rows:
        epoch_5m = int(dt.timestamp() // 300)
        buckets[epoch_5m] = (dt, float(r["glucose"]), float(r["iob"] or 0.0), float(r["cob"] or 0.0))

    keys = sorted(buckets.keys())
    # Interpolate small gaps so we have a clean 5-min sequence
    series_t: List[datetime] = []
    series_g: List[float] = []
    series_iob: List[float] = []
    series_cob: List[float] = []

    for idx, k in enumerate(keys):
        dt, g, iob, cob = buckets[k]
        if idx > 0 and k - keys[idx - 1] > 1 and k - keys[idx - 1] <= 6:
            gap = k - keys[idx - 1]
            prev_dt, prev_g, prev_iob, prev_cob = buckets[keys[idx - 1]]
            for step in range(1, gap):
                frac = step / gap
                series_t.append(prev_dt + timedelta(minutes=5 * step))
                series_g.append(prev_g + (g - prev_g) * frac)
                series_iob.append(prev_iob + (iob - prev_iob) * frac)
                series_cob.append(prev_cob + (cob - prev_cob) * frac)
        series_t.append(dt)
        series_g.append(g)
        series_iob.append(iob)
        series_cob.append(cob)

    g_arr = np.array(series_g, dtype=float)
    iob_arr = np.array(series_iob, dtype=float)
    cob_arr = np.array(series_cob, dtype=float)

    # Build feature matrix for lag=12 (60 min lookback)
    # Features: g(t), g(t-3) [15m], g(t-6) [30m], g(t-12) [60m], vel_15m, accel, sin_h, cos_h, iob, cob
    n_total = len(g_arr)
    if n_total < 40:
        return _store_and_return(_insufficient())

    def make_features(idx: int) -> List[float]:
        g0 = g_arr[idx]
        g15 = g_arr[max(0, idx - 3)]
        g30 = g_arr[max(0, idx - 6)]
        g60 = g_arr[max(0, idx - 12)]
        vel = (g0 - g15) / 15.0
        prev_vel = (g15 - g30) / 15.0
        accel = vel - prev_vel
        h = series_t[idx].hour + series_t[idx].minute / 60.0
        return [
            g0,
            g15,
            g30,
            g60,
            vel,
            accel,
            math.sin(2 * math.pi * h / 24.0),
            math.cos(2 * math.pi * h / 24.0),
            iob_arr[idx],
            cob_arr[idx],
        ]

    # Direct multi-horizon targets in 5-min steps: +15m(3) .. +180m(36)
    horizons_steps = [3, 6, 9, 12, 18, 24, 30, 36]
    horizons_steps = [s for s in horizons_steps if s * 5 <= horizon_minutes]

    # Latest reading (use exact latest chronologically sorted row for anchor)
    anchor_dt, latest_row = parsed_rows[-1]
    anchor_g = float(latest_row["glucose"])
    x_now = np.array([make_features(n_total - 1)], dtype=float)
    # Override g0 with exact latest reading
    x_now[0, 0] = anchor_g

    forecast_points: List[Dict[str, Any]] = []
    preds_60m: List[Tuple[float, float]] = []

    for steps_ahead in horizons_steps:
        if n_total - steps_ahead <= 12:
            continue
        X_train = []
        y_train = []
        for i in range(12, n_total - steps_ahead):
            X_train.append(make_features(i))
            # Predict delta from current glucose for better generalization
            y_train.append(g_arr[i + steps_ahead] - g_arr[i])

        if len(X_train) < 5:
            continue

        X_mat = np.array(X_train, dtype=float)
        y_vec = np.array(y_train, dtype=float)

        model = HistGradientBoostingRegressor(
            max_iter=60,
            max_depth=4,
            learning_rate=0.08,
            l2_regularization=1.0,
            random_state=42,
        )
        model.fit(X_mat, y_vec)

        pred_delta = float(model.predict(x_now)[0])
        # Residual std for confidence band
        train_preds = model.predict(X_mat[-min(200, len(X_mat)):])
        resid_std = float(np.std(y_vec[-min(200, len(y_vec)):] - train_preds))
        resid_std = max(8.0, min(42.0, resid_std))

        pred_g = max(40.0, min(380.0, anchor_g + pred_delta))
        p10 = max(40.0, pred_g - 1.28 * resid_std)
        p90 = min(380.0, pred_g + 1.28 * resid_std)

        mins = steps_ahead * 5
        target_ts = anchor_dt + timedelta(minutes=mins)
        forecast_points.append(
            {
                "minutes_ahead": mins,
                "timestamp": target_ts.isoformat(),
                "predicted": round(pred_g, 1),
                "p10": round(p10, 1),
                "p90": round(p90, 1),
                "std": round(resid_std, 1),
            }
        )
        if mins <= 60:
            preds_60m.append((pred_g, resid_std))

    if not forecast_points:
        return _store_and_return(_insufficient())

    # Compute normal-CDF hypo (<70) and hyper (>180) risk in next 60m
    hypo_risk = 0.0
    hyper_risk = 0.0
    for mu, sigma in preds_60m:
        z_hypo = (70.0 - mu) / max(sigma, 1.0)
        p_hypo = 0.5 * (1.0 + math.erf(z_hypo / math.sqrt(2.0)))
        hypo_risk = max(hypo_risk, p_hypo * 100.0)

        z_hyper = (180.0 - mu) / max(sigma, 1.0)
        p_hyper = 1.0 - 0.5 * (1.0 + math.erf(z_hyper / math.sqrt(2.0)))
        hyper_risk = max(hyper_risk, p_hyper * 100.0)

    result = {
        "model_name": "HistGradientBoostingRegressor (scikit-learn)",
        "training_samples": n_total,
        "anchor_glucose": round(anchor_g, 1),
        "anchor_timestamp": anchor_dt.isoformat(),
        "horizon_minutes": horizon_minutes,
        "hypo_risk_pct": round(hypo_risk, 1),
        "hyper_risk_pct": round(hyper_risk, 1),
        "points": forecast_points,
    }
    return _store_and_return(result)


def detect_multimodal_anomalies() -> List[Dict[str, Any]]:
    """
    Detect multimodal anomalies combining CGM glucose trends, personal z-score baseline,
    and smart-device wearable biometrics (stress, HRV, sleep, heart rate, workouts).
    """
    now = datetime.now(timezone.utc).replace(microsecond=0)
    with get_db() as conn:
        latest_g = _fetch_latest_valid_row(conn, "glucose_readings")
        latest_v = _fetch_latest_valid_row(conn, "vitals")
        profile = conn.execute("SELECT * FROM user_profile WHERE id = 1").fetchone()

        cutoff_7d_dt = now - timedelta(days=7)
        sql_cutoff_7d = (cutoff_7d_dt - timedelta(hours=14)).isoformat()
        raw_hist_rows = conn.execute(
            "SELECT timestamp, glucose FROM glucose_readings WHERE timestamp >= ?",
            (sql_cutoff_7d,),
        ).fetchall()
        hist_rows = [
            r
            for r in raw_hist_rows
            if (dt := _parse_utc_iso(r["timestamp"])) is not None and dt >= cutoff_7d_dt
        ]

        detected: List[Dict[str, str]] = []
        if not latest_g:
            return []

        g_val = float(latest_g["glucose"])
        rate = float(latest_g["trend_rate"])
        t_low = profile["target_low"] if profile else 70
        t_high = profile["target_high"] if profile else 180

        if len(hist_rows) >= 20:
            arr = np.array([float(r["glucose"]) for r in hist_rows], dtype=float)
            mean_g = float(np.mean(arr))
            sd_g = max(10.0, float(np.std(arr)))
            z_score = (g_val - mean_g) / sd_g
        else:
            mean_g, sd_g, z_score = 120.0, 25.0, 0.0

        stress = int(latest_v["stress_level"]) if latest_v and "stress_level" in latest_v.keys() else 28
        hrv = int(latest_v["hrv"]) if latest_v else 50
        sleep_h = float(latest_v["sleep_hours"]) if latest_v and "sleep_hours" in latest_v.keys() else 7.4
        sleep_sc = int(latest_v["sleep_score"]) if latest_v else 82
        hr = int(latest_v["heart_rate"]) if latest_v else 72
        device = latest_v["device_source"] if latest_v and "device_source" in latest_v.keys() else "apple_watch"

        # 1. High stress / low HRV + elevated or rising glucose
        if (stress >= 65 or hrv <= 28) and (g_val > t_high or rate >= 1.2):
            detected.append(
                {
                    "anomaly_type": "stress_hyperglycemia",
                    "severity": "warning",
                    "title": "Stress Elevato & Resistenza Insulinica",
                    "metrics_summary": (
                        f"Smartwatch ({device}) segnala Stress {stress}/100 e HRV {hrv} ms, "
                        f"con glicemia a {g_val:.0f} mg/dL ({rate:+.2f} mg/dL/min)."
                    ),
                }
            )

        # 2. Poor sleep + glycemic excursion
        if (sleep_h < 6.0 or sleep_sc < 65) and (g_val > t_high or g_val < t_low or abs(rate) > 1.5):
            detected.append(
                {
                    "anomaly_type": "sleep_glycemic_shift",
                    "severity": "warning",
                    "title": "Impatto Sonno Scarso su Glicemia",
                    "metrics_summary": (
                        f"Sonno rilevato: {sleep_h:.1f}h (Sleep Score {sleep_sc}/100), "
                        f"glicemia attuale {g_val:.0f} mg/dL."
                    ),
                }
            )

        # 3. Sudden unexplained glucose spike or high z-score
        if g_val > t_high and (z_score >= 1.8 or rate >= 2.2) and float(latest_g["cob"]) < 5.0:
            detected.append(
                {
                    "anomaly_type": "unexplained_spike",
                    "severity": "danger",
                    "title": "Picco Glicemico Anomalo (senza COB)",
                    "metrics_summary": (
                        f"Glicemia {g_val:.0f} mg/dL (Z-score +{z_score:.1f} vs media 7g {mean_g:.0f} mg/dL, "
                        f"trend {rate:+.2f} mg/dL/min) con COB {latest_g['cob']}g."
                    ),
                }
            )

        # 4. Hypoglycemia or rapid drop
        if g_val < t_low or (g_val < 95 and rate <= -1.8):
            detected.append(
                {
                    "anomaly_type": "hypo_alert",
                    "severity": "danger",
                    "title": "Allerta Calo / Ipoglicemia",
                    "metrics_summary": (
                        f"Glicemia {g_val:.0f} mg/dL (trend {rate:+.2f} mg/dL/min), "
                        f"IOB {latest_g['iob']}U, FC {hr} bpm."
                    ),
                }
            )

        # Persist new anomalies if not already logged in the last 30 minutes
        cutoff_dt = now - timedelta(minutes=30)
        open_rows = conn.execute(
            "SELECT anomaly_type, timestamp FROM anomalies WHERE status = 'open'"
        ).fetchall()
        recent_open_types = set()
        for row in open_rows:
            dt = _parse_utc_iso(row["timestamp"])
            if dt is not None and dt >= cutoff_dt:
                recent_open_types.add(row["anomaly_type"])

        for item in detected:
            if item["anomaly_type"] not in recent_open_types:
                conn.execute(
                    "INSERT INTO anomalies (timestamp, anomaly_type, severity, title, metrics_summary, status) "
                    "VALUES (?, ?, ?, ?, ?, 'open')",
                    (now.isoformat(), item["anomaly_type"], item["severity"], item["title"], item["metrics_summary"]),
                )
                recent_open_types.add(item["anomaly_type"])
        conn.commit()

        rows = conn.execute(
            "SELECT * FROM anomalies ORDER BY id DESC LIMIT 15"
        ).fetchall()
        return [dict(r) for r in rows]


def compute_endocrinology_report(days: int = 14) -> Dict[str, Any]:
    """
    Compute specialized endocrinological KPIs for the physician backoffice:
    GRI (Glycemia Risk Index), TITR (70-140), MODD, CONGA-2h, ADRR, BGRI,
    TDD & Basal/Bolus ratio, Post-prandial delta, Nocturnal stability,
    Sensor Active %, Wearable-Endocrine correlation, and clinical notifications.
    """
    base = compute_glycemic_metrics(days=days)
    if "error" in base:
        return base

    now = datetime.now(timezone.utc)
    cutoff_dt = now - timedelta(days=days)
    sql_cutoff = (cutoff_dt - timedelta(hours=14)).isoformat()

    with get_db() as conn:
        prof_row = conn.execute("SELECT * FROM user_profile WHERE id = 1").fetchone()
        profile = dict(prof_row) if prof_row else {
            "id": 1,
            "name": "Paziente",
            "age": 34,
            "diabetes_type": "Tipo 1",
            "target_low": 70,
            "target_high": 180,
            "carb_ratio": 10.0,
            "isf": 45.0,
            "basal_units": 18.0,
        }
        raw_readings = conn.execute(
            "SELECT id, timestamp, glucose FROM glucose_readings WHERE timestamp >= ? ORDER BY timestamp ASC, id ASC",
            (sql_cutoff,),
        ).fetchall()
        raw_events = conn.execute(
            "SELECT id, timestamp, event_type, carbs, insulin_units, insulin_type "
            "FROM events WHERE timestamp >= ? ORDER BY timestamp ASC, id ASC",
            (sql_cutoff,),
        ).fetchall()
        raw_vitals = conn.execute(
            "SELECT id, timestamp, heart_rate, hrv, stress_level, sleep_hours, sleep_score "
            "FROM vitals WHERE timestamp >= ? ORDER BY timestamp ASC, id ASC",
            (sql_cutoff,),
        ).fetchall()
        open_anomalies = [
            dict(a)
            for a in conn.execute(
                "SELECT * FROM anomalies WHERE status = 'open' ORDER BY id DESC LIMIT 10"
            ).fetchall()
        ]

    parsed_readings: List[Tuple[datetime, Any]] = []
    for r in raw_readings:
        dt = _parse_utc_iso(r["timestamp"])
        if dt is not None and dt >= cutoff_dt:
            parsed_readings.append((dt, r))
    if not parsed_readings:
        return {"error": "Nessun dato disponibile"}
    parsed_readings.sort(key=lambda item: (item[0], item[1]["id"]))

    parsed_events: List[Tuple[datetime, Any]] = []
    for e in raw_events:
        dt = _parse_utc_iso(e["timestamp"])
        if dt is not None and dt >= cutoff_dt:
            parsed_events.append((dt, e))
    parsed_events.sort(key=lambda item: (item[0], item[1]["id"]))

    vitals: List[Any] = []
    for v in raw_vitals:
        dt = _parse_utc_iso(v["timestamp"])
        if dt is not None and dt >= cutoff_dt:
            vitals.append(v)

    vals = np.array([float(r["glucose"]) for _, r in parsed_readings], dtype=float)
    tss = [dt for dt, _ in parsed_readings]

    # 1. TITR (Time in Tight Range 70-140 mg/dL)
    titr = float(np.mean((vals >= 70.0) & (vals <= 140.0)) * 100.0)

    # 2. GRI (Glycemia Risk Index: 3.0*VLow + 2.4*Low + 1.6*VHigh + 0.8*High)
    tir = base["tir"]
    gri_raw = (
        3.0 * tir["very_low"]
        + 2.4 * tir["low"]
        + 1.6 * tir["very_high"]
        + 0.8 * tir["high"]
    )
    gri = round(min(100.0, gri_raw), 1)
    if gri <= 20:
        gri_zone = "Zona A (Ottimale)"
    elif gri <= 40:
        gri_zone = "Zona B (Basso Rischio)"
    elif gri <= 60:
        gri_zone = "Zona C (Rischio Moderato)"
    elif gri <= 80:
        gri_zone = "Zona D (Rischio Elevato)"
    else:
        gri_zone = "Zona E (Rischio Critico)"

    # 3. MODD (Mean of Daily Differences at matching 15-min slots across consecutive days)
    slot_map: Dict[Tuple[str, int], float] = {}
    for ts, v in zip(tss, vals):
        slot = (ts.hour * 60 + ts.minute) // 15
        slot_map[(ts.strftime("%Y-%m-%d"), slot)] = float(v)
    modd_diffs = []
    days_list = sorted({k[0] for k in slot_map.keys()})
    for idx in range(1, len(days_list)):
        d_prev, d_curr = days_list[idx - 1], days_list[idx]
        for s in range(96):
            if (d_prev, s) in slot_map and (d_curr, s) in slot_map:
                modd_diffs.append(abs(slot_map[(d_curr, s)] - slot_map[(d_prev, s)]))
    modd = round(float(np.mean(modd_diffs)), 1) if modd_diffs else 0.0

    # 4. CONGA-2h (SD of differences between readings ~2 hours apart)
    # Use 5-min bucketed series for clean 2h (24 steps) lag
    bucket_5m: Dict[int, float] = {}
    for ts, v in zip(tss, vals):
        bucket_5m[int(ts.timestamp() // 300)] = float(v)
    conga_diffs = [
        bucket_5m[k] - bucket_5m[k - 24]
        for k in bucket_5m
        if (k - 24) in bucket_5m
    ]
    conga_2h = round(float(np.std(conga_diffs)), 1) if len(conga_diffs) >= 10 else 0.0

    # 5. ADRR (Average Daily Risk Range - Kovatchev)
    daily_risks: Dict[str, Tuple[float, float]] = {}
    for ts, v in zip(tss, vals):
        g = max(20.0, min(600.0, float(v)))
        f_bg = 1.509 * (math.log(g) ** 1.084 - 5.381)
        r_bg = 10.0 * (f_bg ** 2)
        rl = r_bg if f_bg < 0 else 0.0
        rh = r_bg if f_bg > 0 else 0.0
        dk = ts.strftime("%Y-%m-%d")
        prev_l, prev_h = daily_risks.get(dk, (0.0, 0.0))
        daily_risks[dk] = (max(prev_l, rl), max(prev_h, rh))
    adrr = round(float(np.mean([l + h for l, h in daily_risks.values()])), 1) if daily_risks else 0.0
    bgri = round(base["lbgi"] + base["hbgi"], 2)

    # 6. Nocturnal Control (00:00 - 06:00)
    noct_vals = np.array([float(v) for ts, v in zip(tss, vals) if 0 <= ts.hour < 6], dtype=float)
    noct_mean = round(float(np.mean(noct_vals)), 1) if len(noct_vals) else base["mean_glucose"]
    noct_min = round(float(np.min(noct_vals)), 1) if len(noct_vals) else base["min_glucose"]
    noct_cv = round(float(np.std(noct_vals) / np.mean(noct_vals) * 100.0), 1) if len(noct_vals) and np.mean(noct_vals) > 0 else base["cv"]

    # 7. TDD (Total Daily Dose), Basal/Bolus split & Post-Prandial Δ2h
    active_days = max(1, len(daily_risks))
    total_bolus = sum(float(e["insulin_units"] or 0) for _, e in parsed_events if e["event_type"] == "insulin" and e["insulin_type"] != "basal")
    total_basal = sum(float(e["insulin_units"] or 0) for _, e in parsed_events if e["event_type"] == "insulin" and e["insulin_type"] == "basal")
    avg_bolus_day = total_bolus / active_days
    avg_basal_day = total_basal / active_days if total_basal > 0 else float(profile.get("basal_units", 18.0))
    tdd = round(avg_bolus_day + avg_basal_day, 1)
    basal_pct = round((avg_basal_day / tdd * 100.0), 1) if tdd > 0 else 50.0
    bolus_pct = round(100.0 - basal_pct, 1)

    # Post-prandial excursion (mean peak - pre-meal within +2h of meals)
    meal_deltas = []
    for mt, e in parsed_events:
        if e["event_type"] != "meal":
            continue
        pre = [float(v) for ts, v in zip(tss, vals) if -15 <= (ts - mt).total_seconds() / 60.0 <= 5]
        post = [float(v) for ts, v in zip(tss, vals) if 15 <= (ts - mt).total_seconds() / 60.0 <= 135]
        if pre and post:
            meal_deltas.append(max(post) - pre[-1])
    post_prandial_delta = round(float(np.mean(meal_deltas)), 1) if meal_deltas else 0.0

    # 8. Sensor Active Time % (expected 288 5-min slots/day)
    unique_5m_slots = len(bucket_5m)
    expected_slots = active_days * 288
    sensor_active_pct = round(min(100.0, (unique_5m_slots / max(1, expected_slots)) * 100.0), 1)

    # 9. Wearable-Endocrine Summary
    stress_arr = [int(v["stress_level"]) for v in vitals if v["stress_level"] is not None]
    sleep_arr = [float(v["sleep_hours"]) for v in vitals if v["sleep_hours"] is not None]
    hrv_arr = [int(v["hrv"]) for v in vitals if v["hrv"] is not None]
    wearable_summary = {
        "avg_stress": round(float(np.mean(stress_arr)), 1) if stress_arr else 28.0,
        "avg_sleep_hours": round(float(np.mean(sleep_arr)), 1) if sleep_arr else 7.4,
        "avg_hrv": round(float(np.mean(hrv_arr)), 1) if hrv_arr else 50.0,
    }

    # 10. Physician Notifications Queue
    notifications: List[Dict[str, str]] = []
    if tir["low"] + tir["very_low"] >= 4.0:
        notifications.append({
            "priority": "high",
            "category": "Ipoglicemia",
            "title": "Tempo Sotto Range (TBR) sopra soglia ATTD",
            "detail": f"TBR totale {tir['low'] + tir['very_low']:.1f}% (target clinico <4%). Valutare riduzione basale o I:C.",
        })
    if gri > 40.0:
        notifications.append({
            "priority": "high",
            "category": "Rischio Globale",
            "title": f"Glycemia Risk Index elevato ({gri} - {gri_zone})",
            "detail": "Esposizione combinata a ipo/iperglicemia richiede revisione terapeutica.",
        })
    if base["cv"] > 36.0:
        notifications.append({
            "priority": "medium",
            "category": "Variabilità",
            "title": f"CV% superiore al target ({base['cv']}% vs <36%)",
            "detail": f"MAGE {base['mage']} mg/dL, MODD {modd} mg/dL. Verificare timing pre-bolo.",
        })
    if post_prandial_delta > 60.0:
        notifications.append({
            "priority": "medium",
            "category": "Post-Prandiale",
            "title": f"Escursione Post-Prandiale elevata (+{post_prandial_delta} mg/dL)",
            "detail": "Picco medio a 2h dal pasto >60 mg/dL. Considerare anticipo pre-bolo di 10–15 min.",
        })
    if titr < 50.0:
        notifications.append({
            "priority": "info",
            "category": "TITR",
            "title": f"Time in Tight Range (70–140) al {titr:.1f}%",
            "detail": "Target endocrinologico ottimale ≥50% per riduzione rischio microvascolare.",
        })
    for anom in open_anomalies[:3]:
        notifications.append({
            "priority": "high" if anom["severity"] == "danger" else "medium",
            "category": "Sensore + Wearable",
            "title": anom["title"],
            "detail": anom["metrics_summary"],
        })

    return {
        "patient": profile,
        "days": days,
        "base_metrics": base,
        "endocrinology_kpis": {
            "titr_70_140": round(titr, 1),
            "gri": gri,
            "gri_zone": gri_zone,
            "modd": modd,
            "conga_2h": conga_2h,
            "adrr": adrr,
            "bgri": bgri,
            "nocturnal_mean": noct_mean,
            "nocturnal_min": noct_min,
            "nocturnal_cv": noct_cv,
            "tdd": tdd,
            "avg_basal_day": round(avg_basal_day, 1),
            "avg_bolus_day": round(avg_bolus_day, 1),
            "basal_pct": basal_pct,
            "bolus_pct": bolus_pct,
            "post_prandial_delta": post_prandial_delta,
            "sensor_active_pct": sensor_active_pct,
        },
        "wearable_summary": wearable_summary,
        "notifications": notifications,
    }


def apply_live_patient_report(
    patient: Dict[str, Any],
    live_report: Optional[Dict[str, Any]],
    latest_glucose: Optional[Dict[str, Any]],
    latest_vital: Optional[Dict[str, Any]] = None,
    profile: Optional[Any] = None,
) -> List[Dict[str, str]]:
    """
    Synchronize live CGM, wearable vitals, profile, and endocrinology KPIs onto a
    live patient record dict, resetting window-derived KPIs/alerts cleanly when
    live_report has an error or readings are missing.
    """
    if profile is not None:
        p_keys = profile.keys() if hasattr(profile, "keys") else ()
        if "name" in p_keys:
            patient["full_name"] = profile["name"]
        if "age" in p_keys:
            patient["age"] = profile["age"]
        if "diabetes_type" in p_keys:
            patient["diabetes_type"] = profile["diabetes_type"]
        for field in ("target_low", "target_high", "carb_ratio", "isf", "basal_units"):
            if field in p_keys:
                patient[field] = profile[field]

    if latest_vital is not None:
        v_keys = latest_vital.keys() if hasattr(latest_vital, "keys") else ()
        if "heart_rate" in v_keys:
            patient["hr"] = latest_vital["heart_rate"]
        if "hrv" in v_keys:
            patient["hrv"] = latest_vital["hrv"]
        if "spo2" in v_keys:
            patient["spo2"] = latest_vital["spo2"]
        if "systolic_bp" in v_keys:
            patient["bp_sys"] = latest_vital["systolic_bp"]
        if "diastolic_bp" in v_keys:
            patient["bp_dia"] = latest_vital["diastolic_bp"]

    if latest_glucose is not None:
        patient["current_glucose"] = round(float(latest_glucose["glucose"]), 1)
        patient["trend_arrow"] = latest_glucose["trend_arrow"]
    else:
        patient["current_glucose"] = 0.0
        patient["trend_arrow"] = "→"

    if live_report and "error" not in live_report:
        k = live_report["endocrinology_kpis"]
        b = live_report["base_metrics"]
        w = live_report["wearable_summary"]
        patient["tir"] = b["tir"]["in_range"]
        patient["titr"] = k["titr_70_140"]
        patient["tbr"] = round(b["tir"]["low"] + b["tir"]["very_low"], 1)
        patient["tar"] = round(b["tir"]["high"] + b["tir"]["very_high"], 1)
        patient["gmi"] = b["gmi"]
        patient["cv"] = b["cv"]
        patient["gri"] = k["gri"]
        patient["gri_zone"] = k["gri_zone"]
        patient["tdd"] = k["tdd"]
        patient["stress_level"] = int(round(w["avg_stress"]))
        patient["sleep_hours"] = w["avg_sleep_hours"]
        patient["sensor_active_pct"] = k["sensor_active_pct"]
        alerts = [
            {"priority": n["priority"], "title": n["title"], "detail": n["detail"]}
            for n in live_report.get("notifications", [])
        ]
    else:
        v_keys = latest_vital.keys() if (latest_vital is not None and hasattr(latest_vital, "keys")) else ()
        raw_stress = (
            latest_vital["stress_level"]
            if ("stress_level" in v_keys and latest_vital["stress_level"] is not None)
            else None
        )
        raw_sleep = (
            latest_vital["sleep_hours"]
            if ("sleep_hours" in v_keys and latest_vital["sleep_hours"] is not None)
            else None
        )
        patient["tir"] = 0.0
        patient["titr"] = 0.0
        patient["tbr"] = 0.0
        patient["tar"] = 0.0
        patient["gmi"] = 0.0
        patient["cv"] = 0.0
        patient["gri"] = 0.0
        patient["gri_zone"] = "N/D"
        patient["tdd"] = 0.0
        patient["stress_level"] = int(round(float(raw_stress))) if raw_stress is not None else 28
        patient["sleep_hours"] = round(float(raw_sleep), 1) if raw_sleep is not None else 7.4
        patient["sensor_active_pct"] = 0.0
        alerts = []

    patient["alerts"] = alerts
    return alerts


def compute_cohort_dashboard(
    scope: str = "institute",
    physician: str = "Dr.ssa Elena Conti",
    days: int = 14,
) -> Dict[str, Any]:
    """
    Compute cumulative hospital/institute or physician-level cohort KPIs
    and per-patient clinical alerts, keeping the live patient (Antonio Latela)
    synchronized with real-time SQLite telemetry.
    """
    import json

    live_report = compute_endocrinology_report(days=days)

    with get_db() as conn:
        latest_g = _fetch_latest_valid_row(
            conn, "glucose_readings", "id, timestamp, glucose, trend_arrow"
        )
        latest_v = _fetch_latest_valid_row(
            conn, "vitals", "heart_rate, hrv, spo2, systolic_bp, diastolic_bp, stress_level, sleep_hours"
        )
        prof_row = conn.execute("SELECT * FROM user_profile WHERE id = 1").fetchone()
        live_row = conn.execute(
            "SELECT * FROM hospital_patients WHERE is_live_patient = 1 ORDER BY id ASC LIMIT 1"
        ).fetchone()

        if live_row is not None:
            synced = dict(live_row)
            live_alerts = apply_live_patient_report(
                synced,
                live_report=live_report,
                latest_glucose=latest_g,
                latest_vital=latest_v,
                profile=prof_row,
            )
            conn.execute(
                """
                UPDATE hospital_patients
                SET full_name = ?, age = ?, diabetes_type = ?, current_glucose = ?, trend_arrow = ?,
                    tir = ?, titr = ?, tbr = ?, tar = ?, gmi = ?, cv = ?, gri = ?, gri_zone = ?,
                    tdd = ?, stress_level = ?, sleep_hours = ?, sensor_active_pct = ?, alerts_json = ?
                WHERE id = ?
                """,
                (
                    synced["full_name"],
                    synced["age"],
                    synced["diabetes_type"],
                    synced["current_glucose"],
                    synced["trend_arrow"],
                    synced["tir"],
                    synced["titr"],
                    synced["tbr"],
                    synced["tar"],
                    synced["gmi"],
                    synced["cv"],
                    synced["gri"],
                    synced["gri_zone"],
                    synced["tdd"],
                    synced["stress_level"],
                    synced["sleep_hours"],
                    synced["sensor_active_pct"],
                    json.dumps(live_alerts, ensure_ascii=False),
                    synced["id"],
                ),
            )
            conn.commit()

        if scope == "my_patients":
            rows = conn.execute(
                "SELECT * FROM hospital_patients WHERE physician = ? ORDER BY gri DESC",
                (physician,),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM hospital_patients ORDER BY gri DESC"
            ).fetchall()

    patients: List[Dict[str, Any]] = []
    all_alerts: List[Dict[str, Any]] = []
    zone_counts = {"Zona A": 0, "Zona B": 0, "Zona C": 0, "Zona D": 0, "Zona E": 0}

    for r in rows:
        d = dict(r)
        try:
            alerts = json.loads(d.get("alerts_json") or "[]")
        except Exception:
            alerts = []
        d["alerts"] = alerts
        d["high_alerts"] = sum(1 for a in alerts if a.get("priority") == "high")
        d["med_alerts"] = sum(1 for a in alerts if a.get("priority") == "medium")
        d["risk_status"] = "critical" if d["high_alerts"] > 0 else ("warning" if d["med_alerts"] > 0 else "stable")
        patients.append(d)

        for z_key in zone_counts:
            if d["gri_zone"].startswith(z_key):
                zone_counts[z_key] += 1
                break

        for a in alerts:
            all_alerts.append(
                {
                    "patient_id": d["id"],
                    "patient_name": d["full_name"],
                    "physician": d["physician"],
                    "unit_ward": d["unit_ward"],
                    "priority": a.get("priority", "info"),
                    "title": a.get("title", ""),
                    "detail": a.get("detail", ""),
                }
            )

    n = max(1, len(patients))
    summary = {
        "scope": scope,
        "physician": physician,
        "institute": "Policlinico San Matteo — Endocrinologia & Diabetologia",
        "total_patients": len(patients),
        "patients_with_alerts": sum(1 for p in patients if len(p["alerts"]) > 0),
        "critical_alerts_total": sum(p["high_alerts"] for p in patients),
        "patients_on_target_pct": round(sum(1 for p in patients if p["tir"] >= 70.0) / n * 100.0, 1),
        "avg_tir": round(sum(p["tir"] for p in patients) / n, 1),
        "avg_titr": round(sum(p["titr"] for p in patients) / n, 1),
        "avg_gmi": round(sum(p["gmi"] for p in patients) / n, 2),
        "avg_gri": round(sum(p["gri"] for p in patients) / n, 1),
        "avg_cv": round(sum(p["cv"] for p in patients) / n, 1),
        "avg_sensor_active": round(sum(p["sensor_active_pct"] for p in patients) / n, 1),
        "gri_zone_distribution": zone_counts,
    }

    # Sort alerts: high first, then medium, then info
    prio_rank = {"high": 0, "medium": 1, "info": 2}
    all_alerts.sort(key=lambda x: prio_rank.get(x["priority"], 3))

    return {
        "summary": summary,
        "patients": patients,
        "alerts": all_alerts,
    }


def build_therapeutic_decision_support(
    patient: Dict[str, Any],
    labs: List[Dict[str, Any]],
    meds: List[Dict[str, Any]],
    live_report: Dict[str, Any] | None = None,
) -> Dict[str, Any]:
    """
    Generate structured endocrinological therapeutic decision support (CDSS)
    and a 24h modal glucose profile for immediate visual interpretation in the patient record.
    """
    options: List[Dict[str, str]] = []
    tbr = float(patient.get("tbr", 0))
    tar = float(patient.get("tar", 0))
    tir = float(patient.get("tir", 70))
    titr = float(patient.get("titr", 50))
    cv = float(patient.get("cv", 32))
    gri = float(patient.get("gri", 25))
    dtype = patient.get("diabetes_type", "Tipo 1")
    stress = int(patient.get("stress_level", 30))
    sleep_h = float(patient.get("sleep_hours", 7.2))
    basal_u = float(patient.get("basal_units", 18.0))
    med_names = " ".join(
        f"{m.get('name') or ''} {m.get('category') or ''}".lower()
        for m in meds
        if m.get("active", 1)
    )

    # 1. Hypoglycemia / TBR > 4%
    if tbr >= 4.0:
        options.append({
            "category": "Sicurezza Ipoglicemia",
            "priority": "high",
            "title": "Riduzione Basale / Revisione Rapporto I:C",
            "rationale": f"TBR al {tbr}% (soglia ATTD <4%). Rischio ipoglicemico elevato.",
            "action": f"Valutare riduzione insulina basale del 10–15% (da {basal_u}U a {max(4.0, round(basal_u * 0.88, 1))}U) e alleggerimento I:C ai pasti serali.",
            "evidence": "Linee Guida ADA/EASD",
        })

    # 2. Hyperglycemia / TAR > 25%
    if tar > 25.0:
        if "tipo 2" in dtype.lower():
            glp1_sglt2_tokens = (
                "glp-1", "glp1", "glp1_ra", "semaglutide", "ozempic", "rybelsus", "wegovy",
                "liraglutide", "victoza", "saxenda", "dulaglutide", "trulicity",
                "tirzepatide", "mounjaro", "exenatide", "byetta", "bydureon", "lixisenatide",
                "sglt2", "sglt2i", "empagliflozin", "jardiance", "dapagliflozin",
                "forxiga", "farxiga", "canagliflozin", "invokana", "ertugliflozin", "steglatro",
            )
            if not any(tok in med_names for tok in glp1_sglt2_tokens):
                options.append({
                    "category": "Integrazione Farmacologica",
                    "priority": "high",
                    "title": "Valutare Aggiunta GLP-1 RA o SGLT2-inibitore",
                    "rationale": f"TAR >180 mg/dL al {tar}% con GMI {patient.get('gmi')}%. Compenso sub-ottimale.",
                    "action": "Considerare integrazione con agonista recettoriale GLP-1 (protezione CV + calo picchi post-prandiali) o SGLT2i (se eGFR adeguato).",
                    "evidence": "Consensus ADA/EASD T2D",
                })
        else:
            options.append({
                "category": "Ottimizzazione Boli",
                "priority": "high",
                "title": "Anticipo Pre-Bolo & Verifica ISF/I:C",
                "rationale": f"TAR al {tar}% con TITR al {titr}%.",
                "action": f"Anticipare il bolo rapido a 15–20 min prima del pasto e rivalutare I:C (attuale 1:{patient.get('carb_ratio')}g) o ISF ({patient.get('isf')} mg/dL/U).",
                "evidence": "ATTD CGM Consensus",
            })

    # 3. High Glycemic Variability (CV > 36%)
    if cv > 36.0:
        options.append({
            "category": "Variabilità & Nutrizione",
            "priority": "medium",
            "title": "Integrazione Fibre Solubili & Timing Pre-Pasto",
            "rationale": f"CV% pari a {cv}% (>36%) indica ampie oscillazioni glicemiche.",
            "action": "Introdurre pre-carico di fibre solubili/verdure o integrazione con Psillio/Glucomannano prima dei pasti ricchi di CHO per smussare il picco.",
            "evidence": "Nutrizione Clinica",
        })

    # 4. Wearable Stress / Sleep integration
    if stress >= 60 or sleep_h < 6.0:
        options.append({
            "category": "Integrazione Stile di Vita & Wearable",
            "priority": "medium",
            "title": "Gestione Cortisolo, Sonno & Profilo Temporaneo",
            "rationale": f"Smartwatch segnala Stress {stress}/100 e Sonno {sleep_h}h: probabile insulino-resistenza transitoria.",
            "action": "Valutare integrazione serale con Magnesio Bisglicinato (300 mg), protocollo igiene del sonno e incremento temporaneo basale (+10%) nei giorni ad alto stress.",
            "evidence": "Cronobiologia Metabolica",
        })

    # 5. Optimal / Maintenance
    if not options or (tir >= 70.0 and tbr < 4.0 and gri <= 30.0):
        options.append({
            "category": "Mantenimento & Prevenzione",
            "priority": "low",
            "title": "Schema Terapeutico Efficace — Focus su TITR",
            "rationale": f"TIR {tir}%, GRI {gri} ({patient.get('gri_zone')}). Buon compenso globale.",
            "action": "Mantenere l'attuale terapia insulinica/farmacologica; monitorare Vitamina D e profilo lipidico semestrale.",
            "evidence": "Follow-up Standard",
        })

    # Build 24h modal AGP for chart
    if live_report and "base_metrics" in live_report and live_report["base_metrics"].get("agp"):
        modal_agp = live_report["base_metrics"]["agp"]
    else:
        # Synthesize realistic 24h modal profile anchored to patient's GMI/CV
        mean_est = max(85.0, (float(patient.get("gmi", 7.0)) - 3.31) / 0.02392)
        spread = mean_est * (cv / 100.0) * 1.15
        modal_agp = []
        for h in range(24):
            # Circadian + meal bumps at 08:30, 13:30, 20:30
            meal_bump = (
                22.0 * math.exp(-((h - 9.0) ** 2) / 2.2)
                + 28.0 * math.exp(-((h - 14.0) ** 2) / 2.5)
                + 24.0 * math.exp(-((h - 21.0) ** 2) / 2.5)
                - 14.0 * math.exp(-((h - 3.5) ** 2) / 3.0)
            )
            p50 = max(52.0, min(310.0, mean_est - 8.0 + meal_bump))
            modal_agp.append({
                "hour": h,
                "label": f"{h:02d}:00",
                "p10": round(max(45.0, p50 - 1.28 * spread), 1),
                "p25": round(max(50.0, p50 - 0.67 * spread), 1),
                "p50": round(p50, 1),
                "p75": round(min(340.0, p50 + 0.67 * spread), 1),
                "p90": round(min(360.0, p50 + 1.28 * spread), 1),
            })

    return {
        "options": options,
        "modal_agp": modal_agp,
    }
