import math
import random
from datetime import datetime, timedelta, timezone
from typing import Dict, Any, Tuple, List, Optional
from .database import get_db, _parse_utc_iso, _fetch_latest_valid_row


def compute_trend_arrow(rate_mg_per_min: float) -> str:
    """Convert rate of change (mg/dL/min) into Dexcom/Libre-style trend arrow."""
    if rate_mg_per_min >= 3.0:
        return "⇈"
    if rate_mg_per_min >= 2.0:
        return "↑"
    if rate_mg_per_min >= 1.0:
        return "↗"
    if rate_mg_per_min > -1.0:
        return "→"
    if rate_mg_per_min > -2.0:
        return "↘"
    if rate_mg_per_min > -3.0:
        return "↓"
    return "⇊"


def _insulin_activity_remaining(minutes_elapsed: float, duration_min: float = 240.0) -> Tuple[float, float]:
    """
    Return (iob_fraction, current_activity_per_min) for rapid-acting insulin.
    Uses a gamma-like curve peaking around 75 minutes.
    """
    if minutes_elapsed < 0 or minutes_elapsed >= duration_min:
        return 0.0, 0.0
    tau = 55.0
    # Normalized activity peaking at t = tau
    t = minutes_elapsed
    activity = (t / (tau ** 2)) * math.exp(-t / tau)
    # Remaining fraction (1 - CDF of Erlang-2)
    remaining = math.exp(-t / tau) * (1.0 + t / tau)
    return max(0.0, min(1.0, remaining)), activity


def _carb_absorption(minutes_elapsed: float, gi: str = "medium") -> Tuple[float, float]:
    """
    Return (cob_fraction, absorption_rate_per_min) for carbohydrates.
    """
    peak_map = {"high": 30.0, "medium": 50.0, "low": 80.0}
    tau = peak_map.get(gi, 50.0)
    duration = tau * 4.5
    if minutes_elapsed < 0 or minutes_elapsed >= duration:
        return 0.0, 0.0
    t = minutes_elapsed
    rate = (t / (tau ** 2)) * math.exp(-t / tau)
    remaining = math.exp(-t / tau) * (1.0 + t / tau)
    return max(0.0, min(1.0, remaining)), rate


def calculate_iob_cob(conn, ref_time: datetime) -> Tuple[float, float, float, float, float]:
    """
    Calculate current Insulin on Board (U), Carbs on Board (g),
    instantaneous glucose-lowering rate from insulin,
    instantaneous glucose-raising rate from carbs,
    and exercise glucose uptake rate.
    """
    ref_utc = ref_time.replace(tzinfo=timezone.utc) if ref_time.tzinfo is None else ref_time.astimezone(timezone.utc)
    lookback = (ref_utc - timedelta(hours=30)).isoformat()
    lookahead = (ref_utc + timedelta(hours=24)).isoformat()
    rows = conn.execute(
        "SELECT timestamp, event_type, carbs, glycemic_index, insulin_units, insulin_type, duration_min, intensity "
        "FROM events WHERE timestamp >= ? AND timestamp <= ?",
        (lookback, lookahead),
    ).fetchall()

    profile = conn.execute("SELECT carb_ratio, isf FROM user_profile WHERE id = 1").fetchone()
    carb_ratio = profile["carb_ratio"] if profile else 10.0
    isf = profile["isf"] if profile else 45.0
    carb_impact_per_gram = isf / max(carb_ratio, 1.0)  # mg/dL per gram of carb

    total_iob = 0.0
    total_cob = 0.0
    insulin_drop_per_min = 0.0
    carb_rise_per_min = 0.0
    exercise_drop_per_min = 0.0

    for row in rows:
        ev_time = _parse_utc_iso(row["timestamp"])
        if ev_time is None:
            continue
        mins = (ref_utc - ev_time).total_seconds() / 60.0
        if mins < 0 or mins > 360:
            continue

        if row["event_type"] == "insulin" and row["insulin_units"]:
            units = float(row["insulin_units"])
            if row["insulin_type"] == "basal":
                # Basal acts very slowly over 24h; minimal acute spike
                insulin_drop_per_min += (units * isf) / (24.0 * 60.0) * 0.25
            else:
                rem_frac, act = _insulin_activity_remaining(mins)
                total_iob += units * rem_frac
                insulin_drop_per_min += units * isf * act

        elif row["event_type"] == "meal" and row["carbs"]:
            carbs = float(row["carbs"])
            gi = row["glycemic_index"] or "medium"
            rem_frac, rate = _carb_absorption(mins, gi)
            total_cob += carbs * rem_frac
            carb_rise_per_min += carbs * carb_impact_per_gram * rate

        elif row["event_type"] == "exercise":
            dur = max(int(row["duration_min"] or 30), 10)
            intensity_mult = {"light": 0.4, "moderate": 0.85, "vigorous": 1.4}.get(
                row["intensity"] or "moderate", 0.85
            )
            if mins <= dur + 90:
                # Active during exercise + post-exercise sensitivity tail
                decay = 1.0 if mins <= dur else math.exp(-(mins - dur) / 45.0)
                exercise_drop_per_min += intensity_mult * decay

    return (
        round(total_iob, 2),
        round(total_cob, 1),
        insulin_drop_per_min,
        carb_rise_per_min,
        exercise_drop_per_min,
    )


def seed_initial_data(days: int = 14) -> None:
    """Populate 14 days of realistic CGM readings, meals, insulin, and vitals if DB is empty."""
    with get_db() as conn:
        count = conn.execute("SELECT COUNT(*) FROM glucose_readings").fetchone()[0]
        if count > 0:
            return

        now = datetime.now(timezone.utc).replace(microsecond=0)
        start = now - timedelta(days=days)
        rng = random.Random(42)

        # Generate realistic daily meals & insulin events
        events_to_insert: List[Tuple] = []
        vitals_to_insert: List[Tuple] = []

        for d in range(days + 1):
            day_base = (start + timedelta(days=d)).replace(hour=0, minute=0, second=0)
            if day_base > now:
                break

            # Breakfast ~07:30-08:30
            b_time = day_base + timedelta(hours=7, minutes=rng.randint(20, 60))
            if b_time <= now:
                b_carbs = rng.randint(35, 60)
                b_ins = round(b_carbs / 10.0 + rng.uniform(-0.5, 0.5), 1)
                events_to_insert.append(
                    (b_time.isoformat(), "meal", "Colazione (Avena & Frutta)", b_carbs, "medium", 0.0, "rapid", 0, "moderate", "Colazione standard")
                )
                events_to_insert.append(
                    ((b_time - timedelta(minutes=10)).isoformat(), "insulin", "Bolo Colazione", 0.0, "medium", max(1.0, b_ins), "rapid", 0, "moderate", "Pre-bolo 10 min")
                )

            # Lunch ~12:30-13:30
            l_time = day_base + timedelta(hours=12, minutes=rng.randint(25, 70))
            if l_time <= now:
                l_carbs = rng.randint(55, 85)
                l_ins = round(l_carbs / 10.0 + rng.uniform(-0.8, 0.8), 1)
                events_to_insert.append(
                    (l_time.isoformat(), "meal", "Pranzo (Pasta / Riso & Verdure)", l_carbs, "medium", 0.0, "rapid", 0, "moderate", "Pasto bilanciato")
                )
                events_to_insert.append(
                    ((l_time - timedelta(minutes=12)).isoformat(), "insulin", "Bolo Pranzo", 0.0, "medium", max(1.5, l_ins), "rapid", 0, "moderate", "")
                )

            # Afternoon exercise every ~2 days
            if d % 2 == 0:
                ex_time = day_base + timedelta(hours=17, minutes=rng.randint(0, 45))
                if ex_time <= now:
                    events_to_insert.append(
                        (ex_time.isoformat(), "exercise", "Corsa / Camminata Veloce", 0.0, "medium", 0.0, "rapid", rng.randint(30, 50), "moderate", "Attività aerobica")
                    )

            # Dinner ~19:45-20:45
            d_time = day_base + timedelta(hours=19, minutes=rng.randint(30, 75))
            if d_time <= now:
                d_carbs = rng.randint(45, 75)
                d_ins = round(d_carbs / 10.0 + rng.uniform(-0.6, 0.6), 1)
                events_to_insert.append(
                    (d_time.isoformat(), "meal", "Cena (Proteine & Carboidrati)", d_carbs, "low", 0.0, "rapid", 0, "moderate", "")
                )
                events_to_insert.append(
                    ((d_time - timedelta(minutes=10)).isoformat(), "insulin", "Bolo Cena", 0.0, "medium", max(1.5, d_ins), "rapid", 0, "moderate", "")
                )

            # Basal insulin at 22:00
            basal_time = day_base + timedelta(hours=22)
            if basal_time <= now:
                events_to_insert.append(
                    (basal_time.isoformat(), "insulin", "Basale Serale", 0.0, "medium", 18.0, "basal", 0, "moderate", "Lantus/Tresiba")
                )

            # Vitals every 2 hours
            for h in range(0, 24, 2):
                v_time = day_base + timedelta(hours=h)
                if v_time > now:
                    break
                is_night = h < 6 or h >= 23
                hr = rng.randint(54, 66) if is_night else rng.randint(68, 86)
                hrv = rng.randint(52, 78) if is_night else rng.randint(38, 60)
                sys_bp = rng.randint(108, 122) if is_night else rng.randint(115, 130)
                dia_bp = rng.randint(66, 76) if is_night else rng.randint(72, 82)
                spo2 = round(rng.uniform(96.8, 99.2), 1)
                temp = round(rng.uniform(36.2, 36.8), 1)
                steps = 0 if is_night else rng.randint(450, 1500) * max(1, (h - 4) // 2)
                sleep_score = rng.randint(75, 92)
                stress_level = rng.randint(16, 28) if is_night else rng.randint(20, 40)
                sleep_hours = round(rng.uniform(6.9, 8.0), 1)
                deep_sleep_min = rng.randint(80, 118)
                active_calories = 0 if is_night else min(950, rng.randint(40, 110) * max(1, (h - 4) // 2))
                resting_hr = rng.randint(57, 63)
                vitals_to_insert.append(
                    (
                        v_time.isoformat(),
                        hr,
                        hrv,
                        sys_bp,
                        dia_bp,
                        spo2,
                        temp,
                        min(steps, 12500),
                        sleep_score,
                        stress_level,
                        sleep_hours,
                        deep_sleep_min,
                        active_calories,
                        resting_hr,
                        "apple_watch",
                    )
                )

        conn.executemany(
            "INSERT INTO events (timestamp, event_type, title, carbs, glycemic_index, insulin_units, insulin_type, duration_min, intensity, notes) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            events_to_insert,
        )
        conn.executemany(
            "INSERT INTO vitals (timestamp, heart_rate, hrv, systolic_bp, diastolic_bp, spo2, body_temp, steps, sleep_score, stress_level, sleep_hours, deep_sleep_min, active_calories, resting_hr, device_source) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            vitals_to_insert,
        )

        # Simulate CGM curve from start to now:
        # 5-min steps for older history, 30-sec steps for the last 90 minutes
        readings_to_insert: List[Tuple] = []
        glucose = 118.0
        prev_glucose = 118.0
        cur_t = start
        switch_30s = now - timedelta(minutes=90)

        # Pre-index events by timestamp for fast lookup during seeding
        parsed_events = []
        for ev in events_to_insert:
            parsed_events.append((datetime.fromisoformat(ev[0]), ev[1], ev[3], ev[4], ev[5], ev[6], ev[7], ev[8]))

        while cur_t <= now:
            dt_min = 0.5 if cur_t >= switch_30s else 5.0

            # Compute physiological drivers
            iob = 0.0
            cob = 0.0
            ins_drop = 0.0
            carb_rise = 0.0
            ex_drop = 0.0

            for ev_t, ev_type, carbs, gi, ins_u, ins_type, dur, intensity in parsed_events:
                mins = (cur_t - ev_t).total_seconds() / 60.0
                if mins < 0 or mins > 360:
                    continue
                if ev_type == "insulin" and ins_u:
                    if ins_type == "basal":
                        ins_drop += (ins_u * 45.0) / 1440.0 * 0.25
                    else:
                        rem, act = _insulin_activity_remaining(mins)
                        iob += ins_u * rem
                        ins_drop += ins_u * 45.0 * act
                elif ev_type == "meal" and carbs:
                    rem, rate = _carb_absorption(mins, gi)
                    cob += carbs * rem
                    carb_rise += carbs * 4.5 * rate
                elif ev_type == "exercise":
                    d_min = max(dur, 10)
                    mult = {"light": 0.4, "moderate": 0.85, "vigorous": 1.4}.get(intensity, 0.85)
                    if mins <= d_min + 90:
                        decay = 1.0 if mins <= d_min else math.exp(-(mins - d_min) / 45.0)
                        ex_drop += mult * decay

            # Circadian dawn phenomenon (04:00 - 08:00 local-ish)
            hour = cur_t.hour + cur_t.minute / 60.0
            dawn = 0.22 * math.exp(-((hour - 6.0) ** 2) / 2.5)
            # Gentle mean-reversion basal homeostasis around 110 mg/dL
            basal_drift = (112.0 - glucose) * 0.004

            noise = rng.gauss(0, 0.65 if dt_min == 0.5 else 1.8)
            delta = (carb_rise - ins_drop - ex_drop + dawn + basal_drift) * dt_min + noise
            prev_glucose = glucose
            glucose = max(42.0, min(360.0, glucose + delta))

            rate_per_min = (glucose - prev_glucose) / dt_min
            arrow = compute_trend_arrow(rate_per_min)

            readings_to_insert.append(
                (
                    cur_t.isoformat(),
                    round(glucose, 1),
                    round(rate_per_min, 2),
                    arrow,
                    round(iob, 2),
                    round(cob, 1),
                    "cgm_sim",
                )
            )
            cur_t += timedelta(minutes=dt_min)

        conn.executemany(
            "INSERT INTO glucose_readings (timestamp, glucose, trend_rate, trend_arrow, iob, cob, source) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            readings_to_insert,
        )
        conn.commit()


def step_simulation(force: bool = False) -> Dict[str, Any] | None:
    """
    Generate one new 30-second CGM reading based on physiological state,
    active events (IOB/COB/exercise), and selected simulation scenario.
    """
    with get_db() as conn:
        profile = conn.execute("SELECT * FROM user_profile WHERE id = 1").fetchone()
        if profile and profile["simulation_paused"] and not force:
            return None

        scenario = profile["simulation_scenario"] if profile else "normal"
        last = _fetch_latest_valid_row(conn, "glucose_readings")

        now = datetime.now(timezone.utc).replace(microsecond=0)
        last_glucose = float(last["glucose"]) if last else 115.0
        last_rate = float(last["trend_rate"]) if last else 0.0

        # Ensure strictly increasing UTC timestamp even if forced rapidly
        if last:
            last_dt_raw = _parse_utc_iso(last["timestamp"])
            if last_dt_raw is not None:
                last_dt = last_dt_raw.replace(microsecond=0)
                if now <= last_dt_raw:
                    now = last_dt + timedelta(seconds=30)

        iob, cob, ins_drop, carb_rise, ex_drop = calculate_iob_cob(conn, now)

        hour = now.hour + now.minute / 60.0
        dawn = 0.22 * math.exp(-((hour - 6.0) ** 2) / 2.5)
        basal_drift = (112.0 - last_glucose) * 0.004

        # Scenario modifiers (per minute)
        scenario_drift = 0.0
        if scenario == "post_meal_spike":
            scenario_drift = 1.8 if last_glucose < 235 else -0.2
        elif scenario == "hypo_risk":
            scenario_drift = -1.6 if last_glucose > 62 else 0.1
        elif scenario == "dawn_phenomenon":
            scenario_drift = 1.1 if last_glucose < 195 else 0.0
        elif scenario == "exercise_drop":
            scenario_drift = -1.2 if last_glucose > 70 else 0.1

        dt_min = 0.5  # 30 seconds
        noise = random.gauss(0, 0.55)
        raw_rate = carb_rise - ins_drop - ex_drop + dawn + basal_drift + scenario_drift
        # Smooth rate with momentum
        smoothed_rate = 0.65 * raw_rate + 0.35 * last_rate
        new_glucose = max(40.0, min(380.0, last_glucose + smoothed_rate * dt_min + noise))
        actual_rate = max(-4.5, min(4.5, (new_glucose - last_glucose) / dt_min))
        arrow = compute_trend_arrow(actual_rate)

        conn.execute(
            "INSERT INTO glucose_readings (timestamp, glucose, trend_rate, trend_arrow, iob, cob, source) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                now.isoformat(),
                round(new_glucose, 1),
                round(actual_rate, 2),
                arrow,
                iob,
                cob,
                "cgm_sim",
            ),
        )

        # Periodically update vitals (~every 10 readings or if last vital > 5 min old)
        last_vital = _fetch_latest_valid_row(conn, "vitals")
        last_vital_dt = _parse_utc_iso(last_vital["timestamp"]) if last_vital else None
        if not last_vital or last_vital_dt is None or (now - last_vital_dt).total_seconds() >= 300:
            is_night = now.hour < 6 or now.hour >= 23
            last_hr = int(last_vital["heart_rate"]) if last_vital else 72
            target_hr = (62 if is_night else 74) + (12 if ex_drop > 0.2 else 0)
            hr = max(48, min(165, int(round(last_hr + 0.15 * (target_hr - last_hr) + random.randint(-2, 2)))))

            last_hrv = int(last_vital["hrv"]) if last_vital else 50
            target_hrv = 60 if is_night else 48
            hrv = max(20, min(110, int(round(last_hrv + 0.12 * (target_hrv - last_hrv) + random.randint(-2, 2)))))

            last_sys = int(last_vital["systolic_bp"]) if last_vital else 118
            target_sys = 114 if is_night else 120
            sys_bp = max(95, min(155, int(round(last_sys + 0.15 * (target_sys - last_sys) + random.randint(-2, 2)))))

            last_dia = int(last_vital["diastolic_bp"]) if last_vital else 76
            target_dia = 72 if is_night else 78
            dia_bp = max(60, min(98, int(round(last_dia + 0.15 * (target_dia - last_dia) + random.randint(-2, 2)))))

            last_spo2 = float(last_vital["spo2"]) if last_vital else 98.2
            spo2 = round(max(94.0, min(100.0, last_spo2 + 0.2 * (98.2 - last_spo2) + random.uniform(-0.15, 0.15))), 1)

            last_temp = float(last_vital["body_temp"]) if last_vital else 36.5
            temp = round(max(35.8, min(38.0, last_temp + 0.2 * (36.5 - last_temp) + random.uniform(-0.04, 0.04))), 1)

            new_day = last_vital_dt is None or last_vital_dt.date() < now.date()
            prev_steps = 0 if new_day else int(last_vital["steps"])
            prev_cals = 0 if new_day else (
                int(last_vital["active_calories"])
                if "active_calories" in last_vital.keys() and last_vital["active_calories"] is not None
                else 0
            )
            step_inc = 0 if now.hour < 6 else random.randint(15, 120)
            cal_inc = 0 if now.hour < 6 else random.randint(2, 18)
            steps = min(35000, prev_steps + step_inc)
            active_calories = min(4000, prev_cals + cal_inc)

            last_ss = int(last_vital["sleep_score"]) if last_vital and last_vital["sleep_score"] is not None else 82
            sleep_score = max(0, min(100, int(round(last_ss + 0.15 * (82 - last_ss)))))

            last_stress = (
                int(last_vital["stress_level"])
                if last_vital and "stress_level" in last_vital.keys() and last_vital["stress_level"] is not None
                else 28
            )
            target_stress = 22 if is_night else 28
            stress_level = max(5, min(95, int(round(last_stress + 0.15 * (target_stress - last_stress) + random.randint(-2, 2)))))

            last_sh = (
                float(last_vital["sleep_hours"])
                if last_vital and "sleep_hours" in last_vital.keys() and last_vital["sleep_hours"] is not None
                else 7.4
            )
            sleep_hours = round(max(0.0, min(14.0, last_sh + 0.12 * (7.4 - last_sh))), 1)

            last_ds = (
                int(last_vital["deep_sleep_min"])
                if last_vital and "deep_sleep_min" in last_vital.keys() and last_vital["deep_sleep_min"] is not None
                else 95
            )
            deep_sleep_min = max(0, min(300, int(round(last_ds + 0.12 * (95 - last_ds)))))

            last_rhr = (
                int(last_vital["resting_hr"])
                if last_vital and "resting_hr" in last_vital.keys() and last_vital["resting_hr"] is not None
                else 60
            )
            resting_hr = max(40, min(110, int(round(last_rhr + 0.12 * (60 - last_rhr)))))

            conn.execute(
                "INSERT INTO vitals (timestamp, heart_rate, hrv, systolic_bp, diastolic_bp, spo2, body_temp, steps, sleep_score, stress_level, sleep_hours, deep_sleep_min, active_calories, resting_hr, device_source) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (now.isoformat(), hr, hrv, sys_bp, dia_bp, spo2, temp, steps, sleep_score, stress_level, sleep_hours, deep_sleep_min, active_calories, resting_hr, "apple_watch"),
            )

        conn.commit()
        return {
            "timestamp": now.isoformat(),
            "glucose": round(new_glucose, 1),
            "trend_rate": round(actual_rate, 2),
            "trend_arrow": arrow,
            "iob": iob,
            "cob": cob,
            "source": "cgm_sim",
        }


def sync_smart_device(provider: str, payload: Dict[str, Any] | None = None) -> Dict[str, Any]:
    """
    Sync telemetry from a connected smart device (Apple Watch, Garmin, Oura, Fitbit)
    or ingest an external wearable webhook payload.
    """
    now = datetime.now(timezone.utc).replace(microsecond=0)
    with get_db() as conn:
        last_vital = _fetch_latest_valid_row(conn, "vitals")
        if last_vital:
            last_vital_dt_raw = _parse_utc_iso(last_vital["timestamp"])
            if last_vital_dt_raw is not None:
                last_vital_dt = last_vital_dt_raw.replace(microsecond=0)
                if now <= last_vital_dt_raw:
                    now = last_vital_dt + timedelta(seconds=1)
        p = payload or {}

        hr = int(p["heart_rate"]) if p.get("heart_rate") is not None else int((last_vital["heart_rate"] if last_vital else 72) + random.randint(-4, 6))
        hrv = int(p["hrv"]) if p.get("hrv") is not None else max(18, min(115, int((last_vital["hrv"] if last_vital else 50) + random.randint(-5, 5))))
        sys_bp = int(p["systolic_bp"]) if p.get("systolic_bp") is not None else int(last_vital["systolic_bp"] if last_vital else 118)
        dia_bp = int(p["diastolic_bp"]) if p.get("diastolic_bp") is not None else int(last_vital["diastolic_bp"] if last_vital else 76)
        spo2 = float(p["spo2"]) if p.get("spo2") is not None else round(random.uniform(97.2, 99.4), 1)
        temp = float(p["body_temp"]) if p.get("body_temp") is not None else round(random.uniform(36.3, 36.8), 1)
        steps = int(p["steps"]) if p.get("steps") is not None else int((last_vital["steps"] if last_vital else 4800) + random.randint(150, 650))
        sleep_score = int(p["sleep_score"]) if p.get("sleep_score") is not None else int(last_vital["sleep_score"] if last_vital else 81)
        stress_level = int(p["stress_level"]) if p.get("stress_level") is not None else max(10, min(95, 100 - hrv + random.randint(-8, 12)))
        sleep_hours = float(p["sleep_hours"]) if p.get("sleep_hours") is not None else float(last_vital["sleep_hours"] if last_vital and "sleep_hours" in last_vital.keys() else 7.3)
        deep_sleep_min = int(p["deep_sleep_min"]) if p.get("deep_sleep_min") is not None else int(last_vital["deep_sleep_min"] if last_vital and "deep_sleep_min" in last_vital.keys() else 92)
        active_calories = int(p["active_calories"]) if p.get("active_calories") is not None else int((last_vital["active_calories"] if last_vital and "active_calories" in last_vital.keys() else 340) + random.randint(25, 95))
        resting_hr = int(p["resting_hr"]) if p.get("resting_hr") is not None else int(last_vital["resting_hr"] if last_vital and "resting_hr" in last_vital.keys() else 59)

        conn.execute(
            "INSERT INTO vitals (timestamp, heart_rate, hrv, systolic_bp, diastolic_bp, spo2, body_temp, steps, sleep_score, stress_level, sleep_hours, deep_sleep_min, active_calories, resting_hr, device_source) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (now.isoformat(), hr, hrv, sys_bp, dia_bp, spo2, temp, steps, sleep_score, stress_level, sleep_hours, deep_sleep_min, active_calories, resting_hr, provider),
        )
        conn.execute(
            "UPDATE smart_devices SET connected = 1, last_sync = ? WHERE provider = ?",
            (now.isoformat(), provider),
        )

        # Optional workout auto-logging from wearable
        if p.get("workout_title"):
            workout_min = int(p["workout_minutes"]) if p.get("workout_minutes") is not None else 35
            workout_int = str(p["workout_intensity"]) if p.get("workout_intensity") is not None else "moderate"
            conn.execute(
                "INSERT INTO events (timestamp, event_type, title, duration_min, intensity, notes) VALUES (?, 'exercise', ?, ?, ?, ?)",
                (
                    now.isoformat(),
                    str(p["workout_title"]),
                    workout_min,
                    workout_int,
                    f"Sync da {provider}",
                ),
            )
        conn.commit()

    return {
        "provider": provider,
        "timestamp": now.isoformat(),
        "heart_rate": hr,
        "hrv": hrv,
        "stress_level": stress_level,
        "sleep_hours": sleep_hours,
        "deep_sleep_min": deep_sleep_min,
        "sleep_score": sleep_score,
        "active_calories": active_calories,
        "steps": steps,
        "resting_hr": resting_hr,
    }
