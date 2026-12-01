"""Tier 2 Boundary & Negative E2E Tests — Web Portals (F9–F10), iOS (F11–F13), & R3 (29 tests)."""

from __future__ import annotations

import json
import os
import re
import sqlite3
import subprocess
import urllib.request
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
IOS_ROOT = REPO_ROOT / "ios" / "GlucoPulse"
IOS_PROJECT = IOS_ROOT / "GlucoPulse.xcodeproj"
IOS_APP_DIR = IOS_ROOT / "GlucoPulse"
IOS_TESTS_DIR = IOS_ROOT / "GlucoPulseTests"

XCODE_DEVELOPER_DIR = "/Applications/Xcode.app/Contents/Developer"
DEFAULT_SIM_UDID = "B1E3CFE7-12C8-424B-9067-BD100830A491"

XSS_PROBE = '<img src=x onerror="window.__xssTriggered=true">'


def _parse_sse_events(body_text: str) -> list[dict[str, Any]]:
    frames: list[dict[str, Any]] = []
    for raw_line in body_text.splitlines():
        line = raw_line.strip()
        if line.startswith("data:"):
            payload = line[5:].strip()
            if payload:
                frames.append(json.loads(payload))
    return frames


def _http_get_json(url: str, timeout: float = 10.0) -> dict[str, Any]:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(url, timeout=timeout) as resp:
        assert resp.status == 200
        return json.loads(resp.read().decode("utf-8"))


def _http_patch_json(url: str, payload: dict[str, Any], timeout: float = 10.0) -> dict[str, Any]:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="PATCH",
    )
    with opener.open(req, timeout=timeout) as resp:
        assert 200 <= resp.status < 300
        return json.loads(resp.read().decode("utf-8"))


def _http_post_sse(
    url: str, payload: dict[str, Any], timeout: float = 15.0
) -> tuple[int, list[dict[str, Any]]]:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", "Accept": "text/event-stream"},
        method="POST",
    )
    with opener.open(req, timeout=timeout) as resp:
        body = resp.read().decode("utf-8")
        return resp.status, _parse_sse_events(body)


def _resolve_ios_destination(env: dict[str, str]) -> str:
    try:
        res = subprocess.run(
            ["xcrun", "simctl", "list", "devices", "available", "--json"],
            env=env,
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        )
        if res.returncode == 0:
            data = json.loads(res.stdout)
            all_devices: list[dict[str, Any]] = []
            for runtime, devs in (data.get("devices") or {}).items():
                if "iOS" in runtime:
                    all_devices.extend(devs)
            for dev in all_devices:
                if dev.get("udid") == DEFAULT_SIM_UDID and dev.get("isAvailable", True):
                    return f"id={DEFAULT_SIM_UDID}"
            for dev in all_devices:
                if "iPhone" in str(dev.get("name", "")) and dev.get("isAvailable", True) and dev.get("udid"):
                    return f"id={dev['udid']}"
    except Exception:
        pass
    return f"id={DEFAULT_SIM_UDID}"


def _run_xcodebuild(args: list[str], timeout: int = 300) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env["DEVELOPER_DIR"] = XCODE_DEVELOPER_DIR
    cmd = ["xcodebuild", "-project", str(IOS_PROJECT), "-scheme", "GlucoPulse", *args]
    return subprocess.run(
        cmd,
        cwd=str(REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


@pytest.fixture(scope="module")
def ios_tier2_derived_data(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Module-scoped isolated DerivedData for Tier 2 XCTests (never touches ios/GlucoPulse/build/)."""
    return tmp_path_factory.mktemp("ios_t2_derived_data")


def _ensure_tier2_test_build(derived_data: Path, dest: str) -> str:
    products_dir = derived_data / "Build" / "Products" / "Debug-iphonesimulator"
    has_app = (products_dir / "GlucoPulse.app").exists()
    has_xctest = (products_dir / "GlucoPulseTests.xctest").exists() or (
        products_dir / "GlucoPulse.app" / "PlugIns" / "GlucoPulseTests.xctest"
    ).exists()
    if has_app and has_xctest:
        return "test-without-building"
    res = _run_xcodebuild(
        [
            "-configuration",
            "Debug",
            "-destination",
            dest,
            "-derivedDataPath",
            str(derived_data),
            "build-for-testing",
        ],
        timeout=300,
    )
    combined = res.stdout + "\n" + res.stderr
    assert res.returncode == 0, f"build-for-testing failed:\n{combined[-4000:]}"
    assert (products_dir / "GlucoPulse.app").exists()
    assert (products_dir / "GlucoPulseTests.xctest").exists() or (
        products_dir / "GlucoPulse.app" / "PlugIns" / "GlucoPulseTests.xctest"
    ).exists()
    return "test-without-building"


def _wait_patient_hydrated(cdp_browser: Any, timeout: float = 15.0) -> None:
    cdp_browser.wait_for(
        """(() => {
            const g = document.querySelector('#hero-glucose')?.textContent?.trim();
            const gmi = document.querySelector('#card-gmi')?.textContent?.trim();
            const st = typeof state !== 'undefined' ? state : undefined;
            return !!g && g !== '--' && !!gmi && gmi !== '--%' && !!st?.dashboard?.profile;
        })()""",
        timeout=timeout,
    )


def _wait_doctor_cohort_hydrated(cdp_browser: Any, timeout: float = 15.0) -> None:
    cdp_browser.wait_for(
        """(() => {
            const ms = typeof mState !== 'undefined' ? mState : undefined;
            return document.querySelectorAll('#patients-tbody tr').length >= 8 && !!ms?.cohort?.summary;
        })()""",
        timeout=timeout,
    )


def _wait_doctor_record_hydrated(cdp_browser: Any, timeout: float = 10.0) -> None:
    cdp_browser.wait_for(
        """(() => {
            const vr = document.querySelector('#view-record');
            const ms = typeof mState !== 'undefined' ? mState : undefined;
            return !!vr && !vr.classList.contains('hidden')
                && document.querySelectorAll('#rec-meds-list > div').length >= 1
                && document.querySelectorAll('#rec-labs-list > div').length >= 1
                && !!ms?.currentRecord?.patient;
        })()""",
        timeout=timeout,
    )


def _open_doctor_patient(cdp_browser: Any, patient_name: str) -> None:
    clicked = cdp_browser.eval(
        f"""(() => {{
            const row = Array.from(document.querySelectorAll('#patients-tbody tr'))
                .find(tr => (tr.textContent || '').includes({json.dumps(patient_name)}));
            const btn = row?.querySelector('button');
            if (!btn) return false;
            btn.scrollIntoView({{block: 'center', inline: 'center'}});
            btn.click();
            return true;
        }})()"""
    )
    assert clicked is True, f"Could not find patient row/button for {patient_name!r}"


def _extract_swift_brace_block(src: str, header_pattern: str) -> str:
    """Extract the body inside `{ ... }` following a Swift declaration header regex."""
    m = re.search(header_pattern, src)
    assert m is not None, f"Swift declaration not found for pattern: {header_pattern}"
    open_idx = m.end() - 1
    assert src[open_idx] == "{", f"Expected '{{' at end of match for {header_pattern}"

    depth = 0
    i = open_idx
    n = len(src)
    in_str = False
    in_line_comment = False
    in_block_comment = False

    while i < n:
        ch = src[i]
        nxt = src[i + 1] if i + 1 < n else ""
        if in_line_comment:
            if ch == "\n":
                in_line_comment = False
        elif in_block_comment:
            if ch == "*" and nxt == "/":
                in_block_comment = False
                i += 1
        elif in_str:
            if ch == "\\":
                i += 1
            elif ch == '"':
                in_str = False
        else:
            if ch == "/" and nxt == "/":
                in_line_comment = True
                i += 1
            elif ch == "/" and nxt == "*":
                in_block_comment = True
                i += 1
            elif ch == '"':
                in_str = True
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    return src[open_idx + 1 : i]
        i += 1
    raise AssertionError(f"Unbalanced braces for pattern: {header_pattern}")


# =============================================================================
# Feature 9 Boundaries: Patient Web Portal (/) — 5 Browser Tests
# =============================================================================


@pytest.mark.browser
def test_t2_f9_01_patient_portal_ollama_offline(live_server_factory, offline_ollama_url, cdp_browser):
    """[Target M3] Patient Portal loads cleanly and handles unreachable Ollama without JS errors or crashes."""
    srv = live_server_factory(ollama_url=offline_ollama_url)
    cdp_browser.clear_events()
    cdp_browser.navigate(f"{srv}/", wait_load=True)
    _wait_patient_hydrated(cdp_browser)

    # Wait for loadOllamaModels() to replace initial 'Caricamento modelli...' placeholder
    cdp_browser.wait_for(
        """(() => {
            const sel = document.querySelector('#ollama-model-select');
            if (!sel || !sel.options || sel.options.length < 1) return false;
            const txt = (sel.options[sel.selectedIndex]?.textContent || sel.options[0]?.textContent || '').toLowerCase();
            return !txt.includes('caricamento');
        })()""",
        timeout=10.0,
    )
    model_val = cdp_browser.eval("document.querySelector('#ollama-model-select').value")
    model_text = cdp_browser.eval(
        "document.querySelector('#ollama-model-select').selectedOptions[0]?.textContent || ''"
    )
    assert model_val == ""
    assert any(tok in model_text.lower() for tok in ("non raggiungibile", "nessun modello", "offline", "errore"))

    # Switch to Assistant tab and submit prompt while offline — no uncaught JS exceptions
    cdp_browser.click('#desktop-nav [data-tab="assistant"]')
    cdp_browser.wait_for("!document.querySelector('#tab-assistant').classList.contains('hidden')")
    cdp_browser.fill("#chat-input", "Stato glicemia?")
    cdp_browser.click("#chat-send-btn")
    cdp_browser.wait_for("!document.querySelector('#chat-send-btn').disabled", timeout=8.0)

    cdp_browser.assert_clean()


@pytest.mark.browser
def test_t2_f9_02_patient_portal_empty_db_analytics_error(live_server_factory, mock_ollama_server, cdp_browser):
    """[Target M3] Empty glucose_readings table triggers {error} analytics payload handled cleanly with 0 JS/network errors."""
    srv = live_server_factory(ollama_url=mock_ollama_server.url)
    _http_patch_json(f"{srv}/api/profile", {"simulation_paused": True})

    with sqlite3.connect(str(srv.db_path)) as conn:
        conn.execute("DELETE FROM glucose_readings")
        conn.commit()

    cdp_browser.clear_events()
    cdp_browser.navigate(f"{srv}/", wait_load=True)
    cdp_browser.wait_for("Boolean((typeof state !== 'undefined' ? state : undefined)?.analytics?.error)", timeout=12.0)

    assert cdp_browser.eval("document.querySelector('#hero-glucose')?.textContent?.trim()") == "--"
    assert cdp_browser.eval("document.querySelector('#card-gmi')?.textContent?.trim()") == "--%"

    cdp_browser.click('#desktop-nav [data-tab="analytics"]')
    cdp_browser.wait_for("!document.querySelector('#tab-analytics').classList.contains('hidden')")
    cdp_browser.wait_for("Boolean((typeof state !== 'undefined' ? state : undefined)?.analytics?.error)", timeout=8.0)

    cdp_browser.assert_clean()


@pytest.mark.browser
def test_t2_f9_03_settings_invalid_targets_422_and_html5_bounds(live_server, cdp_browser):
    """[Target M3] Settings enforces HTML5 bounds + step='any' and rejects 422 target_low >= target_high without false save alert."""
    cdp_browser.clear_events()
    cdp_browser.navigate(f"{live_server}/", wait_load=True)
    _wait_patient_hydrated(cdp_browser)

    cdp_browser.click('#desktop-nav [data-tab="settings"]')
    cdp_browser.wait_for("!document.querySelector('#tab-settings').classList.contains('hidden')")

    attrs = cdp_browser.eval(
        """(() => {
            const getA = (id) => {
                const el = document.querySelector(id);
                return { min: el?.getAttribute('min'), max: el?.getAttribute('max'), step: el?.getAttribute('step') };
            };
            return {
                age: getA('#prof-age'),
                tlow: getA('#prof-tlow'),
                thigh: getA('#prof-thigh'),
                ic: getA('#prof-ic'),
                isf: getA('#prof-isf'),
            };
        })()"""
    )
    assert attrs["age"]["min"] is not None and attrs["age"]["max"] is not None
    assert attrs["tlow"]["min"] is not None and attrs["tlow"]["max"] is not None
    assert attrs["thigh"]["min"] is not None and attrs["thigh"]["max"] is not None
    assert attrs["ic"]["min"] is not None and attrs["ic"]["max"] is not None
    assert attrs["ic"]["step"] == "any"
    assert attrs["isf"]["min"] is not None and attrs["isf"]["max"] is not None
    assert attrs["isf"]["step"] == "any"

    # Single-field HTML5 bound rejection (#prof-tlow = 10 < min 50)
    cdp_browser.fill("#prof-tlow", "10")
    assert cdp_browser.eval("document.querySelector('#profile-form').checkValidity()") is False

    # Valid non-0.5 float step="any" + cross-field invalid target_low (120) >= target_high (120)
    cdp_browser.fill("#prof-ic", "10.25")
    cdp_browser.fill("#prof-tlow", "120")
    cdp_browser.fill("#prof-thigh", "120")
    assert cdp_browser.eval("document.querySelector('#profile-form').checkValidity()") is True

    cdp_browser.clear_events()
    cdp_browser.click('#profile-form button[type="submit"]')
    cdp_browser.wait_for(
        """(() => {
            const fb = document.querySelector('#profile-feedback');
            return !!fb && !fb.classList.contains('hidden') && fb.offsetParent !== null
                && (fb.textContent || '').toLowerCase().includes('strettamente inferiore');
        })()""",
        timeout=5.0,
    )
    feedback_text = cdp_browser.eval("document.querySelector('#profile-feedback').textContent.trim()")
    assert "strettamente inferiore" in feedback_text.lower()
    cdp_browser.assert_clean(allow_failed_requests=True, allow_console_errors=True)
    assert cdp_browser.page_errors == []
    assert all(r.get("status") == 422 for r in cdp_browser.failed_requests)
    assert not any("salvat" in str(d.get("message", "")).lower() for d in cdp_browser.dialogs)

    dash = _http_get_json(f"{live_server}/api/dashboard?hours=1")
    assert dash["profile"]["target_low"] == 70
    assert dash["profile"]["target_high"] == 180


@pytest.mark.browser
def test_t2_f9_04_quick_log_out_of_bounds_rejection(live_server, cdp_browser):
    """[Target M3] Quick Log reading enforces HTML5 bounds (20..600, step='any') and handles 422 without false close."""
    cdp_browser.clear_events()
    cdp_browser.navigate(f"{live_server}/", wait_load=True)
    _wait_patient_hydrated(cdp_browser)

    cdp_browser.eval("openLogModal('reading')")
    cdp_browser.wait_for("!document.querySelector('#log-modal').classList.contains('hidden')")

    g_attrs = cdp_browser.eval(
        """(() => {
            const el = document.querySelector('#modal-form input[name="glucose"]');
            return { min: el?.getAttribute('min'), max: el?.getAttribute('max'), step: el?.getAttribute('step') };
        })()"""
    )
    assert g_attrs["min"] == "20"
    assert g_attrs["max"] == "600"
    assert g_attrs["step"] == "any"

    cdp_browser.fill('#modal-form input[name="glucose"]', "999")
    assert cdp_browser.eval("document.querySelector('#modal-form').checkValidity()") is False

    cdp_browser.fill('#modal-form input[name="glucose"]', "10")
    assert cdp_browser.eval("document.querySelector('#modal-form').checkValidity()") is False

    # Force submission via noValidate=true and verify inline validation (#modal-error) + no silent close
    cdp_browser.eval("document.querySelector('#modal-form').noValidate = true;")
    cdp_browser.fill('#modal-form input[name="glucose"]', "999")
    cdp_browser.click('#modal-form button[type="submit"]')
    cdp_browser.wait_for(
        """(() => {
            const err = document.querySelector('#modal-error');
            return !!err && !err.classList.contains('hidden') && err.offsetParent !== null
                && (err.textContent || '').toLowerCase().includes('fuori intervallo');
        })()""",
        timeout=5.0,
    )
    modal_err = cdp_browser.eval("document.querySelector('#modal-error').textContent.trim()")
    assert "fuori intervallo" in modal_err.lower()
    cdp_browser.assert_clean(allow_failed_requests=True, allow_console_errors=True)
    assert cdp_browser.page_errors == []
    assert all(r.get("status") == 422 for r in cdp_browser.failed_requests)
    assert cdp_browser.eval("!document.querySelector('#log-modal').classList.contains('hidden')") is True

    dash = _http_get_json(f"{live_server}/api/dashboard?hours=1")
    assert dash["latest_reading"]["glucose"] != 999.0


@pytest.mark.browser
def test_t2_f9_05_xss_safety_and_mobile_viewport_layout(live_server, mock_ollama_server, cdp_browser):
    """[Target M3] XSS payloads in event titles and AI chat never execute, and mobile 390x844 layout avoids overflow."""
    mock_ollama_server.set_chunks([f"Risposta sicura {XSS_PROBE}"])

    cdp_browser.clear_events()
    cdp_browser.navigate(f"{live_server}/", wait_load=True)
    _wait_patient_hydrated(cdp_browser)
    cdp_browser.eval("window.__xssTriggered = false;")

    # XSS in Quick Log meal title
    cdp_browser.eval("openLogModal('meal')")
    cdp_browser.wait_for("!document.querySelector('#log-modal').classList.contains('hidden')")
    cdp_browser.fill('#modal-form input[name="title"]', XSS_PROBE)
    cdp_browser.fill('#modal-form input[name="carbs"]', "30")
    cdp_browser.click('#modal-form button[type="submit"]')
    cdp_browser.wait_for("document.querySelector('#log-modal').classList.contains('hidden')", timeout=8.0)

    # XSS in AI chat response
    cdp_browser.wait_for("Boolean(document.querySelector('#ollama-model-select')?.value)", timeout=8.0)
    cdp_browser.click('#desktop-nav [data-tab="assistant"]')
    cdp_browser.wait_for("!document.querySelector('#tab-assistant').classList.contains('hidden')")
    cdp_browser.fill("#chat-input", f"Ciao {XSS_PROBE}")
    cdp_browser.click("#chat-send-btn")
    cdp_browser.wait_for(
        """(() => {
            const btn = document.querySelector('#chat-send-btn');
            const bodies = Array.from(document.querySelectorAll('#chat-messages .prose-body'));
            const last = bodies.at(-1);
            return !!btn && !btn.disabled && bodies.length >= 1
                && !(last?.textContent || '').includes('⏳');
        })()""",
        timeout=15.0,
    )
    assert cdp_browser.eval("Boolean(window.__xssTriggered)") is False

    # Mobile viewport 390x844
    cdp_browser.set_viewport(390, 844)
    cdp_browser.click('#mobile-nav button[data-tab="dashboard"]')
    cdp_browser.wait_for("!document.querySelector('#tab-dashboard').classList.contains('hidden')")
    mob = cdp_browser.eval(
        """(() => ({
            scrollW: document.documentElement.scrollWidth,
            innerW: window.innerWidth,
            mobNavVisible: getComputedStyle(document.querySelector('#mobile-nav')).display !== 'none',
            mobGlucose: document.querySelector('#mobile-header-glucose')?.textContent?.trim() || '',
        }))()"""
    )
    assert mob["mobNavVisible"] is True
    assert mob["mobGlucose"] and "--" not in mob["mobGlucose"]
    assert mob["scrollW"] <= mob["innerW"]

    cdp_browser.click('#mobile-nav button[data-tab="analytics"]')
    cdp_browser.wait_for("!document.querySelector('#tab-analytics').classList.contains('hidden')")
    assert cdp_browser.eval("document.documentElement.scrollWidth <= window.innerWidth") is True

    cdp_browser.set_viewport(1440, 900)
    assert cdp_browser.eval("document.documentElement.scrollWidth <= window.innerWidth") is True
    cdp_browser.assert_clean()


# =============================================================================
# Feature 10 Boundaries: Doctor Endocrinology Portal (/medico) — 5 Browser Tests
# =============================================================================


@pytest.mark.browser
def test_t2_f10_01_doctor_portal_ollama_offline_badge_and_fallback(
    live_server_factory, offline_ollama_url, cdp_browser
):
    """[Target M3] /medico displays Ollama-offline indicator, model select offline state, advice fallback, and chat SSE error."""
    srv = live_server_factory(ollama_url=offline_ollama_url)
    cdp_browser.clear_events()
    cdp_browser.navigate(f"{srv}/medico", wait_load=True)
    _wait_doctor_cohort_hydrated(cdp_browser)

    # Verify #rec-ollama-model and #ai-ollama-model reflect Ollama offline state
    cdp_browser.wait_for(
        """(() => {
            const rec = document.querySelector('#rec-ollama-model');
            const ai = document.querySelector('#ai-ollama-model');
            return (rec?.options?.length ?? 0) >= 1 && (ai?.options?.length ?? 0) >= 1;
        })()""",
        timeout=8.0,
    )
    model_state = cdp_browser.eval(
        """(() => {
            const info = (selId) => {
                const el = document.querySelector(selId);
                return {
                    exists: !!el,
                    disabled: Boolean(el?.disabled),
                    value: el?.value ?? null,
                    text: (el?.selectedOptions?.[0]?.textContent || el?.options?.[0]?.textContent || '').trim(),
                    optionsLen: el?.options?.length ?? 0,
                };
            };
            return { rec: info('#rec-ollama-model'), ai: info('#ai-ollama-model') };
        })()"""
    )
    for key in ("rec", "ai"):
        st = model_state[key]
        assert st["exists"] is True
        assert st["optionsLen"] >= 1
        low_txt = st["text"].lower()
        assert (
            st["value"] == ""
            or st["disabled"]
            or any(
                tok in low_txt
                for tok in (
                    "offline",
                    "non raggiungibile",
                    "nessun modello",
                    "non disponibile",
                    "non connesso",
                    "errore",
                )
            )
        ), f"Expected #{key}-ollama-model to reflect offline state, got {st!r}"

    # Open Antonio Latela (#1), verify visible #rec-ollama-status offline badge, and trigger fallback clinical advice
    _open_doctor_patient(cdp_browser, "Antonio Latela")
    _wait_doctor_record_hydrated(cdp_browser)
    offline_tokens = (
        "ollama offline",
        "ollama non raggiungibile",
        "ollama non attivo",
        "non disponibile",
        "non connesso",
        "modelli non disponibili",
    )
    cdp_browser.wait_for(
        f"""(() => {{
            const badge = document.querySelector('#rec-ollama-status');
            if (!badge || badge.offsetParent === null) return false;
            const txt = (badge.innerText || badge.textContent || '').toLowerCase();
            const tokens = {json.dumps(list(offline_tokens))};
            return tokens.some(tok => txt.includes(tok));
        }})()""",
        timeout=8.0,
    )

    cdp_browser.click("#rec-ai-btn")
    cdp_browser.wait_for(
        "!document.querySelector('#rec-ai-btn').disabled "
        "&& !document.querySelector('#rec-ai-box')?.textContent?.includes('Analisi cartella clinica in corso')",
        timeout=12.0,
    )
    advice_text = cdp_browser.eval("document.querySelector('#rec-ai-box').textContent.trim()")
    assert len(advice_text) > 20
    assert "undefined" not in advice_text.lower()

    # Switch to AI view, verify visible #ai-ollama-status & #ai-offline-banner, and submit chat while offline
    cdp_browser.click("#med-tab-ai")
    cdp_browser.wait_for("!document.querySelector('#view-ai').classList.contains('hidden')")
    cdp_browser.wait_for(
        f"""(() => {{
            const badge = document.querySelector('#ai-ollama-status');
            const banner = document.querySelector('#ai-offline-banner');
            if (!badge || badge.offsetParent === null) return false;
            if (!banner || banner.classList.contains('hidden') || banner.offsetParent === null) return false;
            const bTxt = (badge.innerText || badge.textContent || '').toLowerCase();
            const bannerTxt = (banner.innerText || banner.textContent || '').toLowerCase();
            const tokens = {json.dumps(list(offline_tokens))};
            return tokens.some(tok => bTxt.includes(tok)) && bannerTxt.includes('non raggiungibile');
        }})()""",
        timeout=8.0,
    )

    cdp_browser.fill("#med-chat-input", "Riepilogo reparto")
    cdp_browser.click("#med-chat-btn")
    cdp_browser.wait_for(
        """(() => {
            const btn = document.querySelector('#med-chat-btn');
            const notice = document.querySelector('#medico-notice');
            if (!btn || btn.disabled || !notice) return false;
            const style = getComputedStyle(notice);
            const rect = notice.getBoundingClientRect();
            const visible = !notice.classList.contains('hidden')
                && style.display !== 'none'
                && style.visibility !== 'hidden'
                && rect.width > 0
                && rect.height > 0;
            return visible && (notice.textContent || '').toLowerCase().includes('ollama offline');
        })()""",
        timeout=8.0,
    )

    cdp_browser.assert_clean()

    # Direct SSE probe confirms backend /api/doctor/chat/stream emits {"error": ..., "done": true} cleanly
    st_sse, sse_frames = _http_post_sse(
        srv.url("/api/doctor/chat/stream"),
        {"model": "gemma4:31b-cloud", "message": "Riepilogo reparto"},
    )
    assert st_sse == 200
    assert sse_frames, "Expected SSE frames from /api/doctor/chat/stream when Ollama is offline"
    assert any("error" in frame for frame in sse_frames), f"Expected SSE error frame, got {sse_frames!r}"
    assert sse_frames[-1].get("done") is True


@pytest.mark.browser
def test_t2_f10_02_doctor_record_invalid_targets_422_and_html5_bounds(live_server, cdp_browser):
    """[Target M3] /medico clinical form enforces HTML5 bounds + step='any' and rejects 422 without false success alert."""
    cdp_browser.clear_events()
    cdp_browser.navigate(f"{live_server}/medico", wait_load=True)
    _wait_doctor_cohort_hydrated(cdp_browser)

    # Open Antonio Latela (#1) explicitly (cohort sorts ORDER BY gri DESC)
    _open_doctor_patient(cdp_browser, "Antonio Latela")
    _wait_doctor_record_hydrated(cdp_browser)
    assert cdp_browser.eval("(typeof mState !== 'undefined' ? mState : undefined)?.currentPatientId") == 1

    attrs = cdp_browser.eval(
        """(() => {
            const getA = (id) => {
                const el = document.querySelector(id);
                return { min: el?.getAttribute('min'), max: el?.getAttribute('max'), step: el?.getAttribute('step') };
            };
            return {
                age: getA('#ed-age'),
                tlow: getA('#ed-tlow'),
                thigh: getA('#ed-thigh'),
                ic: getA('#ed-ic'),
                isf: getA('#ed-isf'),
                basal: getA('#ed-basal'),
            };
        })()"""
    )
    for k in ("age", "tlow", "thigh", "ic", "isf", "basal"):
        assert attrs[k]["min"] is not None and attrs[k]["max"] is not None, k
    for k in ("ic", "isf", "basal"):
        assert attrs[k]["step"] == "any", k

    # HTML5 min bound check
    cdp_browser.fill("#ed-tlow", "10")
    assert cdp_browser.eval("document.querySelector('form[onsubmit=\"savePatientRecord(event)\"]').checkValidity()") is False

    # Valid non-0.5 float step="any" + cross-field target_low (120) >= target_high (120)
    cdp_browser.fill("#ed-ic", "10.25")
    cdp_browser.fill("#ed-basal", "18.25")
    cdp_browser.fill("#ed-tlow", "120")
    cdp_browser.fill("#ed-thigh", "120")
    assert cdp_browser.eval("document.querySelector('form[onsubmit=\"savePatientRecord(event)\"]').checkValidity()") is True

    cdp_browser.clear_events()
    cdp_browser.click('form[onsubmit="savePatientRecord(event)"] button[type="submit"]')
    cdp_browser.wait_for(
        """(() => {
            const st = document.querySelector('#rec-save-status');
            return !!st && !st.classList.contains('hidden') && st.offsetParent !== null
                && (st.textContent || '').toLowerCase().includes('strettamente inferiore');
        })()""",
        timeout=5.0,
    )
    save_status_text = cdp_browser.eval("document.querySelector('#rec-save-status').textContent.trim()")
    assert "strettamente inferiore" in save_status_text.lower()
    cdp_browser.assert_clean(allow_failed_requests=True, allow_console_errors=True)
    assert cdp_browser.page_errors == []
    assert all(r.get("status") == 422 for r in cdp_browser.failed_requests)
    assert not any("salvat" in str(d.get("message", "")).lower() for d in cdp_browser.dialogs)

    # Confirm DB unchanged for patient #1
    p1 = _http_get_json(f"{live_server}/api/doctor/patients/1?days=14")
    assert p1["patient"]["target_low"] == 70
    assert p1["patient"]["target_high"] == 180


@pytest.mark.browser
def test_t2_f10_03_cohort_empty_search_and_filter_recovery(live_server, cdp_browser):
    """[Baseline] /medico cohort search/filter handles 0 matches cleanly and recovers all 8 rows when cleared."""
    cdp_browser.clear_events()
    cdp_browser.navigate(f"{live_server}/medico", wait_load=True)
    _wait_doctor_cohort_hydrated(cdp_browser)

    cdp_browser.fill("#patient-search", "ZZZZZZ_NONEXISTENT_PATIENT")
    assert int(cdp_browser.eval("document.querySelectorAll('#patients-tbody tr').length")) == 0

    cdp_browser.select("#patient-filter", "critical")
    assert int(cdp_browser.eval("document.querySelectorAll('#patients-tbody tr').length")) == 0

    cdp_browser.fill("#patient-search", "")
    cdp_browser.select("#patient-filter", "all")
    assert int(cdp_browser.eval("document.querySelectorAll('#patients-tbody tr').length")) == 8

    cdp_browser.assert_clean()


@pytest.mark.browser
def test_t2_f10_04_doctor_xss_safety_notes_meds_labs_chat(live_server, mock_ollama_server, cdp_browser):
    """[Target M3] XSS payloads in /medico full_name, clinical_notes, medications, labs, and physician AI chat never execute."""
    mock_ollama_server.set_chunks([f"Nota sicura {XSS_PROBE}"])

    cdp_browser.clear_events()
    cdp_browser.navigate(f"{live_server}/medico", wait_load=True)
    _wait_doctor_cohort_hydrated(cdp_browser)
    cdp_browser.eval("window.__xssTriggered = false;")

    # Open patient #2 (Giulia Marchetti)
    _open_doctor_patient(cdp_browser, "Giulia Marchetti")
    _wait_doctor_record_hydrated(cdp_browser)

    # Inject XSS probe into #ed-name (full_name) and #ed-notes (clinical_notes), persist & reload /medico
    xss_name = f"Giulia Marchetti {XSS_PROBE}"
    xss_note = f"Nota clinica {XSS_PROBE}"
    cdp_browser.fill("#ed-name", xss_name)
    cdp_browser.fill("#ed-notes", xss_note)
    cdp_browser.click('form[onsubmit="savePatientRecord(event)"] button[type="submit"]')
    cdp_browser.wait_for(
        "(typeof mState !== 'undefined' ? mState : undefined)?.currentRecord?.patient?.clinical_notes?.includes('Nota clinica <img')",
        timeout=10.0,
    )

    # Reload /medico so cohort table renders persisted XSS full_name, then reopen Giulia's record
    cdp_browser.navigate(f"{live_server}/medico", wait_load=True)
    _wait_doctor_cohort_hydrated(cdp_browser)
    assert cdp_browser.eval("Boolean(window.__xssTriggered)") is False

    _open_doctor_patient(cdp_browser, "Giulia Marchetti")
    _wait_doctor_record_hydrated(cdp_browser)
    assert cdp_browser.eval("Boolean(window.__xssTriggered)") is False
    assert cdp_browser.eval("document.querySelector('#ed-name').value") == xss_name
    assert cdp_browser.eval("document.querySelector('#ed-notes').value") == xss_note

    # Add med & lab with XSS probe
    cdp_browser.fill("#med-name", f"Med {XSS_PROBE}")
    cdp_browser.fill("#med-dose", "10 mg")
    cdp_browser.fill("#med-sched", "Mattina")
    cdp_browser.click('form[onsubmit="addMedication(event)"] button[type="submit"]')
    cdp_browser.wait_for("document.querySelector('#rec-meds-list')?.textContent?.includes('Med <img')", timeout=8.0)

    cdp_browser.fill("#lab-name", f"Lab {XSS_PROBE}")
    cdp_browser.fill("#lab-val", "7.1")
    cdp_browser.fill("#lab-unit", "%")
    cdp_browser.click('form[onsubmit="addLab(event)"] button[type="submit"]')
    cdp_browser.wait_for("document.querySelector('#rec-labs-list')?.textContent?.includes('Lab <img')", timeout=8.0)

    # Trigger AI advice & Physician AI chat with XSS probe
    cdp_browser.click("#rec-ai-btn")
    cdp_browser.wait_for(
        "!document.querySelector('#rec-ai-btn').disabled "
        "&& !document.querySelector('#rec-ai-box')?.textContent?.includes('Analisi cartella clinica in corso')",
        timeout=12.0,
    )

    cdp_browser.click("#med-tab-ai")
    cdp_browser.wait_for("!document.querySelector('#view-ai').classList.contains('hidden')")
    cdp_browser.fill("#med-chat-input", f"Domanda {XSS_PROBE}")
    cdp_browser.click("#med-chat-btn")
    cdp_browser.wait_for(
        """(() => {
            const btn = document.querySelector('#med-chat-btn');
            const msgs = Array.from(document.querySelectorAll('#med-chat-messages .ai-prose'));
            const last = msgs.at(-1);
            return !!btn && !btn.disabled && msgs.length >= 1
                && !(last?.textContent || '').includes('⏳');
        })()""",
        timeout=12.0,
    )

    assert cdp_browser.eval("Boolean(window.__xssTriggered)") is False
    cdp_browser.assert_clean()


@pytest.mark.browser
def test_t2_f10_05_doctor_non_live_patient_scoping_and_mobile_layout(live_server, mock_ollama_server, cdp_browser):
    """[Target M3] Patient #2 advice does not leak into Patient #1 notes, and mobile 390x844 layout has zero horizontal overflow."""
    mock_ollama_server.set_chunks(["Consiglio mirato per Giulia Marchetti."])

    cdp_browser.clear_events()
    cdp_browser.navigate(f"{live_server}/medico", wait_load=True)
    _wait_doctor_cohort_hydrated(cdp_browser)

    # Open patient #2 (Giulia Marchetti) and run AI advice
    _open_doctor_patient(cdp_browser, "Giulia Marchetti")
    _wait_doctor_record_hydrated(cdp_browser)
    cdp_browser.click("#rec-ai-btn")
    cdp_browser.wait_for(
        "!document.querySelector('#rec-ai-btn').disabled "
        "&& document.querySelector('#rec-ai-box')?.textContent?.includes('Giulia Marchetti')",
        timeout=12.0,
    )

    # Confirm patient #1 notes do NOT contain Giulia's advice
    p1 = _http_get_json(f"{live_server}/api/doctor/patients/1?days=14")
    assert not any("Giulia Marchetti" in (n.get("content") or "") for n in p1.get("notes", []))

    # Responsive mobile 390x844 vs desktop 1440x900
    cdp_browser.set_viewport(390, 844)
    assert cdp_browser.eval("document.documentElement.scrollWidth <= window.innerWidth") is True
    cdp_browser.click("#med-tab-cohort")
    cdp_browser.wait_for("!document.querySelector('#view-cohort').classList.contains('hidden')")
    assert cdp_browser.eval("document.documentElement.scrollWidth <= window.innerWidth") is True

    cdp_browser.set_viewport(1440, 900)
    assert cdp_browser.eval("document.documentElement.scrollWidth <= window.innerWidth") is True
    cdp_browser.assert_clean()


# =============================================================================
# Feature 11 Boundaries: iOS Networking & Models (5 tests: 1 @ios + 4 unmarked)
# =============================================================================


@pytest.mark.ios
def test_t2_f11_01_ios_release_configuration_build(tmp_path: Path):
    """[Target M4] GlucoPulse scheme compiles cleanly under Release configuration for iOS Simulator."""
    env = os.environ.copy()
    env["DEVELOPER_DIR"] = XCODE_DEVELOPER_DIR
    dest = _resolve_ios_destination(env)
    dd_release = tmp_path / "DerivedDataRelease"

    res = _run_xcodebuild(
        [
            "-configuration",
            "Release",
            "-destination",
            dest,
            "-derivedDataPath",
            str(dd_release),
            "build",
        ],
        timeout=300,
    )
    combined = res.stdout + "\n" + res.stderr
    assert res.returncode == 0, f"Release xcodebuild failed:\n{combined[-4000:]}"
    assert "BUILD SUCCEEDED" in combined


def test_t2_f11_02_empty_db_analytics_error_and_insufficient_prediction_parity(client, isolated_db_path):
    """[Target M4] Empty DB produces 200 {error} on /api/analytics and InsufficientData on /api/predict matching Swift models."""
    assert client.get("/api/health").status_code == 200
    with sqlite3.connect(str(isolated_db_path)) as conn:
        conn.execute("DELETE FROM glucose_readings")
        conn.commit()

    an = client.get("/api/analytics?days=14")
    assert an.status_code == 200
    assert an.json() == {"error": "Nessun dato disponibile"}

    pred = client.get("/api/predict?horizon=120")
    assert pred.status_code == 200
    pj = pred.json()
    assert pj["model_name"] == "InsufficientData"
    assert pj["points"] == []
    assert "anchor_timestamp" not in pj or pj["anchor_timestamp"] is None

    dash = client.get("/api/dashboard?hours=24")
    assert dash.status_code == 200
    dj = dash.json()
    assert dj["latest_reading"] is None
    assert dj["readings"] == []


def test_t2_f11_03_ollama_offline_and_422_404_error_envelope_parity(client, offline_ollama, isolated_db_path):
    """[Target M4] Offline Ollama, 422 Pydantic details, and 404 detail strings match APIClient.extractErrorMessage."""
    om = client.get("/api/ollama/models")
    assert om.status_code == 200
    omj = om.json()
    assert omj["available"] is False
    assert omj["models"] == []
    assert isinstance(omj.get("error"), str)

    stream = client.post("/api/assistant/chat/stream", json={"model": "gemma4:31b-cloud", "message": "Test offline"})
    assert stream.status_code == 200
    frames = _parse_sse_events(stream.text)
    assert frames[-1].get("done") is True
    assert frames[-1].get("error")

    with sqlite3.connect(str(isolated_db_path)) as conn:
        cnt = conn.execute("SELECT COUNT(*) FROM chat_history").fetchone()[0]
        assert cnt == 0

    blank = client.post("/api/assistant/chat/stream", json={"model": "gemma4:31b-cloud", "message": "   "})
    assert blank.status_code == 422
    assert isinstance(blank.json().get("detail"), list)

    assert client.post("/api/anomalies/999999/ask-llm", json={"model": "gemma4:31b-cloud"}).status_code == 404
    ack_404 = client.post("/api/anomalies/999999/ack", json={"user_feedback": "ok"})
    assert ack_404.status_code == 404
    assert isinstance(ack_404.json().get("detail"), str)


def test_t2_f11_04_api_client_url_status_model_and_concurrency_guards():
    """[Target M4] APIClient.swift enforces URL normalization, http/https scheme check, 2xx validation per helper, model preservation, and streaming locks."""
    src = (IOS_APP_DIR / "APIClient.swift").read_text(encoding="utf-8")

    norm_body = _extract_swift_brace_block(src, r"\bstatic\s+func\s+normalizeServerURL\s*\([^)]*\)[^{]*\{")
    assert 'while trimmed.hasSuffix("/")' in norm_body

    make_url_body = _extract_swift_brace_block(src, r"\bfunc\s+makeURL\s*\([^)]*\)[^{]*\{")
    assert '(scheme == "http" || scheme == "https")' in make_url_body

    load_models_body = _extract_swift_brace_block(src, r"\bfunc\s+loadModels\s*\([^)]*\)[^{]*\{")
    assert "!res.models.contains(where: { $0.name == selectedModel })" in load_models_body

    # Assert 2xx HTTP status validation inside EVERY HTTP networking helper + streaming method
    for helper_name in ("fetch", "postEmpty", "postJSONReturningData", "deleteEmpty", "sendChat"):
        fn_body = _extract_swift_brace_block(
            src, rf"\bfunc\s+{re.escape(helper_name)}(?:<[^>]+>)?\s*\([^)]*\)[^{{]*\{{"
        )
        assert "(200..<300).contains(http.statusCode)" in fn_body, (
            f"Missing 2xx statusCode check in APIClient.{helper_name}"
        )

    # Assert streaming concurrency guard inside EVERY chat & history method
    for chat_method in ("sendChat", "loadChatHistory", "clearChatHistory"):
        fn_body = _extract_swift_brace_block(
            src, rf"\bfunc\s+{re.escape(chat_method)}\s*\([^)]*\)[^{{]*\{{"
        )
        assert "guard !isStreamingChat" in fn_body, (
            f"Missing 'guard !isStreamingChat' in APIClient.{chat_method}"
        )

    send_chat_body = _extract_swift_brace_block(src, r"\bfunc\s+sendChat\s*\([^)]*\)[^{]*\{")
    assert "let assistantID = UUID()" in send_chat_body
    assert "updateChatMessage(id: assistantID" in send_chat_body


def test_t2_f11_05_iso8601_timestamp_variants_across_endpoints(client, mock_ollama):
    """[Target M4] Nightscout/ingest/dashboard/predict/history ISO-8601 timestamps match Date.fromBackendISO formats."""
    r1 = client.post(
        "/api/v1/entries",
        json={"sgv": 133, "dateString": "2026-11-25T09:30:00Z", "direction": "Flat"},
    )
    r2 = client.post(
        "/api/v1/entries",
        json={"sgv": 138, "dateString": "2026-11-25T09:31:00+00:00", "direction": "SingleUp"},
    )
    r3 = client.post("/api/ingest", json={"glucose": 141.0, "source": "ios_manual"})
    assert r1.status_code == 200 and r2.status_code == 200 and r3.status_code == 200

    iso_re = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})?$")

    dash = client.get("/api/dashboard?hours=24").json()
    assert iso_re.match(dash["latest_reading"]["timestamp"])

    pred = client.get("/api/predict?horizon=60").json()
    assert iso_re.match(pred["anchor_timestamp"])
    assert len(pred["points"]) >= 1
    assert iso_re.match(pred["points"][0]["timestamp"])

    chat = client.post(
        "/api/assistant/chat/stream",
        json={"model": "mock-gluco:latest", "message": "Verifica timestamp"},
    )
    assert chat.status_code == 200
    hist = client.get("/api/assistant/history").json()
    assert len(hist["messages"]) >= 1
    assert iso_re.match(hist["messages"][0]["timestamp"])

    models_src = (IOS_APP_DIR / "Models.swift").read_text(encoding="utf-8")
    assert "NSLock()" in models_src
    assert ".withFractionalSeconds" in models_src
    assert ".withInternetDateTime" in models_src
    assert "yyyy-MM-dd'T'HH:mm:ss.SSSSSS" in models_src
    assert "yyyy-MM-dd'T'HH:mm:ss" in models_src


# =============================================================================
# Feature 12 Boundaries: iOS HealthKit & Simulator Safety (5 tests: 1 @ios + 4 unmarked)
# =============================================================================


def test_t2_f12_01_apple_watch_sync_preserves_explicit_zeros(client):
    """[Target M4] Explicit 0 values on apple_watch sync overwrite prior non-zero vital metrics in DB/dashboard."""
    r1 = client.post(
        "/api/devices/sync",
        json={"provider": "apple_watch", "steps": 5000, "active_calories": 400, "sleep_hours": 7.5},
    )
    assert r1.status_code == 200

    r0 = client.post(
        "/api/devices/sync",
        json={"provider": "apple_watch", "steps": 0, "active_calories": 0, "sleep_hours": 0.0},
    )
    assert r0.status_code == 200
    tel = r0.json()["telemetry"]
    assert tel["steps"] == 0
    assert tel["active_calories"] == 0
    assert tel["sleep_hours"] == 0.0

    lv = client.get("/api/dashboard?hours=1").json()["latest_vital"]
    assert lv["steps"] == 0
    assert lv["active_calories"] == 0
    assert lv["sleep_hours"] == 0.0


def test_t2_f12_02_apple_watch_sync_bounds_422_vs_demo_provider_only_200(client):
    """[Target M4] Provider-only apple_watch demo sync succeeds (200) while out-of-range telemetry returns 422."""
    demo = client.post("/api/devices/sync", json={"provider": "apple_watch"})
    assert demo.status_code == 200

    for bad_payload in (
        {"provider": "apple_watch", "heart_rate": 29},
        {"provider": "apple_watch", "heart_rate": 221},
        {"provider": "apple_watch", "hrv": 4},
        {"provider": "apple_watch", "hrv": 201},
        {"provider": "apple_watch", "steps": -1},
        {"provider": "apple_watch", "active_calories": -1},
        {"provider": "apple_watch", "sleep_hours": -0.1},
        {"provider": "apple_watch", "sleep_hours": 24.1},
        {"provider": "unknown"},
    ):
        assert client.post("/api/devices/sync", json=bad_payload).status_code == 422, bad_payload

    api_src = (IOS_APP_DIR / "APIClient.swift").read_text(encoding="utf-8")
    assert "(30...220).contains(hr)" in api_src
    assert "(5...200).contains(hrv)" in api_src
    assert "(0...100_000).contains(steps)" in api_src
    assert "(0...10_000).contains(calories)" in api_src
    assert "(0.0...24.0).contains(sleepHours)" in api_src


def test_t2_f12_03_healthkit_glucose_bounds_20_600(client):
    """[Target M4] apple_healthkit ingest accepts exact 20.0 & 600.0 endpoints and rejects 19.9 & 600.1 with 422."""
    assert client.post("/api/ingest", json={"glucose": 20.0, "source": "apple_healthkit"}).status_code == 200
    assert client.post("/api/ingest", json={"glucose": 600.0, "source": "apple_healthkit"}).status_code == 200
    assert client.post("/api/ingest", json={"glucose": 19.9, "source": "apple_healthkit"}).status_code == 422
    assert client.post("/api/ingest", json={"glucose": 600.1, "source": "apple_healthkit"}).status_code == 422

    hk_src = (IOS_APP_DIR / "HealthKitManager.swift").read_text(encoding="utf-8")
    assert "guard (20.0...600.0).contains(bg) else" in hk_src


@pytest.mark.ios
def test_t2_f12_04_xctest_sleep_interval_merging_and_clamping(ios_tier2_derived_data: Path):
    """[Target M4] XCTest ModelsTests/testHealthKitMergeSleepDurationHours passes interval merging & clamping."""
    env = os.environ.copy()
    env["DEVELOPER_DIR"] = XCODE_DEVELOPER_DIR
    dest = _resolve_ios_destination(env)
    action = _ensure_tier2_test_build(ios_tier2_derived_data, dest)

    res = _run_xcodebuild(
        [
            "-configuration",
            "Debug",
            "-destination",
            dest,
            "-derivedDataPath",
            str(ios_tier2_derived_data),
            "-only-testing:GlucoPulseTests/ModelsTests/testHealthKitMergeSleepDurationHours",
            action,
        ],
        timeout=240,
    )
    combined = res.stdout + "\n" + res.stderr
    assert res.returncode == 0, combined[-3000:]
    assert "TEST SUCCEEDED" in combined or "TEST EXECUTE SUCCEEDED" in combined


def test_t2_f12_05_healthkit_unavailable_and_unrequested_auth_guards():
    """[Target M4] HealthKitManager guards HKHealthStore.isHealthDataAvailable() and hasRequestedAuthorization."""
    hk_src = (IOS_APP_DIR / "HealthKitManager.swift").read_text(encoding="utf-8")
    assert hk_src.count("HKHealthStore.isHealthDataAvailable()") >= 3
    assert "guard hasRequestedAuthorization else { return }" in hk_src
    assert "availability = .unavailable" in hk_src

    view_src = (IOS_APP_DIR / "Views" / "HealthKitView.swift").read_text(encoding="utf-8")
    assert ".disabled(!hk.isHealthKitAvailable || hk.isSyncing)" in view_src


# =============================================================================
# Feature 13 Boundaries: iOS SwiftUI Views & Quick Log (5 tests: 2 @ios + 3 unmarked)
# =============================================================================


@pytest.mark.ios
def test_t2_f13_01_xctest_locale_comma_dot_and_quicklog_bounds(ios_tier2_derived_data: Path):
    """[Target M4] XCTests for LocaleNumberParser and QuickLogValidatorBoundsAndLocale pass on Simulator."""
    env = os.environ.copy()
    env["DEVELOPER_DIR"] = XCODE_DEVELOPER_DIR
    dest = _resolve_ios_destination(env)
    action = _ensure_tier2_test_build(ios_tier2_derived_data, dest)

    res = _run_xcodebuild(
        [
            "-configuration",
            "Debug",
            "-destination",
            dest,
            "-derivedDataPath",
            str(ios_tier2_derived_data),
            "-only-testing:GlucoPulseTests/ModelsTests/testLocaleNumberParser",
            "-only-testing:GlucoPulseTests/ModelsTests/testQuickLogValidatorBoundsAndLocale",
            action,
        ],
        timeout=240,
    )
    combined = res.stdout + "\n" + res.stderr
    assert res.returncode == 0, combined[-3000:]
    assert "TEST SUCCEEDED" in combined or "TEST EXECUTE SUCCEEDED" in combined


def test_t2_f13_02_quick_log_backend_endpoint_and_422_boundaries(client):
    """[Target M4] Backend enforces exact QuickLogSheet boundary values on /api/ingest and /api/events."""
    assert client.post("/api/ingest", json={"glucose": 20.0, "source": "ios_manual"}).status_code == 200
    assert client.post("/api/ingest", json={"glucose": 600.0, "source": "ios_manual"}).status_code == 200
    assert client.post("/api/ingest", json={"glucose": 19.9, "source": "ios_manual"}).status_code == 422
    assert client.post("/api/ingest", json={"glucose": 600.1, "source": "ios_manual"}).status_code == 422

    # Valid endpoints on /api/events
    assert (
        client.post(
            "/api/events",
            json={"event_type": "meal", "title": "A" * 120, "carbs": 500.0, "insulin_units": 0, "duration_min": 0},
        ).status_code
        == 200
    )
    assert (
        client.post(
            "/api/events",
            json={"event_type": "insulin", "title": "Bolo", "carbs": 0, "insulin_units": 100.0, "duration_min": 0},
        ).status_code
        == 200
    )
    assert (
        client.post(
            "/api/events",
            json={"event_type": "exercise", "title": "Gara", "carbs": 0, "insulin_units": 0, "duration_min": 600},
        ).status_code
        == 200
    )

    # Boundary rejections (422)
    for bad in (
        {"event_type": "meal", "title": "", "carbs": 10, "insulin_units": 0, "duration_min": 0},
        {"event_type": "meal", "title": "A" * 121, "carbs": 10, "insulin_units": 0, "duration_min": 0},
        {"event_type": "meal", "title": "Pasto", "carbs": -0.1, "insulin_units": 0, "duration_min": 0},
        {"event_type": "meal", "title": "Pasto", "carbs": 500.1, "insulin_units": 0, "duration_min": 0},
        {"event_type": "insulin", "title": "Bolo", "carbs": 0, "insulin_units": 100.1, "duration_min": 0},
        {"event_type": "exercise", "title": "Corsa", "carbs": 0, "insulin_units": 0, "duration_min": 601},
    ):
        assert client.post("/api/events", json=bad).status_code == 422, bad


def test_t2_f13_03_quick_log_sheet_inline_error_and_dismiss_guard():
    """[Target M4] QuickLogSheet uses QuickLogValidator + LocaleNumberParser comma support, blocks dismiss during submit, and keeps sheet open on failure."""
    src = (IOS_APP_DIR / "Views" / "QuickLogSheet.swift").read_text(encoding="utf-8")
    assert "QuickLogValidator.validate(" in src
    assert ".interactiveDismissDisabled(isSubmitting)" in src
    assert ".disabled(isSubmitting)" in src
    assert ".onChange(of: logType)" in src
    assert ".onChange(of: title)" in src
    assert ".onChange(of: value)" in src
    assert "if success {" in src
    assert "dismiss()" in src
    assert "errorMessage = api.lastError ??" in src

    models_src = (IOS_APP_DIR / "Models.swift").read_text(encoding="utf-8")
    parse_body = _extract_swift_brace_block(models_src, r"\bstatic\s+func\s+parseDouble\s*\([^)]*\)\s*->\s*Double\?\s*\{")
    assert 'body.contains(",")' in parse_body
    assert 'else if hasComma' in parse_body
    comma_body = _extract_swift_brace_block(parse_body, r"\belse\s+if\s+hasComma\s*\{")
    assert 'body.split(separator: ","' in comma_body
    assert 'parts[0] + "." + parts[1]' in comma_body

    val_body = _extract_swift_brace_block(
        models_src, r"\bstatic\s+func\s+validate\s*\([^)]*\)[^{]*\{"
    )
    assert "LocaleNumberParser.parseDouble(rawValue)" in val_body
    for bound in ("(1.1...33.3)", "(20.0...600.0)", "(0.0...500.0)", "(0.0...100.0)", "(0.0...600.0)"):
        assert bound in val_body, f"Missing QuickLogValidator bound {bound}"


@pytest.mark.ios
def test_t2_f13_04_mmol_unit_conversion_and_high_glucose_y_domain(client, ios_tier2_derived_data: Path):
    """[Target M4] GlucoseUnitHelper XCTest passes and backend mmol/L + 340 mg/dL profile/reading align with DashboardView."""
    env = os.environ.copy()
    env["DEVELOPER_DIR"] = XCODE_DEVELOPER_DIR
    dest = _resolve_ios_destination(env)
    action = _ensure_tier2_test_build(ios_tier2_derived_data, dest)

    res = _run_xcodebuild(
        [
            "-configuration",
            "Debug",
            "-destination",
            dest,
            "-derivedDataPath",
            str(ios_tier2_derived_data),
            "-only-testing:GlucoPulseTests/ModelsTests/testGlucoseUnitHelperConversions",
            action,
        ],
        timeout=240,
    )
    combined = res.stdout + "\n" + res.stderr
    assert res.returncode == 0, combined[-3000:]
    assert "TEST SUCCEEDED" in combined or "TEST EXECUTE SUCCEEDED" in combined

    p = client.patch("/api/profile", json={"unit": "mmol/L", "target_low": 75, "target_high": 165})
    assert p.status_code == 200
    g = client.post("/api/ingest", json={"glucose": 340.0, "source": "ios_manual"})
    assert g.status_code == 200

    dash = client.get("/api/dashboard?hours=24").json()
    assert dash["profile"]["unit"] == "mmol/L"
    assert dash["profile"]["target_low"] == 75
    assert dash["profile"]["target_high"] == 165
    assert dash["latest_reading"]["glucose"] == pytest.approx(340.0, abs=0.1)


def test_t2_f13_05_dashboard_downsampling_and_assistant_empty_chat_boundaries():
    """[Target M4] DashboardView downsampling preserves latest point/edge counts and AssistantView guards empty chat clear."""
    dash_src = (IOS_APP_DIR / "Views" / "DashboardView.swift").read_text(encoding="utf-8")
    assert "private func buildSampledReadings(maxPoints: Int = 240)" in dash_src
    assert "guard maxPoints > 1, dated.count > maxPoints else" in dash_src
    assert "maxPoints == 1 ? dated.last.map { [$0] } ?? [] : dated" in dash_src
    assert "if let last = dated.last" in dash_src

    asst_src = (IOS_APP_DIR / "Views" / "AssistantView.swift").read_text(encoding="utf-8")
    assert "if api.chatMessages.isEmpty" in asst_src
    assert "Nessun messaggio in cronologia" in asst_src
    assert ".disabled(api.isStreamingChat || api.chatMessages.isEmpty)" in asst_src


# =============================================================================
# R3 Boundaries: Negative Roadmap & Stack Probes (4 unmarked tests)
# =============================================================================


def test_t2_r3_01_excluded_roadmap_routes_return_404_not_401_or_500(client):
    """[R3] Excluded roadmap paths (/api/ppg/*, /api/auth/*, /api/connectors/*, /api/widget/*) return 404."""
    for path in (
        "/api/ppg/stream",
        "/api/ppg/calibrate",
        "/api/auth/login",
        "/api/auth/token",
        "/api/connectors/dexcom",
        "/api/connectors/libre",
        "/api/widget/snapshot",
    ):
        get_r = client.get(path, follow_redirects=False)
        post_r = client.post(path, json={}, follow_redirects=False)
        assert get_r.status_code == 404, f"GET {path} returned {get_r.status_code}"
        assert post_r.status_code == 404, f"POST {path} returned {post_r.status_code}"


def test_t2_r3_02_commercial_cgm_providers_rejected_on_device_endpoints(client):
    """[R3] Commercial CGM or BLE PPG providers are rejected (404/422) on device endpoints."""
    assert client.post("/api/devices/dexcom/toggle").status_code == 404
    assert client.post("/api/devices/librelinkup/toggle").status_code == 404
    for provider in ("dexcom", "librelinkup", "ppg_ble"):
        resp = client.post("/api/devices/sync", json={"provider": provider})
        assert resp.status_code == 422, f"Expected 422 for {provider}, got {resp.status_code}"


def test_t2_r3_03_unauthenticated_mutations_and_doctor_writes_succeed(client, mock_ollama):
    """[R3] Mutating patient and doctor endpoints succeed (200) without auth headers or session cookies."""
    assert client.post("/api/ingest", json={"glucose": 128.0, "source": "cgm_sim"}).status_code == 200
    assert (
        client.post(
            "/api/events",
            json={"event_type": "meal", "title": "Spuntino", "carbs": 15, "insulin_units": 0, "duration_min": 0},
        ).status_code
        == 200
    )
    assert client.patch("/api/profile", json={"target_low": 72, "target_high": 175}).status_code == 200
    assert (
        client.patch("/api/doctor/patients/1", json={"clinical_notes": "Controllo R3 ok"}).status_code == 200
    )
    assert (
        client.post(
            "/api/doctor/patients/1/labs",
            json={"test_name": "HbA1c", "test_date": "2026-11-20", "value": "6.6", "unit": "%"},
        ).status_code
        == 200
    )
    assert (
        client.post(
            "/api/doctor/recommendations",
            json={"model": "mock-gluco:latest", "patient_id": 1, "save_note": False},
        ).status_code
        == 200
    )


def test_t2_r3_04_ios_swift_imports_and_no_spm_packages():
    """[R3] iOS Swift sources use only native Apple system frameworks (no SPM packages or third-party SDKs)."""
    allowed_imports = {"Foundation", "SwiftUI", "Charts", "HealthKit", "XCTest", "GlucoPulse"}
    observed_imports: set[str] = set()

    for swift_file in list(IOS_APP_DIR.rglob("*.swift")) + list(IOS_TESTS_DIR.rglob("*.swift")):
        for line in swift_file.read_text(encoding="utf-8").splitlines():
            m = re.match(r"^\s*(?:@testable\s+)?import\s+([A-Za-z_][A-Za-z0-9_]*)", line)
            if m:
                observed_imports.add(m.group(1))

    assert observed_imports <= allowed_imports, f"Disallowed Swift imports: {observed_imports - allowed_imports}"
    assert not (IOS_ROOT / "Package.swift").exists()
    assert not (IOS_ROOT / "Package.resolved").exists()
