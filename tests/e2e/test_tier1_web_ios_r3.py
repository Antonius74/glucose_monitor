"""Tier 1 Opaque-Box E2E Tests — Web Portals (F9–F10), iOS App (F11–F13), & R3 Scope (31 tests)."""

from __future__ import annotations

import json
import os
import plistlib
import re
import subprocess
import urllib.request
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
IOS_ROOT = REPO_ROOT / "ios" / "GlucoPulse"
IOS_PROJECT = IOS_ROOT / "GlucoPulse.xcodeproj"
IOS_PBXPROJ = IOS_PROJECT / "project.pbxproj"
IOS_SCHEME = IOS_PROJECT / "xcshareddata" / "xcschemes" / "GlucoPulse.xcscheme"
IOS_APP_DIR = IOS_ROOT / "GlucoPulse"
IOS_TESTS_DIR = IOS_ROOT / "GlucoPulseTests"
IOS_INFO_PLIST = IOS_APP_DIR / "Info.plist"
IOS_ENTITLEMENTS = IOS_APP_DIR / "GlucoPulse.entitlements"
IOS_ASSETS_DIR = IOS_APP_DIR / "Assets.xcassets"

XCODE_DEVELOPER_DIR = "/Applications/Xcode.app/Contents/Developer"
DEFAULT_SIM_UDID = "B1E3CFE7-12C8-424B-9067-BD100830A491"

APP_SWIFT_FILES = (
    "GlucoPulseApp.swift",
    "Models.swift",
    "APIClient.swift",
    "HealthKitManager.swift",
    "Views/DashboardView.swift",
    "Views/AnalyticsView.swift",
    "Views/HealthKitView.swift",
    "Views/AssistantView.swift",
    "Views/QuickLogSheet.swift",
)
TEST_SWIFT_FILES = (
    "ModelsTests.swift",
    "APIClientTests.swift",
)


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
def ios_tier1_derived_data(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Module-scoped isolated DerivedData directory under tmp_path (never touches ios/GlucoPulse/build/)."""
    return tmp_path_factory.mktemp("ios_t1_derived_data")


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


def _install_sse_chunk_splitter(cdp_browser: Any, target_path: str) -> None:
    """Wrap window.fetch in Chrome for target_path so a real SSE frame is split mid-JSON across reader.read() calls."""
    installed = cdp_browser.eval(
        f"""(() => {{
            window.__sseSplitApplied = false;
            if (window.__sseFetchWrappedPath === {json.dumps(target_path)}) return true;
            window.__sseFetchWrappedPath = {json.dumps(target_path)};
            const origFetch = window.__origFetch || window.fetch.bind(window);
            window.__origFetch = origFetch;
            const target = {json.dumps(target_path)};
            window.fetch = async function(input, init) {{
                const urlStr = typeof input === 'string' ? input : (input && input.url ? input.url : '');
                const resp = await origFetch(input, init);
                if (!urlStr.includes(target) || !resp.ok || !resp.body) {{
                    return resp;
                }}
                const upstreamReader = resp.body.getReader();
                const encoder = new TextEncoder();
                const decoder = new TextDecoder();
                let didSplit = false;
                const splitStream = new ReadableStream({{
                    async pull(controller) {{
                        const {{ value, done }} = await upstreamReader.read();
                        if (done) {{
                            controller.close();
                            return;
                        }}
                        if (!didSplit) {{
                            const text = decoder.decode(value, {{ stream: true }});
                            const tokIdx = text.indexOf('"token"');
                            if (text.includes('data: ') && tokIdx !== -1 && text.length > tokIdx + 12) {{
                                const cut = tokIdx + 11;
                                didSplit = true;
                                window.__sseSplitApplied = true;
                                controller.enqueue(encoder.encode(text.slice(0, cut)));
                                await new Promise(r => setTimeout(r, 15));
                                controller.enqueue(encoder.encode(text.slice(cut)));
                                return;
                            }}
                        }}
                        controller.enqueue(value);
                    }},
                    cancel(reason) {{
                        return upstreamReader.cancel(reason);
                    }}
                }});
                return new Response(splitStream, {{
                    status: resp.status,
                    statusText: resp.statusText,
                    headers: resp.headers
                }});
            }};
            return true;
        }})()"""
    )
    assert installed is True


# =============================================================================
# Feature 9: Patient Web Portal (/) — 5 Browser Tests
# =============================================================================


@pytest.mark.browser
def test_t1_f9_01_patient_portal_clean_load_and_5_tabs(live_server, cdp_browser):
    """[Target M3] Patient Portal loads cleanly with 5 tabs, no #tab-doctor, link to /medico, and #mainGlucoseChart."""
    cdp_browser.clear_events()
    cdp_browser.navigate(f"{live_server}/", wait_load=True)
    _wait_patient_hydrated(cdp_browser)

    # Orphaned #tab-doctor removed; strictly 5 tab sections + link to /medico
    layout = cdp_browser.eval(
        """(() => {
            const tabs = Array.from(document.querySelectorAll('.tab-section')).map(el => el.id);
            const hasDoctorTab = document.querySelector('#tab-doctor') !== null;
            const medicoLink = document.querySelector('a[href="/medico"]');
            const canvas = document.querySelector('#mainGlucoseChart');
            const rect = canvas ? canvas.getBoundingClientRect() : null;
            const st = typeof state !== 'undefined' ? state : undefined;
            return {
                tabs,
                hasDoctorTab,
                hasMedicoLink: !!medicoLink,
                heroGlucose: document.querySelector('#hero-glucose')?.textContent?.trim(),
                canvasOk: !!canvas && rect.width > 50 && rect.height > 50,
                chartLoaded: typeof Chart !== 'undefined',
                mainChartActive: !!st?.charts?.main,
            };
        })()"""
    )
    assert layout["hasDoctorTab"] is False
    assert set(layout["tabs"]) == {
        "tab-dashboard",
        "tab-analytics",
        "tab-vitals",
        "tab-assistant",
        "tab-settings",
    }
    assert layout["hasMedicoLink"] is True
    assert float(layout["heroGlucose"]) > 0
    assert layout["canvasOk"] is True
    if layout["chartLoaded"]:
        assert layout["mainChartActive"] is True

    # Cycle through all 5 tabs via #desktop-nav
    for tab in ("analytics", "vitals", "assistant", "settings", "dashboard"):
        cdp_browser.click(f'#desktop-nav [data-tab="{tab}"]')
        is_active = cdp_browser.wait_for(
            f"!document.querySelector('#tab-{tab}').classList.contains('hidden')",
            timeout=8.0,
        )
        assert is_active

    cdp_browser.assert_clean()


@pytest.mark.browser
def test_t1_f9_02_analytics_and_vitals_smart_devices(live_server, cdp_browser):
    """[Target M3] Analytics (7/14/30d, charts, patterns) and Vitals (devices toggle/sync, chart) work cleanly."""
    cdp_browser.clear_events()
    cdp_browser.navigate(f"{live_server}/", wait_load=True)
    _wait_patient_hydrated(cdp_browser)

    # Switch to Analytics tab
    cdp_browser.click('#desktop-nav [data-tab="analytics"]')
    cdp_browser.wait_for(
        "!document.querySelector('#tab-analytics').classList.contains('hidden') "
        "&& document.querySelector('#an-gmi')?.textContent?.trim() !== '--%'",
        timeout=10.0,
    )

    an_check = cdp_browser.eval(
        """(() => {
            const agp = document.querySelector('#agpChart')?.getBoundingClientRect();
            const a1c = document.querySelector('#a1cChart')?.getBoundingClientRect();
            const st = typeof state !== 'undefined' ? state : undefined;
            return {
                agpOk: !!agp && agp.width > 50 && agp.height > 50,
                a1cOk: !!a1c && a1c.width > 50 && a1c.height > 50,
                patternsCount: document.querySelectorAll('#patterns-grid > div').length,
                gmi: document.querySelector('#an-gmi')?.textContent?.trim(),
                chartLoaded: typeof Chart !== 'undefined',
                agpRendered: !!st?.charts?.agp,
                a1cRendered: !!st?.charts?.a1c,
            };
        })()"""
    )
    assert an_check["agpOk"] is True
    assert an_check["a1cOk"] is True
    assert an_check["patternsCount"] >= 1
    assert an_check["gmi"].endswith("%")
    if an_check["chartLoaded"]:
        assert an_check["agpRendered"] is True
        assert an_check["a1cRendered"] is True

    # Change analytics window 14 -> 7 -> 30
    cdp_browser.select("#analytics-days-select", "7")
    cdp_browser.wait_for("(typeof state !== 'undefined' ? state : undefined)?.analytics?.days === 7", timeout=8.0)
    cdp_browser.select("#analytics-days-select", "30")
    cdp_browser.wait_for("(typeof state !== 'undefined' ? state : undefined)?.analytics?.days === 30", timeout=8.0)

    # Switch to Vitals & Smart Devices tab
    cdp_browser.click('#desktop-nav [data-tab="vitals"]')
    cdp_browser.wait_for(
        "!document.querySelector('#tab-vitals').classList.contains('hidden') "
        "&& document.querySelectorAll('#smart-devices-grid > div').length === 4",
        timeout=10.0,
    )

    vitals_rect = cdp_browser.eval(
        "(() => { const r = document.querySelector('#vitalsChart')?.getBoundingClientRect(); "
        "const st = typeof state !== 'undefined' ? state : undefined; "
        "return { ok: !!r && r.width > 50 && r.height > 50, chartLoaded: typeof Chart !== 'undefined', "
        "vitalsRendered: !!st?.charts?.vitals }; })()"
    )
    assert vitals_rect["ok"] is True
    if vitals_rect["chartLoaded"]:
        assert vitals_rect["vitalsRendered"] is True

    # Toggle Garmin device & sync Apple Watch, verify DOM badge + SQLite persistence across reload
    before_garmin = bool(
        cdp_browser.eval(
            "Boolean((typeof state !== 'undefined' ? state : undefined)?.dashboard?.devices"
            "?.find(d => d.provider === 'garmin')?.connected)"
        )
    )
    expected_badge_after = "Disconnesso" if before_garmin else "Connesso"

    cdp_browser.click('button[data-device-action="toggle"][data-provider="garmin"]')
    cdp_browser.wait_for(
        f"Boolean((typeof state !== 'undefined' ? state : undefined)?.dashboard?.devices"
        f"?.find(d => d.provider === 'garmin')?.connected) === {json.dumps(not before_garmin)}",
        timeout=8.0,
    )
    garmin_card_text = cdp_browser.eval(
        "Array.from(document.querySelectorAll('#smart-devices-grid > div'))"
        ".find(el => (el.textContent || '').includes('Garmin'))?.textContent || ''"
    )
    assert expected_badge_after in garmin_card_text

    prev_sync = cdp_browser.eval(
        "(typeof state !== 'undefined' ? state : undefined)?.dashboard?.devices"
        "?.find(d => d.provider === 'apple_watch')?.last_sync ?? ''"
    )
    cdp_browser.click('button[data-device-action="sync"][data-provider="apple_watch"]')
    cdp_browser.wait_for(
        f"""(() => {{
            const d = (typeof state !== 'undefined' ? state : undefined)?.dashboard?.devices
                ?.find(x => x.provider === 'apple_watch');
            return Boolean(d?.last_sync) && d.last_sync !== {json.dumps(prev_sync)};
        }})()""",
        timeout=8.0,
    )

    # Reload and verify device toggle + sync persisted in SQLite
    cdp_browser.navigate(f"{live_server}/", wait_load=True)
    _wait_patient_hydrated(cdp_browser)
    after_garmin = bool(
        cdp_browser.eval(
            "Boolean((typeof state !== 'undefined' ? state : undefined)?.dashboard?.devices"
            "?.find(d => d.provider === 'garmin')?.connected)"
        )
    )
    assert after_garmin is (not before_garmin)

    devs_api = _http_get_json(f"{live_server}/api/devices")["devices"]
    garmin_api = next(d for d in devs_api if d["provider"] == "garmin")
    watch_api = next(d for d in devs_api if d["provider"] == "apple_watch")
    assert bool(garmin_api["connected"]) is (not before_garmin)
    assert bool(watch_api["last_sync"]) and watch_api["last_sync"] != prev_sync

    cdp_browser.assert_clean()


@pytest.mark.browser
def test_t1_f9_03_quick_log_modals_and_simulation_controls(live_server, cdp_browser):
    """[Baseline] Quick Log (meal, insulin, exercise, reading) and sim controls (+30s, pause, scenario, timeframe) persist."""
    cdp_browser.clear_events()
    cdp_browser.navigate(f"{live_server}/", wait_load=True)
    _wait_patient_hydrated(cdp_browser)

    # 1. Meal Quick Log
    cdp_browser.eval("openLogModal('meal')")
    cdp_browser.wait_for("!document.querySelector('#log-modal').classList.contains('hidden')")
    cdp_browser.fill('#modal-form input[name="title"]', "E2E Pasta Integrale")
    cdp_browser.fill('#modal-form input[name="carbs"]', "62")
    cdp_browser.select('#modal-form select[name="glycemic_index"]', "medium")
    cdp_browser.click('#modal-form button[type="submit"]')
    cdp_browser.wait_for(
        "document.querySelector('#log-modal').classList.contains('hidden') "
        "&& document.querySelector('#recent-events-list')?.textContent?.includes('E2E Pasta Integrale')",
        timeout=10.0,
    )

    # 2. Insulin Quick Log
    cdp_browser.eval("openLogModal('insulin')")
    cdp_browser.wait_for("!document.querySelector('#log-modal').classList.contains('hidden')")
    cdp_browser.fill('#modal-form input[name="title"]', "E2E Bolo Cena")
    cdp_browser.fill('#modal-form input[name="insulin_units"]', "6.5")
    cdp_browser.click('#modal-form button[type="submit"]')
    cdp_browser.wait_for(
        "document.querySelector('#log-modal').classList.contains('hidden') "
        "&& document.querySelector('#recent-events-list')?.textContent?.includes('E2E Bolo Cena')",
        timeout=10.0,
    )

    # 3. Exercise Quick Log
    cdp_browser.eval("openLogModal('exercise')")
    cdp_browser.wait_for("!document.querySelector('#log-modal').classList.contains('hidden')")
    cdp_browser.fill('#modal-form input[name="title"]', "E2E Ciclismo")
    cdp_browser.fill('#modal-form input[name="duration_min"]', "40")
    cdp_browser.click('#modal-form button[type="submit"]')
    cdp_browser.wait_for(
        "document.querySelector('#log-modal').classList.contains('hidden') "
        "&& document.querySelector('#recent-events-list')?.textContent?.includes('E2E Ciclismo')",
        timeout=10.0,
    )

    # 4. Manual Fingerstick Reading
    cdp_browser.eval("openLogModal('reading')")
    cdp_browser.wait_for("!document.querySelector('#log-modal').classList.contains('hidden')")
    cdp_browser.fill('#modal-form input[name="glucose"]', "177")
    cdp_browser.click('#modal-form button[type="submit"]')
    cdp_browser.wait_for(
        "document.querySelector('#log-modal').classList.contains('hidden') "
        "&& document.querySelector('#hero-glucose')?.textContent?.trim() === '177'",
        timeout=10.0,
    )

    # 5. Simulation controls: scenario, pause/resume, +30s Ora, timeframe
    cdp_browser.select("#scenario-select", "post_meal_spike")
    cdp_browser.wait_for(
        "(typeof state !== 'undefined' ? state : undefined)?.profile?.simulation_scenario === 'post_meal_spike'",
        timeout=8.0,
    )

    cdp_browser.click("#btn-sim-pause")
    cdp_browser.wait_for(
        "Boolean((typeof state !== 'undefined' ? state : undefined)?.profile?.simulation_paused)",
        timeout=8.0,
    )
    assert "Riprendi" in cdp_browser.eval("document.querySelector('#btn-sim-pause').textContent")

    cdp_browser.click("#btn-sim-pause")
    cdp_browser.wait_for(
        "!(typeof state !== 'undefined' ? state : undefined)?.profile?.simulation_paused",
        timeout=8.0,
    )
    assert "Pausa" in cdp_browser.eval("document.querySelector('#btn-sim-pause').textContent")

    prev_ts = cdp_browser.eval(
        "(typeof state !== 'undefined' ? state : undefined)?.dashboard?.latest_reading?.timestamp"
    )
    cdp_browser.click('button[onclick="triggerManualSim()"]')
    cdp_browser.wait_for(
        f"(typeof state !== 'undefined' ? state : undefined)?.dashboard?.latest_reading?.timestamp !== {json.dumps(prev_ts)}",
        timeout=10.0,
    )

    cdp_browser.click('#timeframe-buttons button[data-hours="6"]')
    cdp_browser.wait_for("(typeof state !== 'undefined' ? state : undefined)?.hours === 6", timeout=8.0)

    # Verify DB persistence via reload
    cdp_browser.navigate(f"{live_server}/", wait_load=True)
    _wait_patient_hydrated(cdp_browser)
    ev_text = cdp_browser.eval("document.querySelector('#recent-events-list').textContent")
    assert "E2E Pasta Integrale" in ev_text
    assert "E2E Bolo Cena" in ev_text
    assert "E2E Ciclismo" in ev_text
    assert cdp_browser.eval("(typeof state !== 'undefined' ? state : undefined)?.profile?.simulation_scenario") == "post_meal_spike"

    cdp_browser.assert_clean()


@pytest.mark.browser
def test_t1_f9_04_mmol_conversion_and_dirty_form_protection(live_server, cdp_browser):
    """[Target M3] Settings mmol/L converts hero, rate, TIR legend, and charts; unsaved #prof-name survives refreshAll()."""
    cdp_browser.clear_events()
    cdp_browser.navigate(f"{live_server}/", wait_load=True)
    _wait_patient_hydrated(cdp_browser)

    # Switch to Settings
    cdp_browser.click('#desktop-nav [data-tab="settings"]')
    cdp_browser.wait_for(
        "!document.querySelector('#tab-settings').classList.contains('hidden') "
        "&& document.querySelector('#prof-name')?.value === 'Antonio Latela'",
        timeout=8.0,
    )

    # Dirty-form polling protection: edit #prof-name, trigger refreshAll(), ensure edit is NOT overwritten
    cdp_browser.fill("#prof-name", "Antonio Dirty Edit")
    cdp_browser.eval("refreshAll().then(() => true)")
    cdp_browser.wait_for("true", timeout=5.0)
    assert cdp_browser.eval("document.querySelector('#prof-name').value") == "Antonio Dirty Edit"

    # Restore valid name, switch unit to mmol/L, and save
    cdp_browser.fill("#prof-name", "Antonio Latela")
    cdp_browser.select("#prof-unit", "mmol/L")
    cdp_browser.click('#profile-form button[type="submit"]')
    cdp_browser.wait_for("(typeof state !== 'undefined' ? state : undefined)?.unit === 'mmol/L'", timeout=10.0)

    # Switch back to Dashboard and inspect mmol/L conversions
    cdp_browser.click('#desktop-nav [data-tab="dashboard"]')
    cdp_browser.wait_for(
        "!document.querySelector('#tab-dashboard').classList.contains('hidden') "
        "&& document.querySelector('#hero-unit')?.textContent?.trim() === 'mmol/L'",
        timeout=8.0,
    )

    dash_mmol = cdp_browser.eval(
        """(() => {
            const heroVal = parseFloat(document.querySelector('#hero-glucose')?.textContent?.trim() || 'NaN');
            const heroRate = document.querySelector('#hero-rate')?.textContent || '';
            const tirLegend = document.querySelector('#tir-legend')?.textContent || '';
            const chartLoaded = typeof Chart !== 'undefined';
            const st = typeof state !== 'undefined' ? state : undefined;
            let mainChartMmolOk = null;
            if (chartLoaded && st?.charts?.main) {
                const c = st.charts.main;
                const histVals = (c.data.datasets[0]?.data || []).filter(v => v !== null && !isNaN(v));
                const maxHist = histVals.length ? Math.max(...histVals) : 0;
                const yMaxScale = c.options?.scales?.y?.suggestedMax ?? c.options?.scales?.y?.max ?? 999;
                const tBox = c.options?.plugins?.annotation?.annotations?.targetBox;
                mainChartMmolOk = maxHist > 0 && maxHist < 35 && yMaxScale < 35 && (!tBox || (tBox.yMin < 10 && tBox.yMax < 20));
            }
            return { heroVal, heroRate, tirLegend, chartLoaded, mainChartMmolOk };
        })()"""
    )
    assert 1.1 <= dash_mmol["heroVal"] <= 33.3
    assert "mmol/L/min" in dash_mmol["heroRate"]
    assert "70-180" not in dash_mmol["tirLegend"]
    assert any(tok in dash_mmol["tirLegend"] for tok in ("3.9", "10.0", "13.9", "3.0"))
    if dash_mmol["chartLoaded"]:
        assert dash_mmol["mainChartMmolOk"] is True

    # Switch to Analytics and check AGP chart scaling when Chart.js is loaded
    cdp_browser.click('#desktop-nav [data-tab="analytics"]')
    cdp_browser.wait_for(
        "!document.querySelector('#tab-analytics').classList.contains('hidden') "
        "&& document.querySelector('#an-gmi')?.textContent?.trim() !== '--%'",
        timeout=10.0,
    )
    agp_check = cdp_browser.eval(
        """(() => {
            const st = typeof state !== 'undefined' ? state : undefined;
            if (typeof Chart === 'undefined' || !st?.charts?.agp) return { checked: false };
            const ds = st.charts.agp.data.datasets;
            const vals = ds.flatMap(d => d.data || []).filter(v => v !== null && !isNaN(v));
            const maxVal = vals.length ? Math.max(...vals) : 999;
            return { checked: true, maxVal };
        })()"""
    )
    if agp_check["checked"]:
        assert 1.0 < agp_check["maxVal"] < 35.0

    cdp_browser.assert_clean()


@pytest.mark.browser
def test_t1_f9_05_assistant_sse_streaming_and_history(live_server, mock_ollama_server, cdp_browser):
    """[Target M3] Patient AI context modal, browser-split SSE streaming, reload persistence, and clear history."""
    mock_ollama_server.split_json_lines = True
    mock_ollama_server.set_chunks(["Primo ", "secondo ", "terzo."])

    cdp_browser.clear_events()
    cdp_browser.navigate(f"{live_server}/", wait_load=True)
    _wait_patient_hydrated(cdp_browser)

    # Wait for Ollama model dropdown population
    cdp_browser.wait_for(
        "Boolean(document.querySelector('#ollama-model-select')?.value)",
        timeout=10.0,
    )

    cdp_browser.click('#desktop-nav [data-tab="assistant"]')
    cdp_browser.wait_for("!document.querySelector('#tab-assistant').classList.contains('hidden')")

    # Context modal preview
    cdp_browser.click('button[onclick="previewAssistantContext()"]')
    cdp_browser.wait_for(
        "!document.querySelector('#context-modal').classList.contains('hidden') "
        "&& document.querySelector('#context-preview-text')?.textContent?.includes('Antonio')",
        timeout=8.0,
    )
    cdp_browser.click("#context-modal button")
    cdp_browser.wait_for("document.querySelector('#context-modal').classList.contains('hidden')")

    # Wrap window.fetch for /api/assistant/chat/stream to split a real SSE frame mid-JSON across reader.read() chunks
    _install_sse_chunk_splitter(cdp_browser, "/api/assistant/chat/stream")

    # Send chat prompt and verify split-chunk SSE assembly
    cdp_browser.fill("#chat-input", "Analizza la mia glicemia attuale")
    cdp_browser.click("#chat-send-btn")
    cdp_browser.wait_for(
        """(() => {
            const btn = document.querySelector('#chat-send-btn');
            const bodies = document.querySelectorAll('#chat-messages .prose-body');
            if (!btn || btn.disabled || bodies.length === 0) return false;
            const lastText = bodies[bodies.length - 1].textContent || '';
            return !lastText.includes('⏳') && lastText.includes('Primo secondo terzo.');
        })()""",
        timeout=15.0,
    )
    assert cdp_browser.eval("Boolean(window.__sseSplitApplied)") is True

    # Reload and verify persisted chat history
    cdp_browser.navigate(f"{live_server}/", wait_load=True)
    _wait_patient_hydrated(cdp_browser)
    cdp_browser.click('#desktop-nav [data-tab="assistant"]')
    cdp_browser.wait_for(
        "document.querySelector('#chat-messages')?.textContent?.includes('Primo secondo terzo.')",
        timeout=10.0,
    )

    # Clear history via UI
    cdp_browser.click('button[onclick="clearChatHistory()"]')
    cdp_browser.wait_for(
        "!document.querySelector('#chat-messages')?.textContent?.includes('Primo secondo terzo.')",
        timeout=8.0,
    )
    hist_after = _http_get_json(f"{live_server}/api/assistant/history")
    assert hist_after["messages"] == []

    cdp_browser.assert_clean()


# =============================================================================
# Feature 10: Doctor Endocrinology Web Portal (/medico) — 5 Browser Tests
# =============================================================================


@pytest.mark.browser
def test_t1_f10_01_doctor_portal_clean_load_cohort_scope_search_filter(live_server, cdp_browser):
    """[Target M3] Doctor Portal loads cleanly with / link, 8 cohort patients, scope toggle, search & status filter."""
    cdp_browser.clear_events()
    cdp_browser.navigate(f"{live_server}/medico", wait_load=True)
    _wait_doctor_cohort_hydrated(cdp_browser)

    initial = cdp_browser.eval(
        """(() => ({
            rows: document.querySelectorAll('#patients-tbody tr').length,
            hasPatientLink: !!document.querySelector('a[href="/"]'),
            heading: document.querySelector('#cohort-heading')?.textContent || '',
            kpis: document.querySelectorAll('#cohort-kpis > div').length,
        }))()"""
    )
    assert initial["rows"] == 8
    assert initial["hasPatientLink"] is True
    assert "Istituto" in initial["heading"]
    assert initial["kpis"] == 6

    # Scope toggle: #scope-mine vs #scope-inst
    cdp_browser.click("#scope-mine")
    cdp_browser.wait_for(
        "(typeof mState !== 'undefined' ? mState : undefined)?.scope === 'my_patients' "
        "&& document.querySelectorAll('#patients-tbody tr').length < 8",
        timeout=8.0,
    )
    mine_rows = int(cdp_browser.eval("document.querySelectorAll('#patients-tbody tr').length"))
    assert 1 <= mine_rows < 8

    cdp_browser.click("#scope-inst")
    cdp_browser.wait_for(
        "(typeof mState !== 'undefined' ? mState : undefined)?.scope === 'institute' "
        "&& document.querySelectorAll('#patients-tbody tr').length === 8",
        timeout=8.0,
    )

    # Search & filter
    cdp_browser.fill("#patient-search", "Giulia")
    assert int(cdp_browser.eval("document.querySelectorAll('#patients-tbody tr').length")) == 1
    assert "Giulia Marchetti" in cdp_browser.eval("document.querySelector('#patients-tbody').textContent")

    cdp_browser.fill("#patient-search", "")
    cdp_browser.select("#patient-filter", "critical")
    crit_rows = int(cdp_browser.eval("document.querySelectorAll('#patients-tbody tr').length"))
    assert 1 <= crit_rows <= 8

    cdp_browser.select("#patient-filter", "all")
    assert int(cdp_browser.eval("document.querySelectorAll('#patients-tbody tr').length")) == 8

    cdp_browser.assert_clean()


@pytest.mark.browser
def test_t1_f10_02_patient_record_charts_and_cdss(live_server, cdp_browser):
    """[Target M3] Patient record renders sensor grid, CDSS cards, #recAgpChart target band, #recTirChart accurate labels, #recRadarChart."""
    cdp_browser.clear_events()
    cdp_browser.navigate(f"{live_server}/medico", wait_load=True)
    _wait_doctor_cohort_hydrated(cdp_browser)

    # Open live patient #1 explicitly (Antonio Latela — cohort sorts ORDER BY gri DESC so he is not first row)
    _open_doctor_patient(cdp_browser, "Antonio Latela")
    _wait_doctor_record_hydrated(cdp_browser)

    rec_info = cdp_browser.eval(
        """(() => {
            const agpR = document.querySelector('#recAgpChart')?.getBoundingClientRect();
            const tirR = document.querySelector('#recTirChart')?.getBoundingClientRect();
            const radR = document.querySelector('#recRadarChart')?.getBoundingClientRect();
            const chartLoaded = typeof Chart !== 'undefined';
            const ms = typeof mState !== 'undefined' ? mState : undefined;
            let agpHasTargetBand = null;
            let tirLabels = null;
            let tirData = null;
            let tirSubtitle = document.querySelector('#recTirChart')?.closest('.glass-card')?.textContent || '';
            let radarCount = 0;

            if (chartLoaded && ms?.charts?.agp) {
                const agp = ms.charts.agp;
                const hasAnno = Object.keys(agp.options?.plugins?.annotation?.annotations || {}).length > 0;
                const hasTargetDataset = (agp.data?.datasets || []).length > 3
                    && (agp.data.datasets || []).some(ds => /target|70|180/i.test(ds.label || ''));
                agpHasTargetBand = hasAnno || hasTargetDataset;
            }
            if (chartLoaded && ms?.charts?.tir) {
                const tir = ms.charts.tir;
                tirLabels = tir.data?.labels || [];
                tirData = tir.data?.datasets?.[0]?.data || [];
            }
            if (chartLoaded && ms?.charts?.radar) {
                radarCount = (ms.charts.radar.data?.datasets?.[0]?.data || []).length;
            }
            return {
                sensorCards: document.querySelectorAll('#rec-sensor-grid > div').length,
                cdssCards: document.querySelectorAll('#rec-cdss-cards > div').length,
                agpOk: !!agpR && agpR.width > 50 && agpR.height > 50,
                tirOk: !!tirR && tirR.width > 50 && tirR.height > 50,
                radOk: !!radR && radR.width > 50 && radR.height > 50,
                chartLoaded,
                agpHasTargetBand,
                tirLabels,
                tirData,
                tirSubtitle,
                radarCount,
            };
        })()"""
    )

    assert rec_info["sensorCards"] == 12
    assert rec_info["cdssCards"] >= 1
    assert rec_info["agpOk"] is True
    assert rec_info["tirOk"] is True
    assert rec_info["radOk"] is True

    if rec_info["chartLoaded"]:
        assert rec_info["agpHasTargetBand"] is True
        assert rec_info["radarCount"] == 6
        labels = rec_info["tirLabels"]
        data = rec_info["tirData"]
        assert len(labels) == len(data) and len(data) >= 3
        total_pct = sum(float(x) for x in data)
        assert 98.0 <= total_pct <= 102.0
        # Ensure subtitle & slices are consistent (no unrepresented TITR claim in subtitle when 3 slices only)
        if len(labels) == 3:
            assert "TITR" not in rec_info["tirSubtitle"] or any("TITR" in lbl for lbl in labels)

    cdp_browser.assert_clean()


@pytest.mark.browser
def test_t1_f10_03_editable_clinical_record_persists_across_reload(live_server, cdp_browser):
    """[Target M3] Editing clinical notes & basal units on live patient #1 persists across reload and syncs profile."""
    cdp_browser.clear_events()
    cdp_browser.navigate(f"{live_server}/medico", wait_load=True)
    _wait_doctor_cohort_hydrated(cdp_browser)

    # Open live patient #1 explicitly (Antonio Latela — NOT tr:first-child since cohort sorts ORDER BY gri DESC)
    _open_doctor_patient(cdp_browser, "Antonio Latela")
    _wait_doctor_record_hydrated(cdp_browser)
    assert cdp_browser.eval("(typeof mState !== 'undefined' ? mState : undefined)?.currentPatientId") == 1

    cdp_browser.fill("#ed-notes", "Nota clinica E2E verificata: ridurre basale serale.")
    cdp_browser.fill("#ed-basal", "19.5")
    cdp_browser.fill("#ed-tlow", "75")
    cdp_browser.fill("#ed-thigh", "165")
    cdp_browser.click('form[onsubmit="savePatientRecord(event)"] button[type="submit"]')

    cdp_browser.wait_for(
        "(typeof mState !== 'undefined' ? mState : undefined)?.currentRecord?.patient?.basal_units === 19.5 "
        "&& (typeof mState !== 'undefined' ? mState : undefined)?.currentRecord?.patient?.target_low === 75",
        timeout=10.0,
    )

    # Reload /medico and reopen Antonio Latela (#1)
    cdp_browser.navigate(f"{live_server}/medico", wait_load=True)
    _wait_doctor_cohort_hydrated(cdp_browser)
    _open_doctor_patient(cdp_browser, "Antonio Latela")
    _wait_doctor_record_hydrated(cdp_browser)

    assert cdp_browser.eval("document.querySelector('#ed-notes').value") == (
        "Nota clinica E2E verificata: ridurre basale serale."
    )
    assert float(cdp_browser.eval("document.querySelector('#ed-basal').value")) == 19.5
    assert int(cdp_browser.eval("document.querySelector('#ed-tlow').value")) == 75
    assert int(cdp_browser.eval("document.querySelector('#ed-thigh').value")) == 165

    # Verify live patient #1 sync to /api/dashboard profile
    dash = _http_get_json(f"{live_server}/api/dashboard?hours=1")
    assert dash["profile"]["basal_units"] == 19.5
    assert dash["profile"]["target_low"] == 75
    assert dash["profile"]["target_high"] == 165

    cdp_browser.assert_clean()


@pytest.mark.browser
def test_t1_f10_04_labs_and_medications_crud_persists_across_reload(live_server, cdp_browser):
    """[Baseline] Medications (add/toggle/delete) and Labs (add/delete) CRUD persists across /medico reload."""
    cdp_browser.clear_events()
    cdp_browser.navigate(f"{live_server}/medico", wait_load=True)
    _wait_doctor_cohort_hydrated(cdp_browser)

    # Open patient #2 (Giulia Marchetti)
    _open_doctor_patient(cdp_browser, "Giulia Marchetti")
    _wait_doctor_record_hydrated(cdp_browser)

    # Add medication
    cdp_browser.fill("#med-name", "E2E Metformina XR")
    cdp_browser.select("#med-cat", "orale")
    cdp_browser.fill("#med-dose", "1000 mg")
    cdp_browser.fill("#med-sched", "Dopo cena")
    cdp_browser.click('form[onsubmit="addMedication(event)"] button[type="submit"]')
    cdp_browser.wait_for(
        "document.querySelector('#rec-meds-list')?.textContent?.includes('E2E Metformina XR')",
        timeout=10.0,
    )

    # Toggle the newly added medication (Sospendi -> Attiva)
    cdp_browser.eval(
        """(() => {
            const card = Array.from(document.querySelectorAll('#rec-meds-list > div'))
                .find(el => el.textContent.includes('E2E Metformina XR'));
            card?.querySelector('button')?.click();
        })()"""
    )
    cdp_browser.wait_for(
        """(() => {
            const card = Array.from(document.querySelectorAll('#rec-meds-list > div'))
                .find(el => el.textContent.includes('E2E Metformina XR'));
            return card?.textContent?.includes('Attiva');
        })()""",
        timeout=10.0,
    )

    # Add lab result
    cdp_browser.fill("#lab-name", "E2E Vitamina D")
    cdp_browser.fill("#lab-date", "2026-11-22")
    cdp_browser.fill("#lab-val", "34.5")
    cdp_browser.fill("#lab-unit", "ng/mL")
    cdp_browser.click('form[onsubmit="addLab(event)"] button[type="submit"]')
    cdp_browser.wait_for(
        "document.querySelector('#rec-labs-list')?.textContent?.includes('E2E Vitamina D')",
        timeout=10.0,
    )

    # Reload and verify persistence
    cdp_browser.navigate(f"{live_server}/medico", wait_load=True)
    _wait_doctor_cohort_hydrated(cdp_browser)
    _open_doctor_patient(cdp_browser, "Giulia Marchetti")
    _wait_doctor_record_hydrated(cdp_browser)

    assert "E2E Metformina XR" in cdp_browser.eval("document.querySelector('#rec-meds-list').textContent")
    assert "E2E Vitamina D" in cdp_browser.eval("document.querySelector('#rec-labs-list').textContent")

    # Delete both created items and verify removal persists
    cdp_browser.eval(
        """(() => {
            const mCard = Array.from(document.querySelectorAll('#rec-meds-list > div'))
                .find(el => el.textContent.includes('E2E Metformina XR'));
            const btns = mCard?.querySelectorAll('button') || [];
            btns[btns.length - 1]?.click();
        })()"""
    )
    cdp_browser.wait_for(
        "!document.querySelector('#rec-meds-list')?.textContent?.includes('E2E Metformina XR')",
        timeout=10.0,
    )

    cdp_browser.eval(
        """(() => {
            const lCard = Array.from(document.querySelectorAll('#rec-labs-list > div'))
                .find(el => el.textContent.includes('E2E Vitamina D'));
            lCard?.querySelector('button')?.click();
        })()"""
    )
    cdp_browser.wait_for(
        "!document.querySelector('#rec-labs-list')?.textContent?.includes('E2E Vitamina D')",
        timeout=10.0,
    )

    cdp_browser.assert_clean()


@pytest.mark.browser
def test_t1_f10_05_patient_scoped_advice_and_physician_ai_stream(live_server, mock_ollama_server, cdp_browser):
    """[Target M3] Patient #2 advice passes patient_id=2 to Ollama/backend and Physician AI #view-ai streams browser-split SSE."""
    mock_ollama_server.split_json_lines = True
    mock_ollama_server.set_chunks(["Valutazione ", "clinica ", "completata."])

    cdp_browser.clear_events()
    cdp_browser.navigate(f"{live_server}/medico", wait_load=True)
    _wait_doctor_cohort_hydrated(cdp_browser)

    # Open patient #2 (Giulia Marchetti)
    _open_doctor_patient(cdp_browser, "Giulia Marchetti")
    _wait_doctor_record_hydrated(cdp_browser)
    assert cdp_browser.eval("(typeof mState !== 'undefined' ? mState : undefined)?.currentPatientId") == 2

    mock_ollama_server.requests.clear()
    cdp_browser.click("#rec-ai-btn")
    cdp_browser.wait_for(
        "!document.querySelector('#rec-ai-btn').disabled "
        "&& document.querySelector('#rec-ai-box')?.textContent?.includes('Valutazione clinica completata.')",
        timeout=15.0,
    )

    # Verify Ollama received patient-scoped context for Giulia Marchetti (NOT Antonio Latela only)
    gen_reqs = [r for r in mock_ollama_server.requests if r["path"] in ("/api/generate", "/api/chat")]
    assert len(gen_reqs) >= 1
    last_prompt = json.dumps(gen_reqs[-1]["body"])
    assert "Giulia Marchetti" in last_prompt

    # Verify note was persisted under patient_id=2 (NOT patient #1)
    p2_detail = _http_get_json(f"{live_server}/api/doctor/patients/2?days=14")
    assert any("Valutazione clinica completata." in (n.get("content") or "") for n in p2_detail.get("notes", []))

    # Switch to Physician AI (#view-ai) and test browser-split SSE stream on /api/doctor/chat/stream
    mock_ollama_server.set_chunks(["Coorte ", "analizzata ", "correttamente."])
    cdp_browser.click("#med-tab-ai")
    cdp_browser.wait_for("!document.querySelector('#view-ai').classList.contains('hidden')")
    _install_sse_chunk_splitter(cdp_browser, "/api/doctor/chat/stream")

    cdp_browser.fill("#med-chat-input", "Riassumi i pazienti critici")
    cdp_browser.click("#med-chat-btn")
    cdp_browser.wait_for(
        """(() => {
            const btn = document.querySelector('#med-chat-btn');
            const msgs = document.querySelectorAll('#med-chat-messages .ai-prose');
            if (!btn || btn.disabled || msgs.length === 0) return false;
            const last = msgs[msgs.length - 1].textContent || '';
            return !last.includes('⏳') && last.includes('Coorte analizzata correttamente.');
        })()""",
        timeout=15.0,
    )
    assert cdp_browser.eval("Boolean(window.__sseSplitApplied)") is True

    cdp_browser.assert_clean()


# =============================================================================
# Feature 11: iOS Networking, Codable Models & XCTests (5 tests)
# =============================================================================


@pytest.mark.ios
def test_t1_f11_01_xcodebuild_build_for_testing(ios_tier1_derived_data: Path):
    """[Target M4] GlucoPulse scheme builds Debug app and GlucoPulseTests for iOS Simulator cleanly."""
    env = os.environ.copy()
    env["DEVELOPER_DIR"] = XCODE_DEVELOPER_DIR
    dest = _resolve_ios_destination(env)

    res = _run_xcodebuild(
        [
            "-configuration",
            "Debug",
            "-destination",
            dest,
            "-derivedDataPath",
            str(ios_tier1_derived_data),
            "build-for-testing",
        ],
        timeout=300,
    )
    combined = res.stdout + "\n" + res.stderr
    assert res.returncode == 0, f"xcodebuild build-for-testing failed:\n{combined[-4000:]}"
    assert "TEST BUILD SUCCEEDED" in combined or "BUILD SUCCEEDED" in combined

    products_dir = ios_tier1_derived_data / "Build" / "Products" / "Debug-iphonesimulator"
    assert (products_dir / "GlucoPulse.app").exists()
    assert (products_dir / "GlucoPulseTests.xctest").exists() or (
        products_dir / "GlucoPulse.app" / "PlugIns" / "GlucoPulseTests.xctest"
    ).exists()


@pytest.mark.ios
def test_t1_f11_02_xctest_suite_passes(ios_tier1_derived_data: Path):
    """[Target M4] All 28 XCTest cases in ModelsTests (11) and APIClientTests (17) pass on iOS Simulator."""
    expected_tests = sum(
        len(
            re.findall(
                r"^\s*func\s+test\w*\s*\(",
                (IOS_TESTS_DIR / name).read_text(encoding="utf-8"),
                re.MULTILINE,
            )
        )
        for name in TEST_SWIFT_FILES
    )
    assert expected_tests == 28, f"Expected 28 XCTest methods across {TEST_SWIFT_FILES}, found {expected_tests}"

    env = os.environ.copy()
    env["DEVELOPER_DIR"] = XCODE_DEVELOPER_DIR
    dest = _resolve_ios_destination(env)

    products_dir = ios_tier1_derived_data / "Build" / "Products" / "Debug-iphonesimulator"
    action = "test-without-building" if (products_dir / "GlucoPulse.app").exists() else "test"

    res = _run_xcodebuild(
        [
            "-configuration",
            "Debug",
            "-destination",
            dest,
            "-derivedDataPath",
            str(ios_tier1_derived_data),
            action,
        ],
        timeout=300,
    )
    combined = res.stdout + "\n" + res.stderr
    assert res.returncode == 0, f"xcodebuild {action} failed:\n{combined[-4000:]}"
    assert "TEST SUCCEEDED" in combined or "TEST EXECUTE SUCCEEDED" in combined
    assert re.search(
        rf"Executed\s+{expected_tests}\s+tests,\s+with\s+0\s+failures",
        combined,
    ), combined[-2500:]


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


def _parse_swift_struct_fields(struct_body: str) -> dict[str, bool]:
    """Return {field_name: is_optional} for top-level stored properties in a Swift struct body."""
    fields: dict[str, bool] = {}
    depth = 0
    in_block_comment = False

    for raw_line in struct_body.splitlines():
        line = raw_line.strip()
        if not line:
            continue

        # Record stored property only at struct top-level (depth == 0) before braces change
        if depth == 0 and not in_block_comment and not line.startswith("//") and "{" not in line:
            m = re.match(r"^(?:let|var)\s+([A-Za-z_][A-Za-z0-9_]*)\s*:\s*([^=/{]+)", line)
            if m:
                fname = m.group(1)
                ftype = m.group(2).strip()
                fields[fname] = ftype.endswith("?")

        # Update brace depth ignoring strings & comments
        i = 0
        n = len(raw_line)
        in_str = False
        while i < n:
            ch = raw_line[i]
            nxt = raw_line[i + 1] if i + 1 < n else ""
            if in_block_comment:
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
                    break
                if ch == "/" and nxt == "*":
                    in_block_comment = True
                    i += 1
                elif ch == '"':
                    in_str = True
                elif ch == "{":
                    depth += 1
                elif ch == "}":
                    depth = max(0, depth - 1)
            i += 1
    return fields


def test_t1_f11_03_codable_get_schema_parity(client, mock_ollama):
    """[Target M4] FastAPI GET payloads satisfy every Swift Codable struct field & optionality in Models.swift."""
    models_src = (IOS_APP_DIR / "Models.swift").read_text(encoding="utf-8")
    assert "enum AnalyticsResult: Decodable" in models_src

    expected_swift_schemas: dict[str, dict[str, bool]] = {
        "UserProfile": {
            "id": False,
            "name": False,
            "age": False,
            "diabetes_type": False,
            "target_low": False,
            "target_high": False,
            "urgent_low": True,
            "urgent_high": True,
            "carb_ratio": False,
            "isf": False,
            "basal_units": False,
            "unit": False,
            "simulation_paused": False,
            "simulation_scenario": False,
        },
        "GlucoseReading": {
            "timestamp": False,
            "glucose": False,
            "trend_rate": False,
            "trend_arrow": False,
            "iob": False,
            "cob": False,
            "source": False,
        },
        "VitalSnapshot": {
            "timestamp": False,
            "heart_rate": False,
            "hrv": False,
            "systolic_bp": False,
            "diastolic_bp": False,
            "spo2": False,
            "body_temp": False,
            "steps": False,
            "sleep_score": False,
            "stress_level": True,
            "sleep_hours": True,
            "deep_sleep_min": True,
            "active_calories": True,
            "resting_hr": True,
            "device_source": True,
        },
        "AnomalyItem": {
            "id": False,
            "timestamp": False,
            "anomaly_type": False,
            "severity": False,
            "title": False,
            "metrics_summary": False,
            "status": False,
        },
        "DashboardResponse": {
            "profile": False,
            "latest_reading": True,
            "readings": False,
            "latest_vital": True,
            "anomalies": True,
            "next_reading_in_seconds": False,
        },
        "ForecastPoint": {
            "minutes_ahead": False,
            "timestamp": False,
            "predicted": False,
            "p10": False,
            "p90": False,
        },
        "PredictionResponse": {
            "model_name": False,
            "anchor_timestamp": True,
            "anchor_glucose": True,
            "hypo_risk_pct": False,
            "hyper_risk_pct": False,
            "points": False,
        },
        "TIRBreakdown": {
            "very_low": False,
            "low": False,
            "in_range": False,
            "high": False,
            "very_high": False,
        },
        "A1cProjection": {
            "current_gmi": False,
            "projected_30d": False,
            "projected_60d": False,
            "projected_90d": False,
            "trend_direction": False,
        },
        "AnalyticsResponse": {
            "mean_glucose": False,
            "sd": False,
            "cv": False,
            "gmi": False,
            "ea1c": False,
            "a1c_ifcc": False,
            "mage": False,
            "lbgi": True,
            "hbgi": True,
            "tir": False,
            "a1c_projection": False,
        },
        "OllamaModel": {
            "name": False,
        },
        "OllamaModelsResponse": {
            "available": False,
            "models": False,
            "error": True,
        },
        "ChatHistoryItem": {
            "id": True,
            "timestamp": True,
            "role": False,
            "model": True,
            "content": False,
        },
        "ChatHistoryResponse": {
            "messages": False,
        },
    }

    for struct_name, expected_fields in expected_swift_schemas.items():
        body = _extract_swift_brace_block(models_src, rf"\bstruct\s+{re.escape(struct_name)}\b[^{{]*\{{")
        actual_fields = _parse_swift_struct_fields(body)
        for field_name, is_opt in expected_fields.items():
            assert field_name in actual_fields, f"{struct_name} missing field {field_name!r} in Models.swift"
            assert actual_fields[field_name] is is_opt, (
                f"{struct_name}.{field_name} optionality mismatch: expected optional={is_opt}, got {actual_fields[field_name]}"
            )

    dash = client.get("/api/dashboard?hours=24")
    assert dash.status_code == 200
    d = dash.json()
    for key, is_opt in expected_swift_schemas["DashboardResponse"].items():
        assert key in d
        if not is_opt:
            assert d[key] is not None
    for prof_key, is_opt in expected_swift_schemas["UserProfile"].items():
        if not is_opt:
            assert prof_key in d["profile"] and d["profile"][prof_key] is not None
    assert isinstance(d["readings"], list) and len(d["readings"]) > 0
    for rk in expected_swift_schemas["GlucoseReading"]:
        assert rk in d["readings"][0] and d["readings"][0][rk] is not None
    if d.get("latest_vital") is not None:
        for vk, is_opt in expected_swift_schemas["VitalSnapshot"].items():
            if not is_opt:
                assert vk in d["latest_vital"] and d["latest_vital"][vk] is not None

    pred = client.get("/api/predict?horizon=120")
    assert pred.status_code == 200
    p = pred.json()
    for pk, is_opt in expected_swift_schemas["PredictionResponse"].items():
        assert pk in p
        if not is_opt:
            assert p[pk] is not None
    assert len(p["points"]) >= 1
    for fpk in expected_swift_schemas["ForecastPoint"]:
        assert fpk in p["points"][0] and p["points"][0][fpk] is not None

    an = client.get("/api/analytics?days=14")
    assert an.status_code == 200
    a = an.json()
    for ak, is_opt in expected_swift_schemas["AnalyticsResponse"].items():
        assert ak in a
        if not is_opt:
            assert a[ak] is not None
    for tk in expected_swift_schemas["TIRBreakdown"]:
        assert tk in a["tir"] and a["tir"][tk] is not None
    for pk in expected_swift_schemas["A1cProjection"]:
        assert pk in a["a1c_projection"] and a["a1c_projection"][pk] is not None

    om = client.get("/api/ollama/models")
    assert om.status_code == 200
    assert om.json()["available"] is True
    assert isinstance(om.json()["models"], list) and len(om.json()["models"]) >= 1
    assert "name" in om.json()["models"][0]

    hist = client.get("/api/assistant/history")
    assert hist.status_code == 200
    assert isinstance(hist.json().get("messages"), list)


def test_t1_f11_04_api_client_write_and_sse_parity(client, mock_ollama):
    """[Target M4] FastAPI write, anomaly LLM/ack, SSE streaming, and history clear routes match APIClient.swift."""
    api_src = (IOS_APP_DIR / "APIClient.swift").read_text(encoding="utf-8")
    for outgoing_key in (
        '"glucose"',
        '"source"',
        '"event_type"',
        '"title"',
        '"carbs"',
        '"insulin_units"',
        '"duration_min"',
        '"user_feedback"',
        '"model"',
        '"message"',
    ):
        assert outgoing_key in api_src, f"APIClient.swift missing outgoing JSON key {outgoing_key}"

    # Empty POST /api/ingest -> simulated
    sim = client.post("/api/ingest")
    assert sim.status_code == 200
    assert sim.json()["status"] == "simulated"

    # Manual glucose ingest (ios_manual)
    man = client.post("/api/ingest", json={"glucose": 142.5, "source": "ios_manual"})
    assert man.status_code == 200
    assert man.json()["status"] == "ingested"

    # Event creation (APIClient.logEvent payload)
    ev = client.post(
        "/api/events",
        json={
            "event_type": "meal",
            "title": "Pranzo iOS",
            "carbs": 48.0,
            "insulin_units": 0.0,
            "duration_min": 0,
        },
    )
    assert ev.status_code == 200

    # Trigger multimodal anomaly via high stress + low sleep + elevated glucose
    sync = client.post(
        "/api/devices/sync",
        json={"provider": "apple_watch", "heart_rate": 98, "hrv": 18, "stress_level": 86, "sleep_hours": 4.2},
    )
    assert sync.status_code == 200
    hi = client.post("/api/ingest", json={"glucose": 232.0, "source": "ios_manual"})
    assert hi.status_code == 200

    dash = client.get("/api/dashboard?hours=1").json()
    open_anom = next((a for a in dash.get("anomalies", []) if a["status"] == "open"), None)
    assert open_anom is not None
    for anom_key in ("id", "timestamp", "anomaly_type", "severity", "title", "metrics_summary", "status"):
        assert anom_key in open_anom and open_anom[anom_key] is not None

    ask = client.post(f"/api/anomalies/{open_anom['id']}/ask-llm", json={"model": "mock-gluco:latest"})
    assert ask.status_code == 200
    assert isinstance(ask.json().get("question"), str) and len(ask.json()["question"]) > 0

    ack = client.post(
        f"/api/anomalies/{open_anom['id']}/ack",
        json={"user_feedback": "Verificato da app iOS"},
    )
    assert ack.status_code == 200
    assert ack.json()["status"] == "acknowledged"

    # SSE chat stream & history schema & clear
    stream = client.post(
        "/api/assistant/chat/stream",
        json={"model": "mock-gluco:latest", "message": "Come va la glicemia?"},
    )
    assert stream.status_code == 200
    assert "text/event-stream" in stream.headers["content-type"]
    frames = _parse_sse_events(stream.text)
    assert frames[-1].get("done") is True
    assert "".join(f.get("token", "") for f in frames) == "Analisi CGM completata."

    hist = client.get("/api/assistant/history").json()
    assert len(hist["messages"]) >= 2
    for hkey in ("role", "content"):
        assert hkey in hist["messages"][0] and hist["messages"][0][hkey] is not None

    cleared = client.delete("/api/assistant/history")
    assert cleared.status_code == 200
    assert cleared.json()["status"] == "cleared"


def test_t1_f11_05_xcode_project_scheme_plist_entitlements_assets():
    """[Target M4] Xcode project, shared scheme, Info.plist, entitlements, and Assets.xcassets are properly configured."""
    assert IOS_SCHEME.exists()
    scheme_text = IOS_SCHEME.read_text(encoding="utf-8")
    assert "GlucoPulse.app" in scheme_text
    assert "GlucoPulseTests.xctest" in scheme_text
    assert 'skipped = "NO"' in scheme_text

    pbxproj = IOS_PBXPROJ.read_text(encoding="utf-8")
    assert "IPHONEOS_DEPLOYMENT_TARGET = 17.0;" in pbxproj
    for rel in APP_SWIFT_FILES:
        assert (IOS_APP_DIR / rel).exists(), f"Missing Swift app file: {rel}"
        assert Path(rel).name in pbxproj
    for rel in TEST_SWIFT_FILES:
        assert (IOS_TESTS_DIR / rel).exists(), f"Missing Swift test file: {rel}"
        assert Path(rel).name in pbxproj

    with open(IOS_INFO_PLIST, "rb") as fh:
        plist_data = plistlib.load(fh)
    assert plist_data["NSAppTransportSecurity"]["NSAllowsArbitraryLoads"] is True
    assert isinstance(plist_data.get("NSHealthShareUsageDescription"), str) and plist_data["NSHealthShareUsageDescription"]
    assert isinstance(plist_data.get("NSHealthUpdateUsageDescription"), str) and plist_data["NSHealthUpdateUsageDescription"]

    with open(IOS_ENTITLEMENTS, "rb") as fh:
        ent_data = plistlib.load(fh)
    assert ent_data.get("com.apple.developer.healthkit") is True

    for asset_json in (
        IOS_ASSETS_DIR / "Contents.json",
        IOS_ASSETS_DIR / "AccentColor.colorset" / "Contents.json",
        IOS_ASSETS_DIR / "AppIcon.appiconset" / "Contents.json",
    ):
        assert asset_json.exists()
        parsed = json.loads(asset_json.read_text(encoding="utf-8"))
        assert isinstance(parsed, dict)


# =============================================================================
# Feature 12: iOS HealthKit & Simulator Safety (5 unmarked tests)
# =============================================================================


def test_t1_f12_01_healthkit_zero_force_unwraps():
    """[Target M4] HealthKitManager.swift and app Swift files contain zero force-unwraps on HK types, casts, or URLs."""
    hk_src = (IOS_APP_DIR / "HealthKitManager.swift").read_text(encoding="utf-8")
    assert "quantityType(forIdentifier: $0)!" not in hk_src
    assert "categoryType(forIdentifier:" in hk_src
    assert "categoryType(forIdentifier: .sleepAnalysis)!" not in hk_src
    assert "quantityIds.compactMap { HKObjectType.quantityType(forIdentifier: $0) }" in hk_src
    assert "if let sleepType = HKObjectType.categoryType(forIdentifier: .sleepAnalysis)" in hk_src

    for rel in APP_SWIFT_FILES:
        src = (IOS_APP_DIR / rel).read_text(encoding="utf-8")
        assert not re.search(
            r"HK(?:Object|Quantity|Category)Type\.(?:quantityType|categoryType)\([^)]+\)\s*!",
            src,
            re.DOTALL,
        ), rel
        assert not re.search(r"\bas!\s*HK", src), rel
        assert not re.search(r"\bURL\s*\(\s*string:[^)]*\)\s*!", src, re.DOTALL), rel


def test_t1_f12_02_healthkit_sleep_analysis_and_overlap_merge():
    """[Target M4] HealthKitManager requests .sleepAnalysis in readTypes, queries it in fetchLatestMetrics, and merges overlaps."""
    hk_src = (IOS_APP_DIR / "HealthKitManager.swift").read_text(encoding="utf-8")

    read_types_body = _extract_swift_brace_block(hk_src, r"\bvar\s+readTypes\s*:\s*Set<HKObjectType>\s*\{")
    assert ".sleepAnalysis" in read_types_body
    assert "categoryType(forIdentifier: .sleepAnalysis)" in read_types_body

    fetch_body = _extract_swift_brace_block(hk_src, r"\bfunc\s+fetchLatestMetrics\s*\([^)]*\)\s*(?:async\s*)?\{")
    assert "queryRecentSleepHours()" in fetch_body

    sleep_query_body = _extract_swift_brace_block(
        hk_src, r"\bfunc\s+queryRecentSleepHours\s*\([^)]*\)\s*(?:async\s*)?->\s*Double\?\s*\{"
    )
    assert ".sleepAnalysis" in sleep_query_body
    assert "mergeSleepDurationHours(" in sleep_query_body

    for stage in ("asleepUnspecified", "asleepCore", "asleepDeep", "asleepREM"):
        assert stage in hk_src


def test_t1_f12_03_simulator_no_fake_watch_metrics():
    """[Target M4] Empty HealthKit store yields nil metrics & .noSamplesOrDenied without fabricating Watch values."""
    hk_src = (IOS_APP_DIR / "HealthKitManager.swift").read_text(encoding="utf-8")
    for prop in (
        "@Published var latestGlucose: Double?",
        "@Published var heartRate: Int?",
        "@Published var hrv: Int?",
        "@Published var steps: Int?",
        "@Published var activeCalories: Int?",
        "@Published var sleepHours: Double?",
    ):
        assert prop in hk_src

    fetch_body = _extract_swift_brace_block(hk_src, r"\bfunc\s+fetchLatestMetrics\s*\([^)]*\)\s*(?:async\s*)?\{")
    assert "??" not in fetch_body, "Unexpected nil-coalescing fallback '??' in fetchLatestMetrics()"
    for metric_prop in ("latestGlucose", "heartRate", "hrv", "steps", "activeCalories", "sleepHours"):
        assign_match = re.search(rf"^\s*{metric_prop}\s*=\s*(.+)$", fetch_body, re.MULTILINE)
        assert assign_match is not None, f"Missing assignment to {metric_prop} in fetchLatestMetrics()"
        rhs = assign_match.group(1)
        assert "??" not in rhs, f"Unexpected fallback '??' in {metric_prop} assignment: {rhs!r}"

    assert "if availableCount == 0" in fetch_body
    assert "availability = .noSamplesOrDenied" in fetch_body
    assert "guard hasAnySample else" in hk_src

    view_src = (IOS_APP_DIR / "Views" / "HealthKitView.swift").read_text(encoding="utf-8")
    assert "Simula Sync Apple Watch (Demo)" in view_src
    assert "hk.availability == .noSamplesOrDenied || hk.availability == .unavailable" in view_src


def test_t1_f12_04_backend_accepts_healthkit_and_apple_watch_sync(client):
    """[Target M4] Backend accepts apple_healthkit glucose ingest and apple_watch telemetry sync and reflects in dashboard."""
    ing = client.post("/api/ingest", json={"glucose": 118.4, "source": "apple_healthkit"})
    assert ing.status_code == 200
    assert ing.json()["reading"]["source"] == "apple_healthkit"
    assert ing.json()["reading"]["glucose"] == pytest.approx(118.4, abs=0.1)

    sync = client.post(
        "/api/devices/sync",
        json={
            "provider": "apple_watch",
            "heart_rate": 68,
            "hrv": 54,
            "steps": 4200,
            "active_calories": 210,
            "sleep_hours": 7.5,
        },
    )
    assert sync.status_code == 200
    assert sync.json()["telemetry"]["provider"] == "apple_watch"

    dash = client.get("/api/dashboard?hours=1").json()
    lv = dash["latest_vital"]
    assert lv["device_source"] == "apple_watch"
    assert lv["heart_rate"] == 68
    assert lv["hrv"] == 54
    assert lv["steps"] == 4200
    assert lv["active_calories"] == 210
    assert lv["sleep_hours"] == pytest.approx(7.5, abs=0.05)


def test_t1_f12_05_healthkit_view_nil_safe_rendering():
    """[Target M4] HealthKitView renders 'Nessun dato'/'—' fallbacks and gates Sync button on hasAnySample."""
    view_src = (IOS_APP_DIR / "Views" / "HealthKitView.swift").read_text(encoding="utf-8")
    assert view_src.count('?? "Nessun dato"') == 6
    assert view_src.count('?? "—"') == 3
    assert 'vital.device_source ?? "apple_watch"' in view_src
    assert ".disabled(!hk.hasAnySample || hk.isSyncing)" in view_src


# =============================================================================
# Feature 13: iOS SwiftUI Views & Quick Log (5 unmarked tests)
# =============================================================================


def test_t1_f13_01_dashboard_view_chart_and_dynamic_profile_contract():
    """[Target M4] DashboardView uses Date x-axis, P10-P90 AreaMark, dynamic profile targets/unit, and unclipped Y>260."""
    src = (IOS_APP_DIR / "Views" / "DashboardView.swift").read_text(encoding="utf-8")
    assert "AxisValueLabel(format: .dateTime.hour().minute())" in src
    assert "AreaMark(" in src
    assert "RectangleMark(" in src
    assert "api.dashboard?.profile.unit" in src
    assert "api.dashboard?.profile.target_low" in src
    assert "api.dashboard?.profile.target_high" in src
    assert "GlucoseUnitHelper.displayValue" in src
    assert ".chartYScale(domain: displayVal(yBounds.min)...displayVal(yBounds.max))" in src
    assert "max(260.0, ceil(rawMax / 10.0) * 10.0 + 10.0)" in src


def test_t1_f13_02_analytics_view_error_retry_and_units():
    """[Target M4] AnalyticsView shows error/retry UI on unavailable analytics and formats metrics in profile unit."""
    src = (IOS_APP_DIR / "Views" / "AnalyticsView.swift").read_text(encoding="utf-8")
    assert "Impossibile caricare le analisi" in src
    assert 'Text("Riprova")' in src
    assert "await api.refreshAll()" in src
    assert "api.analyticsError ?? api.lastError" in src
    assert "GlucoseUnitHelper.formatGlucose" in src
    assert "GlucoseUnitHelper.displayValue" in src


def test_t1_f13_03_assistant_view_offline_banner_autoscroll_history():
    """[Target M4] AssistantView shows Ollama offline banner, ScrollViewReader auto-scroll, history load, and streaming guards."""
    src = (IOS_APP_DIR / "Views" / "AssistantView.swift").read_text(encoding="utf-8")
    assert "Ollama locale non raggiungibile" in src
    assert 'Button("Riprova")' in src
    assert "ScrollViewReader" in src
    assert 'proxy.scrollTo("chatBottom", anchor: .bottom)' in src
    assert "onChange(of: api.chatMessages.count)" in src
    assert "onChange(of: api.chatMessages.last?.content)" in src
    assert "await api.loadChatHistory()" in src
    assert ".disabled(api.isStreamingChat)" in src


def test_t1_f13_04_quick_log_payloads_accepted_by_backend(client):
    """[Target M4] Exact JSON payloads emitted by QuickLogSheet (meal, insulin, exercise, glucose) succeed and persist."""
    r_meal = client.post(
        "/api/events",
        json={"event_type": "meal", "title": "Colazione QuickLog", "carbs": 45.5, "insulin_units": 0, "duration_min": 0},
    )
    r_ins = client.post(
        "/api/events",
        json={"event_type": "insulin", "title": "Bolo QuickLog", "carbs": 0, "insulin_units": 4.5, "duration_min": 0},
    )
    r_ex = client.post(
        "/api/events",
        json={"event_type": "exercise", "title": "Corsa QuickLog", "carbs": 0, "insulin_units": 0, "duration_min": 35},
    )
    r_bg = client.post("/api/ingest", json={"glucose": 140.5, "source": "ios_manual"})

    assert r_meal.status_code == 200
    assert r_ins.status_code == 200
    assert r_ex.status_code == 200
    assert r_bg.status_code == 200

    dash = client.get("/api/dashboard?hours=1").json()
    titles = {e["title"] for e in dash["events"]}
    assert {"Colazione QuickLog", "Bolo QuickLog", "Corsa QuickLog"}.issubset(titles)
    assert dash["latest_reading"]["glucose"] == pytest.approx(140.5, abs=0.1)
    assert dash["latest_reading"]["source"] == "ios_manual"


def test_t1_f13_05_root_tabview_and_anomaly_navigation_wiring():
    """[Target M4] GlucoPulseApp wires 4 tabs, environment objects, boot tasks, and anomaly -> AI tab navigation."""
    src = (IOS_APP_DIR / "GlucoPulseApp.swift").read_text(encoding="utf-8")
    assert "DashboardView(onOpenAssistant: { selectedTab = 3 })" in src
    assert "AnalyticsView()" in src
    assert "HealthKitView()" in src
    assert "AssistantView()" in src
    assert ".environmentObject(api)" in src
    assert ".environmentObject(hk)" in src
    assert "await api.refreshAll()" in src
    assert "await api.loadModels()" in src
    assert "await api.loadChatHistory()" in src
    assert "api.startAutoRefresh()" in src


# =============================================================================
# R3: Scope & Stack Preservation (6 unmarked negative tests)
# =============================================================================


def test_t1_r3_01_no_auth_rbac_jwt_oauth_walls(client):
    """[R3] Zero authentication/RBAC/JWT/OAuth walls on portals, API routes, OpenAPI schema, or Python sources."""
    for path in (
        "/",
        "/medico",
        "/api/health",
        "/api/dashboard",
        "/api/analytics",
        "/api/predict",
        "/api/devices",
        "/api/anomalies",
        "/api/doctor/overview",
        "/api/doctor/cohort",
        "/api/doctor/patients/1",
    ):
        resp = client.get(path, follow_redirects=False)
        assert resp.status_code == 200, f"Unexpected status {resp.status_code} for {path}"

    spec = client.get("/openapi.json").json()
    assert "securitySchemes" not in (spec.get("components") or {})
    for route_path, methods in (spec.get("paths") or {}).items():
        assert not any(
            route_path.startswith(prefix)
            for prefix in ("/api/auth", "/api/login", "/api/token", "/api/oauth", "/api/rbac")
        ), f"Disallowed auth route: {route_path}"
        for op in methods.values():
            if isinstance(op, dict):
                assert "security" not in op

    forbidden = ("OAuth2PasswordBearer", "HTTPBearer", "pyjwt", "jose", "passlib", "authlib", "fastapi_users")
    for py_file in (REPO_ROOT / "app").rglob("*.py"):
        text = py_file.read_text(encoding="utf-8")
        for token in forbidden:
            assert token not in text, f"Found {token} in {py_file}"


def test_t1_r3_02_no_commercial_cgm_oauth_connectors(client):
    """[R3] No commercial CGM cloud connectors (Dexcom/LibreLinkUp/Medtronic) while preserving trend-arrow terminology."""
    devices = client.get("/api/devices").json()["devices"]
    providers = {d["provider"] for d in devices}
    assert providers == {"apple_watch", "garmin", "oura", "fitbit"}

    spec = client.get("/openapi.json").json()
    for route_path in (spec.get("paths") or {}):
        assert not any(
            tok in route_path.lower() for tok in ("/dexcom", "/libre", "/cgm/oauth", "/connectors")
        ), f"Disallowed CGM connector route: {route_path}"

    # Targeted connector tokens (avoids benign docstring 'Dexcom/Libre-style trend arrow' in app/simulator.py:27)
    connector_patterns = (
        "pydexcom",
        "dexcom_share",
        "share2.dexcom",
        "api.dexcom",
        "librelinkup",
        "libreview",
        "oauth2/token",
        "client_secret",
    )
    scan_files = list((REPO_ROOT / "app").rglob("*.py")) + list(IOS_APP_DIR.rglob("*.swift"))
    for src_file in scan_files:
        low = src_file.read_text(encoding="utf-8").lower()
        for pat in connector_patterns:
            assert pat not in low, f"Disallowed connector pattern {pat!r} in {src_file}"


def test_t1_r3_03_no_ppg_or_corebluetooth_optical_pipeline(client):
    """[R3] No PPG non-invasive optical pipeline (/api/ppg*) or CoreBluetooth/SEN-11574 integration."""
    spec = client.get("/openapi.json").json()
    for route_path in (spec.get("paths") or {}):
        assert not route_path.startswith("/api/ppg")
        assert not route_path.startswith("/api/ble")

    assert client.get("/api/ppg").status_code == 404
    assert client.post("/api/ppg/ingest", json={"raw": 1}).status_code == 404

    forbidden_ppg = (
        "CoreBluetooth",
        "CBCentralManager",
        "CBPeripheral",
        "SEN-11574",
        "sen11574",
        "/api/ppg",
        "NSBluetoothAlwaysUsageDescription",
        "NSBluetoothPeripheralUsageDescription",
    )
    scan_files = (
        list((REPO_ROOT / "app").rglob("*.py"))
        + list((REPO_ROOT / "app" / "static").rglob("*"))
        + list(IOS_APP_DIR.rglob("*"))
    )
    for item in scan_files:
        if item.is_file() and item.suffix in {".py", ".js", ".html", ".css", ".swift", ".plist", ".entitlements"}:
            content = item.read_text(encoding="utf-8", errors="replace")
            for tok in forbidden_ppg:
                assert tok not in content, f"Disallowed PPG/BLE token {tok!r} in {item}"


def test_t1_r3_04_no_widgetkit_live_activities_or_watchos_targets():
    """[R3] GlucoPulse.xcodeproj has strictly iOS app + XCTest targets (no WidgetKit, Live Activities, or watchOS)."""
    pbxproj = IOS_PBXPROJ.read_text(encoding="utf-8")
    product_types = re.findall(r'productType = "([^"]+)";', pbxproj)
    assert set(product_types) == {
        "com.apple.product-type.application",
        "com.apple.product-type.bundle.unit-test",
    }
    assert "WidgetExtension" not in pbxproj
    assert "watchapp" not in pbxproj.lower()

    platforms = re.findall(r'SUPPORTED_PLATFORMS = "([^"]+)";', pbxproj)
    assert platforms and all(p == "iphoneos iphonesimulator" for p in platforms)

    forbidden_ios = (
        "WidgetKit",
        "ActivityKit",
        "WatchKit",
        "WatchConnectivity",
        "NSSupportsLiveActivities",
        "ActivityAttributes",
        "DynamicIsland",
    )
    for item in [IOS_PBXPROJ, IOS_SCHEME, IOS_INFO_PLIST, IOS_ENTITLEMENTS, *IOS_APP_DIR.rglob("*.swift")]:
        text = item.read_text(encoding="utf-8", errors="replace")
        for tok in forbidden_ios:
            assert tok not in text, f"Disallowed iOS extension token {tok!r} in {item}"


def test_t1_r3_05_preserved_python_and_static_web_stack():
    """[R3] Python FastAPI/scikit-learn stack and static HTML/JS/CSS portals are preserved without Node/SPA toolchains."""
    req_lines = (REPO_ROOT / "requirements.txt").read_text(encoding="utf-8").lower()
    for required_pkg in ("fastapi", "uvicorn", "pydantic", "scikit-learn", "numpy", "scipy", "httpx", "pytest"):
        assert required_pkg in req_lines
    for excluded_pkg in ("playwright", "selenium", "pyppeteer", "sqlalchemy", "alembic", "pyjwt", "python-jose", "authlib", "pydexcom"):
        assert excluded_pkg not in req_lines

    for node_artifact in ("package.json", "package-lock.json", "node_modules", "tsconfig.json", "vite.config.ts", "vite.config.js", "webpack.config.js"):
        assert not (REPO_ROOT / node_artifact).exists()

    index_html = (REPO_ROOT / "app" / "static" / "index.html").read_text(encoding="utf-8")
    medico_html = (REPO_ROOT / "app" / "static" / "medico.html").read_text(encoding="utf-8")
    assert '/static/app.js' in index_html
    assert '/static/styles.css' in index_html
    assert '/static/medico.js' in medico_html
    assert '/static/styles.css' in medico_html
    for spa_marker in ("react-dom", "vue.global", "/assets/index-", "vite/client"):
        assert spa_marker not in index_html.lower()
        assert spa_marker not in medico_html.lower()


def test_t1_r3_06_preserved_sqlite_ollama_and_ios_healthkit_stack(client):
    """[R3] Core SQLite (sqlite3), local Ollama HTTP client, and iOS HealthKit stack remain intact."""
    db_src = (REPO_ROOT / "app" / "database.py").read_text(encoding="utf-8")
    assert "import sqlite3" in db_src
    assert "glucose_monitor.db" in db_src

    ollama_src = (REPO_ROOT / "app" / "ollama_client.py").read_text(encoding="utf-8")
    assert "127.0.0.1:11434" in ollama_src

    hk_src = (IOS_APP_DIR / "HealthKitManager.swift").read_text(encoding="utf-8")
    assert "import HealthKit" in hk_src

    with open(IOS_ENTITLEMENTS, "rb") as fh:
        ent = plistlib.load(fh)
    assert ent.get("com.apple.developer.healthkit") is True
    assert client.get("/api/health").status_code == 200
