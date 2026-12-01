import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from contextlib import contextmanager
from typing import Any, Dict, Iterator, Optional

DB_PATH = Path(__file__).resolve().parent.parent / "glucose_monitor.db"

_ALLOWED_LATEST_TABLES = {"glucose_readings", "vitals"}
_VALID_COL_TOKEN_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _parse_utc_iso(ts_str: Any) -> Optional[datetime]:
    """Parse an ISO-8601 timestamp string into a UTC-aware datetime, or None if invalid."""
    if not ts_str or not isinstance(ts_str, str):
        return None
    s = ts_str.strip()
    if not s:
        return None
    if s.endswith(("Z", "z")):
        s = s[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            return dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except (ValueError, TypeError, OverflowError):
        return None


def _fetch_latest_valid_row(
    conn: Any,
    table: str,
    columns: str = "*",
) -> Optional[Dict[str, Any]]:
    """
    Fetch the latest row by parsed UTC timestamp (tie-breaking on id DESC),
    ignoring rows with unparseable timestamps and avoiding SQL lexicographical
    +HH:MM / corrupt-string hijacking or top-N saturation bypasses.
    """
    if table not in _ALLOWED_LATEST_TABLES:
        raise ValueError(f"Unsupported table for latest-row lookup: {table}")

    if not isinstance(columns, str):
        raise ValueError("columns must be a string")
    raw_col = columns.strip()
    if not raw_col:
        raise ValueError("columns cannot be empty")

    if raw_col == "*":
        col_expr = "*"
    else:
        col_tokens = [c.strip() for c in raw_col.split(",")]
        if any(not tok or not _VALID_COL_TOKEN_RE.fullmatch(tok) for tok in col_tokens):
            raise ValueError(f"Invalid column specification: {columns!r}")
        col_expr = ", ".join(col_tokens)

    best_dt: Optional[datetime] = None
    best_id: Optional[int] = None
    for r in conn.execute(f"SELECT id, timestamp FROM {table}"):
        dt = _parse_utc_iso(r["timestamp"])
        if dt is None:
            continue
        row_id = int(r["id"])
        if best_dt is None or dt > best_dt or (dt == best_dt and row_id > best_id):
            best_dt = dt
            best_id = row_id

    if best_id is None:
        return None

    row = conn.execute(f"SELECT {col_expr} FROM {table} WHERE id = ?", (best_id,)).fetchone()
    return dict(row) if row is not None else None


def _ensure_column(conn: sqlite3.Connection, table: str, column: str, definition: str) -> None:
    """Safely add a column to an existing SQLite table if missing."""
    cols = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}
    if column not in cols:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")


def init_db() -> None:
    """Initialize SQLite database tables and run idempotent migrations."""
    with get_db() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS user_profile (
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

            CREATE TABLE IF NOT EXISTS glucose_readings (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp TEXT NOT NULL,
                glucose REAL NOT NULL,
                trend_rate REAL NOT NULL DEFAULT 0.0,
                trend_arrow TEXT NOT NULL DEFAULT '→',
                iob REAL NOT NULL DEFAULT 0.0,
                cob REAL NOT NULL DEFAULT 0.0,
                source TEXT NOT NULL DEFAULT 'cgm_sim'
            );

            CREATE INDEX IF NOT EXISTS idx_glucose_ts ON glucose_readings(timestamp);

            CREATE TABLE IF NOT EXISTS events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp TEXT NOT NULL,
                event_type TEXT NOT NULL,
                title TEXT NOT NULL,
                carbs REAL DEFAULT 0.0,
                glycemic_index TEXT DEFAULT 'medium',
                insulin_units REAL DEFAULT 0.0,
                insulin_type TEXT DEFAULT 'rapid',
                duration_min INTEGER DEFAULT 0,
                intensity TEXT DEFAULT 'moderate',
                notes TEXT DEFAULT ''
            );

            CREATE INDEX IF NOT EXISTS idx_events_ts ON events(timestamp);

            CREATE TABLE IF NOT EXISTS vitals (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp TEXT NOT NULL,
                heart_rate INTEGER NOT NULL,
                hrv INTEGER NOT NULL,
                systolic_bp INTEGER NOT NULL,
                diastolic_bp INTEGER NOT NULL,
                spo2 REAL NOT NULL,
                body_temp REAL NOT NULL,
                steps INTEGER NOT NULL DEFAULT 0,
                sleep_score INTEGER NOT NULL DEFAULT 80,
                stress_level INTEGER NOT NULL DEFAULT 28,
                sleep_hours REAL NOT NULL DEFAULT 7.4,
                deep_sleep_min INTEGER NOT NULL DEFAULT 95,
                active_calories INTEGER NOT NULL DEFAULT 320,
                resting_hr INTEGER NOT NULL DEFAULT 60,
                device_source TEXT NOT NULL DEFAULT 'apple_watch'
            );

            CREATE INDEX IF NOT EXISTS idx_vitals_ts ON vitals(timestamp);

            CREATE TABLE IF NOT EXISTS smart_devices (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                provider TEXT NOT NULL UNIQUE,
                device_name TEXT NOT NULL,
                connected INTEGER NOT NULL DEFAULT 0,
                last_sync TEXT DEFAULT '',
                capabilities TEXT NOT NULL DEFAULT 'HR,HRV,Sonno,Stress,Sport'
            );

            CREATE TABLE IF NOT EXISTS anomalies (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp TEXT NOT NULL,
                anomaly_type TEXT NOT NULL,
                severity TEXT NOT NULL DEFAULT 'warning',
                title TEXT NOT NULL,
                metrics_summary TEXT NOT NULL,
                llm_question TEXT DEFAULT '',
                status TEXT NOT NULL DEFAULT 'open',
                user_feedback TEXT DEFAULT ''
            );

            CREATE INDEX IF NOT EXISTS idx_anomalies_ts ON anomalies(timestamp);

            CREATE TABLE IF NOT EXISTS chat_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp TEXT NOT NULL,
                role TEXT NOT NULL,
                model TEXT DEFAULT '',
                content TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS doctor_notes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                patient_id INTEGER,
                timestamp TEXT NOT NULL,
                author TEXT NOT NULL DEFAULT 'Dr. Endocrinologo',
                model TEXT DEFAULT '',
                category TEXT NOT NULL DEFAULT 'terapia',
                content TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS hospital_patients (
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

            CREATE TABLE IF NOT EXISTS patient_labs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                patient_id INTEGER NOT NULL,
                test_date TEXT NOT NULL,
                test_name TEXT NOT NULL,
                value TEXT NOT NULL,
                unit TEXT NOT NULL,
                ref_range TEXT DEFAULT '',
                status TEXT NOT NULL DEFAULT 'normale'
            );

            CREATE TABLE IF NOT EXISTS patient_medications (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                patient_id INTEGER NOT NULL,
                name TEXT NOT NULL,
                category TEXT NOT NULL DEFAULT 'insulina_rapida',
                dosage TEXT NOT NULL,
                schedule TEXT NOT NULL,
                notes TEXT DEFAULT '',
                active INTEGER NOT NULL DEFAULT 1
            );
            """
        )

        # Idempotent column migrations for existing tables
        _ensure_column(conn, "vitals", "stress_level", "INTEGER NOT NULL DEFAULT 28")
        _ensure_column(conn, "vitals", "sleep_hours", "REAL NOT NULL DEFAULT 7.4")
        _ensure_column(conn, "vitals", "deep_sleep_min", "INTEGER NOT NULL DEFAULT 95")
        _ensure_column(conn, "vitals", "active_calories", "INTEGER NOT NULL DEFAULT 320")
        _ensure_column(conn, "vitals", "resting_hr", "INTEGER NOT NULL DEFAULT 60")
        _ensure_column(conn, "vitals", "device_source", "TEXT NOT NULL DEFAULT 'apple_watch'")

        _ensure_column(conn, "hospital_patients", "target_low", "INTEGER NOT NULL DEFAULT 70")
        _ensure_column(conn, "hospital_patients", "target_high", "INTEGER NOT NULL DEFAULT 180")
        _ensure_column(conn, "hospital_patients", "carb_ratio", "REAL NOT NULL DEFAULT 10.0")
        _ensure_column(conn, "hospital_patients", "isf", "REAL NOT NULL DEFAULT 45.0")
        _ensure_column(conn, "hospital_patients", "basal_units", "REAL NOT NULL DEFAULT 18.0")
        _ensure_column(conn, "hospital_patients", "hr", "INTEGER NOT NULL DEFAULT 72")
        _ensure_column(conn, "hospital_patients", "hrv", "INTEGER NOT NULL DEFAULT 48")
        _ensure_column(conn, "hospital_patients", "spo2", "REAL NOT NULL DEFAULT 98.2")
        _ensure_column(conn, "hospital_patients", "bp_sys", "INTEGER NOT NULL DEFAULT 120")
        _ensure_column(conn, "hospital_patients", "bp_dia", "INTEGER NOT NULL DEFAULT 78")
        _ensure_column(conn, "hospital_patients", "clinical_notes", "TEXT NOT NULL DEFAULT ''")
        _ensure_column(conn, "doctor_notes", "patient_id", "INTEGER")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_doctor_notes_patient ON doctor_notes(patient_id, id DESC)")

        cur = conn.execute("SELECT COUNT(*) FROM user_profile WHERE id = 1")
        if cur.fetchone()[0] == 0:
            conn.execute("INSERT INTO user_profile (id) VALUES (1)")

        dev_count = conn.execute("SELECT COUNT(*) FROM smart_devices").fetchone()[0]
        if dev_count == 0:
            conn.executemany(
                "INSERT INTO smart_devices (provider, device_name, connected, last_sync, capabilities) VALUES (?, ?, ?, ?, ?)",
                [
                    ("apple_watch", "Apple Watch Ultra 2 (Apple Health)", 1, "", "HR,HRV,Sonno,Workout,SpO2,Passi"),
                    ("garmin", "Garmin Fenix 8 (Garmin Connect)", 1, "", "Stress,Body Battery,HRV,Sonno,Sport"),
                    ("oura", "Oura Ring Gen 4", 0, "", "Sonno Profondo,HRV Notturna,Temp,Readiness"),
                    ("fitbit", "Fitbit Charge 6", 0, "", "HR,Passi,Sonno,Stress EDA"),
                ],
            )

        hp_count = conn.execute("SELECT COUNT(*) FROM hospital_patients").fetchone()[0]
        if hp_count == 0:
            conn.executemany(
                "INSERT INTO hospital_patients (full_name, age, diabetes_type, physician, institute, unit_ward, is_live_patient, current_glucose, trend_arrow, tir, titr, tbr, tar, gmi, cv, gri, gri_zone, tdd, stress_level, sleep_hours, sensor_active_pct, alerts_json) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    ("Antonio Latela", 34, "Tipo 1", "Dr.ssa Elena Conti", "Policlinico San Matteo", "Endocrinologia A", 1, 124, "→", 74.0, 52.0, 2.1, 23.9, 6.8, 32.5, 24.5, "Zona B (Basso Rischio)", 40.5, 28, 7.4, 98.5, "[]"),
                    ("Giulia Marchetti", 28, "Tipo 1", "Dr.ssa Elena Conti", "Policlinico San Matteo", "Endocrinologia A", 0, 62, "↓", 58.2, 34.0, 7.8, 34.0, 7.3, 41.2, 54.6, "Zona C (Rischio Moderato)", 36.0, 68, 5.4, 96.0, '[{"priority":"high","title":"TBR 7.8% (Ipoglicemia frequente)","detail":"Trend in discesa 62 mg/dL, 2 episodi notturni <54 mg/dL"},{"priority":"medium","title":"CV% 41.2% > 36%","detail":"Variabilità glicemica elevata + sonno 5.4h"}]'),
                    ("Roberto Ferri", 56, "Tipo 2", "Dr.ssa Elena Conti", "Policlinico San Matteo", "Diabetologia Amb.", 0, 238, "↗", 49.5, 25.0, 0.5, 50.0, 8.2, 33.8, 48.0, "Zona C (Rischio Moderato)", 54.0, 74, 5.8, 91.0, '[{"priority":"high","title":"TAR >180 al 50% (GMI 8.2%)","detail":"Iperglicemia persistente post-prandiale + Stress 74/100"}]'),
                    ("Chiara Bellini", 41, "LADA", "Dr.ssa Elena Conti", "Policlinico San Matteo", "Endocrinologia A", 0, 112, "→", 81.4, 61.5, 1.4, 17.2, 6.5, 27.9, 17.2, "Zona A (Ottimale)", 28.5, 24, 7.8, 99.2, "[]"),
                    ("Lorenzo De Luca", 63, "Tipo 2", "Dr. Marco Visconti", "Policlinico San Matteo", "Diabetologia B", 0, 268, "↑", 41.0, 18.0, 0.8, 58.2, 8.7, 38.5, 67.4, "Zona D (Rischio Elevato)", 62.0, 79, 5.1, 88.0, '[{"priority":"high","title":"GRI 67.4 (Zona D) • Glicemia 268 mg/dL","detail":"TAR L2 >250 al 19%, Stress wearable 79/100"}]'),
                    ("Sofia Rinaldi", 22, "Tipo 1", "Dr. Marco Visconti", "Policlinico San Matteo", "Endocrinologia Ped/Giovani", 0, 74, "↘", 66.0, 44.0, 5.4, 28.6, 7.0, 39.0, 38.2, "Zona B (Basso Rischio)", 44.0, 58, 6.1, 94.5, '[{"priority":"high","title":"TBR 5.4% post-allenamento","detail":"Garmin segnala 680 kcal attive oggi, rischio ipo tardiva"}]'),
                    ("Matteo Colombo", 49, "Tipo 1", "Dr.ssa Laura Neri", "Policlinico San Matteo", "Microinfusori & CGM", 0, 134, "→", 77.5, 55.2, 1.8, 20.7, 6.7, 30.1, 21.0, "Zona B (Basso Rischio)", 46.5, 31, 7.2, 97.8, "[]"),
                    ("Elena Barbieri", 31, "Gestazionale", "Dr.ssa Laura Neri", "Policlinico San Matteo", "Ambulatorio Gravidanza", 0, 148, "↗", 69.0, 46.5, 1.0, 30.0, 6.4, 26.4, 26.8, "Zona B (Basso Rischio)", 22.0, 45, 6.7, 98.0, '[{"priority":"medium","title":"TITR 46.5% (Target gravidanza >70%)","detail":"Picco post-colazione +58 mg/dL"}]'),
                ],
            )

        labs_count = conn.execute("SELECT COUNT(*) FROM patient_labs").fetchone()[0]
        if labs_count == 0:
            p_rows = conn.execute("SELECT id, full_name, gmi FROM hospital_patients ORDER BY id ASC").fetchall()
            labs_seed = []
            meds_seed = []
            for pr in p_rows:
                pid = pr["id"]
                labs_seed.extend([
                    (pid, "2026-11-05", "HbA1c (HPLC)", f"{pr['gmi']}", "%", "4.0 - 5.6 (Target <7.0)", "attenzione" if pr["gmi"] >= 7.0 else "normale"),
                    (pid, "2026-11-05", "eGFR (CKD-EPI)", "94", "mL/min/1.73m²", "> 90", "normale"),
                    (pid, "2026-11-05", "Microalbuminuria / ACR", "14.2", "mg/g", "< 30", "normale"),
                    (pid, "2026-11-05", "Colesterolo LDL", "88", "mg/dL", "< 100", "normale"),
                    (pid, "2026-11-05", "TSH Riflesso", "2.15", "mUI/L", "0.40 - 4.00", "normale"),
                ])
                meds_seed.extend([
                    (pid, "Insulina Degludec (Tresiba)", "insulina_basale", "18 U", "Ore 22:00", "Basale ultra-lenta", 1),
                    (pid, "Insulina Lispro (Humalog)", "insulina_rapida", "1 U / 10g CHO", "Pre-pasto (-10/-15 min)", "Bolo prandiale + correzione", 1),
                    (pid, "Colecalciferolo (Vitamina D)", "altro", "2000 UI", "Colazione", "Supporto metabolico", 1),
                ])
            conn.executemany(
                "INSERT INTO patient_labs (patient_id, test_date, test_name, value, unit, ref_range, status) VALUES (?, ?, ?, ?, ?, ?, ?)",
                labs_seed,
            )
            conn.executemany(
                "INSERT INTO patient_medications (patient_id, name, category, dosage, schedule, notes, active) VALUES (?, ?, ?, ?, ?, ?, ?)",
                meds_seed,
            )
        conn.commit()


@contextmanager
def get_db() -> Iterator[sqlite3.Connection]:
    """Yield a SQLite connection with WAL mode, busy timeout, and row_factory enabled."""
    conn = sqlite3.connect(str(DB_PATH), timeout=15.0, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=15000;")
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA synchronous=NORMAL;")
    try:
        yield conn
    finally:
        conn.close()
