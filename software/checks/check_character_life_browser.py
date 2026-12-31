#!/usr/bin/env python3
"""Production Desktop/director/session/adapter with synthetic IO boundaries."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import time
from unittest.mock import patch

SOFTWARE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SOFTWARE))
from checks.check_desktop_app_browser import DesktopFixture, FIXTURE
from checks import check_desktop_app_browser as desktop_fixture
from bmo_ai.screen_profiles import SCREEN_PROFILES



def _onset_interleaving_child():
    """Schedule real player-start AFTER the Host's event drain for one turn.

    Only injected IO scheduling changes. Record the actual published snapshot
    before the next owner poll; do not extend output duration or event freshness.
    """
    child = desktop_fixture.CHILD
    spawn = "    process=real_popen(command,**options);players.append(process);counts['players']+=1"
    gated_spawn = """    if scenario=='character' and (root/'split-onset').exists():
        deadline=time.monotonic()+3
        while not (root/'onset-refresh-entered').exists():
            if time.monotonic()>deadline:raise AssertionError('Onset owner boundary not reached')
            time.sleep(.001)
""" + spawn
    anchor = "    host=FeatureHost(**settings,client=client);hosts.append(host)"
    owner = anchor + """
    if scenario=='character':
        original_refresh=host._refresh
        def refresh():
            state=host.session.snapshot()
            if ((root/'split-onset').exists() and not (root/'onset-interleaving.json').exists()
                    and state['playback']=='prepared' and state['turn_id'] in host._proposals):
                (root/'onset-refresh-entered').touch()
                deadline=time.monotonic()+3
                while host.session.snapshot()['playback']!='started':
                    if time.monotonic()>deadline:raise AssertionError('Onset player boundary not reached')
                    time.sleep(.001)
                original_refresh()
                published=host.snapshot()
                evidence={key:published[key] for key in ('phase','emotion','character_life','system_diagnostics')}
                (root/'onset-interleaving.json').write_text(json.dumps(evidence))
                (root/'split-onset').unlink()
                return
            original_refresh()
        host._refresh=refresh
"""
    assert child.count(spawn) == child.count(anchor) == 1
    return child.replace(spawn, gated_spawn).replace(anchor, owner)


def _current_player_start_processed(state, turn):
    """A publication fence independent of the expected emotion/delivery value."""
    value = state['system_diagnostics']['arms']['conversation']
    return value['turn_id'] == turn and value['player_start_seen']


def run(profile="ci-synthetic", chromium="/usr/bin/chromium"):
    from playwright.sync_api import sync_playwright
    face = FIXTURE if profile == "ci-synthetic" else Path(SCREEN_PROFILES[profile]["default_path"])
    before = hashlib.sha256(face.read_bytes()).hexdigest()
    checks = []
    with tempfile.TemporaryDirectory(prefix="bmo-character-browser-") as directory:
        with patch.object(desktop_fixture, 'CHILD', _onset_interleaving_child()):
            fixture = DesktopFixture(directory, profile=profile, face=face, scenario="character",
                extra_args=("--character-life", "--ptt-trace", "--idle-voice", "--wake-word",
                            "--voice-bank-directory", str(Path(directory)/"character-bank")))
        try:
            status, initial_html = fixture.request("/")
            assert status == 200 and "<h1>Starting BMO…</h1>".encode() in initial_html
            assert 'id="loading-stage">Getting ready…'.encode() in initial_html
            with sync_playwright() as pw:
                browser = pw.chromium.launch(executable_path=chromium, headless=True,
                    env={"PATH": os.defpath, "HOME": directory, "LC_ALL": "C.UTF-8"},
                    args=["--no-sandbox", "--disable-gpu", "--mute-audio", "--disable-audio-output",
                          "--disable-background-networking", "--disable-component-update", "--disable-sync", "--no-first-run"])
                try:
                    page = browser.new_page(viewport={"width": 800, "height": 480})
                    page.set_default_timeout(8000)
                    page.route("**/*", lambda r: r.continue_() if r.request.url.startswith(fixture.url) else r.abort())
                    page.add_init_script("""window.__audioCalls=0;window.__entrances=0;window.__rootEntrances=0;
                        const originalAnimate=Element.prototype.animate;
                        Element.prototype.animate=function(...args){
                          if(this.matches('[data-bmo-expression-entrance]'))window.__entrances++;
                          if(['MAIN','IFRAME','SVG','BODY','HTML'].includes(this.tagName.toUpperCase()))window.__rootEntrances++;
                          return originalAnimate.apply(this,args);};
                        HTMLMediaElement.prototype.play=function(){window.__audioCalls++;throw Error('Browser audio forbidden')};""")
                    def wait(predicate):
                        deadline = time.monotonic() + 8
                        while time.monotonic() < deadline:
                            value = fixture.features()
                            if predicate(value): return value
                            page.wait_for_timeout(20)
                        raise AssertionError("Character production pipeline did not reach boundary: " + json.dumps(
                            {"phase": value.get("phase"), "ptt": value.get("ptt"),
                             "input": page.evaluate("()=>BMODesktop.inputEvidence")}))
                    held=[]
                    page.route("**/face.html?kiosk=1", lambda route: held.append(route))
                    page.goto(fixture.url, wait_until="domcontentloaded")
                    page.wait_for_function("()=>BMODesktop.state?.phase==='loading'")
                    assert page.locator("#splash h1").inner_text() == "Starting BMO…"
                    assert page.locator("#loading-stage").inner_text() == "Getting ready…"
                    assert 10 <= fixture.state()["progress_percent"] < 100
                    page.unroute("**/face.html?kiosk=1"); held.pop().continue_()
                    page.wait_for_function("()=>BMOIntegration.state?.source==='cached_greeting'&&BMOIntegration.state.playback==='started'")
                    assert page.evaluate("()=>window.__rootEntrances") == 0
                    assert page.locator('#face').content_frame.locator('body').evaluate('()=>window.__rootEntrances') == 0
                    expected_entrances = 0 if profile == 'ci-synthetic' else 1
                    assert page.locator('#face').content_frame.locator('body').evaluate('()=>window.__entrances') == expected_entrances
                    assert page.evaluate("()=>BMOIntegration.entranceState.status") == (
                        'artwork_unavailable' if profile == 'ci-synthetic' else 'completed')
                    assert fixture.state()["face_presented"] and fixture.state()["progress_percent"] == 100
                    assert fixture.features()["test_fixture"]["brain"] == 0
                    checks.append("English checkpoint boot keeps background/main/iframe fixed; approved expression-only entrance precedes cache-only greeting, non-art fixture explicitly skips")
                    page.locator("#face").focus()
                    page.keyboard.down("Enter"); page.keyboard.down("Enter"); page.keyboard.up("Enter")
                    wait(lambda s:s["ptt"]["microphone_open"])
                    first=wait(lambda s:not s["conversation_busy"] and s["ptt"]["reason_code"]=="transcribed")
                    assert first["test_fixture"]["brain"] == first["test_fixture"]["mic_sources"] == 1
                    assert first["test_fixture"]["max_players"] == 1
                    assert first["wake_word"]["status"] == "MODEL_MISSING"
                    checks.append("GP8 preempts boot for exactly one synthetic PTT turn; missing real wake model opens no persistent microphone")
                    page.reload(); page.wait_for_function("()=>BMODesktop.state?.phase==='ready'&&BMOIntegration.state?.phase==='idle'")
                    assert page.evaluate("()=>window.__entrances") == 0
                    assert page.locator('#face').content_frame.locator('body').evaluate('()=>window.__entrances') == 0
                    assert fixture.state()["greeting_attempts"] == 1
                    checks.append("reload restores the same face/session without another entrance or greeting")
                    before_idle=fixture.features()["test_fixture"]
                    (Path(directory)/"presence-clock.txt").write_text("500")
                    page.wait_for_function("()=>BMOIntegration.state?.source==='cached_idle'&&BMOIntegration.state.playback==='started'")
                    page.locator("#face").focus(); page.keyboard.press("Enter")
                    wait(lambda s:s["ptt"]["microphone_open"])
                    after_idle=wait(lambda s:not s["conversation_busy"] and s["test_fixture"]["brain"]==2)
                    assert after_idle["test_fixture"]["max_players"] == after_idle["test_fixture"]["max_mics"] == 1
                    assert after_idle["test_fixture"]["initial_history"] == 0
                    assert before_idle["history_messages"] <= after_idle["test_fixture"]["history_messages"]
                    assert fixture.state()["character_life"]["presence"]["heard_in_15_minutes"] == 1
                    checks.append("idle cached clip uses a separate voice/cache; GP8 cancels it before one existing PTT turn; actual audible start consumes one quota slot")
                    page.evaluate("()=>BMODesktop.desktop('presence_mode','quiet')")
                    (Path(directory)/"presence-clock.txt").write_text("1200")
                    page.wait_for_function("()=>BMODesktop.state?.character_life?.presence?.mode==='quiet'")
                    assert fixture.state()["character_life"]["presence"]["enabled"] is False
                    checks.append("explicit quiet mode suppresses idle speech without changing conversation or OS sleep")
                    previous_plan = fixture.features()['character_life']['last_played_plan']
                    (Path(directory)/'split-onset').touch()
                    for question, emotion, delivery in (("우는 연기를 해봐", "crying", "theatrical_crying"),
                                                        ("장난스럽게 화내 봐", "angry", "theatrical_angry")):
                        previous_turn = fixture.features()['turn_diagnostics']['turn_id']
                        page.evaluate("q=>BMODesktop.control('question',q)", question)
                        # Session state is worker-owned; last_played_plan is an
                        # owner-processed diagnostic. Capture the new turn, then
                        # wait on its actual processed-start marker, not on the
                        # expected delivery (which must remain an assertion).
                        current = wait(lambda s:s['turn_diagnostics']['turn_id'] != previous_turn)
                        turn = current['turn_diagnostics']['turn_id']
                        played = wait(lambda s:_current_player_start_processed(s, turn))
                        plan = played["character_life"]["last_played_plan"]
                        onset = played['system_diagnostics']['arms']['conversation']
                        evidence = dict(phase=played['phase'], emotion=played['emotion'],
                            turn_id=onset['turn_id'], stage=onset['stage'],
                            player_start_seen=onset['player_start_seen'],
                            player_start_fresh=onset['player_start_fresh'],
                            delivery_id=plan['delivery_id'], explicit_acting=plan['explicit_acting'])
                        assert onset['player_start_fresh'], evidence
                        assert played['phase'] == 'speaking' and played['emotion'] == emotion, evidence
                        assert plan["delivery_id"] == delivery and plan["explicit_acting"], evidence
                        page.wait_for_function("e=>BMOIntegration.state?.emotion===e&&document.querySelector('#face').contentWindow.BMOFace.getState().selectedEmotion===e", arg=emotion)
                        wait(lambda s:not s["conversation_busy"])
                        assert fixture.features()["emotion"] == emotion
                    transient = json.loads((Path(directory)/'onset-interleaving.json').read_text())
                    assert transient['phase'] == 'speaking' and transient['emotion'] == 'crying'
                    assert transient['character_life']['last_played_plan'] == previous_plan
                    pending_turn = transient['character_life']['expression_trace']['turn_id']
                    assert not _current_player_start_processed(transient, pending_turn)
                    assert previous_plan['delivery_id'] != 'theatrical_crying'
                    checks.append("forced player-start after Host event drain proves speaking/face alone precedes historical plan publication; exact current-turn processed-start fences the unchanged delivery assertion")
                    checks.append("explicit crying/angry acting traverses real Host, director, voice, session and unchanged face API")
                    audit = fixture.features()["test_fixture"]
                    page.evaluate("()=>BMODesktop.control('repeat')")
                    wait(lambda s:s["conversation_busy"]); wait(lambda s:not s["conversation_busy"])
                    repeated = fixture.features()["test_fixture"]
                    assert (audit["brain"], audit["synthesis"]) == (repeated["brain"], repeated["synthesis"])
                    assert fixture.features()["emotion"] == "angry"
                    checks.append("repeat retains expression with no provider or gesture rerun")
                    page.wait_for_function("()=>BMODesktop.state?.phase==='ready'&&BMODesktop.features?.ptt?.enabled")
                    page.locator("#face").focus(); page.keyboard.press("Enter")
                    listening = wait(lambda s:s["ptt"]["microphone_open"])
                    assert listening["emotion"] == "angry"
                    wait(lambda s:not s["conversation_busy"] and s["ptt"]["reason_code"] == "transcribed")
                    diagnosis = fixture.features()["turn_diagnostics"]
                    assert diagnosis["terminal"] == "ok" and not diagnosis["contains_transcript"]
                    assert diagnosis["timings"]["host_to_first_frame_ms"]["status"] == "MEASURED"
                    assert diagnosis["timings"]["acoustic_first_sound_ms"]["status"] == "UNMEASURED"
                    assert diagnosis["timings"]["tts_to_first_byte_ms"]["status"] == "UNMEASURED"
                    assert fixture.features()["test_fixture"]["max_mics"] == 1
                    checks.append("PTT preserves prior emotion while listening; synthetic host/PCM timings are distinct from unmeasured Fish/acoustics")
                    # Run after the microphone turns so errors cannot be masked by
                    # a fresh session, or by a previous question's receipt.
                    page.wait_for_function("()=>BMODesktop.state?.phase==='ready'&&!BMODesktop.features?.conversation_busy")
                    typed_baseline = fixture.features()['test_fixture']
                    field = page.locator('#lab-question')
                    send = page.locator('#lab-send')
                    panel = page.locator('#conversation-dialog')
                    page.locator('#face').focus()
                    page.keyboard.press('Escape')
                    page.locator('#conversation-menu').click()
                    field.fill('Do not send')
                    field.press('Escape')
                    panel.wait_for(state='hidden')
                    page.keyboard.press('Escape')
                    page.locator('#conversation-menu').click()
                    assert field.input_value() == ''
                    prompt = '한국어 입력 테스트 ' + '가' * 444 + ' 마지막 조건까지'
                    field.fill(prompt)
                    field.dispatch_event('keydown', dict(key='Enter', isComposing=True, bubbles=True))
                    assert panel.is_visible() and send.is_enabled()
                    send.evaluate("el => el.addEventListener('click',()=>queueMicrotask(()=>el.click()),{once:true})")
                    send.click()
                    panel.wait_for(state='hidden')
                    finished = wait(lambda s: s['test_fixture']['brain'] > typed_baseline['brain'] and not s['conversation_busy'])
                    after = finished['test_fixture']
                    assert after['brain'] == typed_baseline['brain'] + 1
                    assert (after['mic_sources'], after['stt']) == (typed_baseline['mic_sources'], typed_baseline['stt'])
                    assert finished['character_life']['expression_trace']['input_kind'] == 'text'
                    assert finished['turn_diagnostics']['terminal'] == 'ok'
                    assert '한국어 입력 테스트' not in json.dumps(finished, ensure_ascii=False)
                    checks.append('typed follow-up uses a single text turn without capture, STT or public input text')
                    assert page.evaluate("()=>window.__audioCalls") == 0
                    code, counts, error = fixture.finish()
                    assert code == 0 and counts["forbidden"] == 0, error
                    assert counts["players"] == counts["reaped"] and counts["max_players"] == 1
                    checks.append("no real devices/credentials/providers/browser audio; owned children reaped")
                finally: browser.close()
        finally: fixture.close()
    assert hashlib.sha256(face.read_bytes()).hexdigest() == before
    return {"status": "PASS", "checks": checks, "screen_profile": profile,
            "screen_sha256": before, "physical_latency": "UNMEASURED", "listening_approval": "NOT_RUN"}


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--profile", choices=("ci-synthetic", *SCREEN_PROFILES), default="ci-synthetic")
    p.add_argument("--chromium", nargs="?", const=None, default="/usr/bin/chromium")
    args = p.parse_args()
    print(json.dumps(run(args.profile, args.chromium), ensure_ascii=False, indent=2))
