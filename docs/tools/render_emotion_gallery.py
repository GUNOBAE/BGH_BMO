#!/usr/bin/env python3
"""Render the approved, privately supplied R10 into documentation images.

No artwork is copied into this repository. The original face/renderer bytes
must match their pins. All input is synthetic, silent visual demonstration;
this is not a Raspberry Pi, microphone, speaker or model acceptance test.

Requires Pillow and Playwright, plus an existing Chromium executable.

The approved private HTML must be supplied separately; it is not in this repo.
Run from the repository root, using paths on your own machine:

    python3 docs/tools/render_emotion_gallery.py \
        --face /path/to/private/BMO_Screen_v13_2_7inch_preview_v10.html \
        --candidate-root /path/to/BGH_BMO-at-58258fb \
        --chromium /path/to/chromium

The output defaults to docs/images/emotions. See that directory's README.md
for capture conditions, source pins, and the limits of these silent examples.
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont
from playwright.sync_api import sync_playwright


FACE_SHA = "8c3ef98ba0e0645213c95295a24d7353fc2865b5ad9bc85390360c4ec9b78c82"
SOURCE_REF = "58258fb9c150ddba73513580ef4217da18850bca"
SCRIPT_PINS = {
    "bmo_singing_a02.js": "60f1322ffcea355c02388840f9ba8dfd452804f49d61a7b72c4408e3aea98244",
    "bmo_music_analysis.js": "1657016adfe242f0e062fd1b6b1fc25a1b7d9910aa0f6bb0b3409869a608f674",
    "bmo_singing_plan.js": "1eab651edb04655842bb8548b5c265a5f3afec00666cb7973fd76aa3256033f1",
}
EMOTIONS = (
    ("neutral", "기본", "Neutral"),
    ("happy", "기쁨", "Happy"),
    ("sad", "슬픔", "Sad"),
    ("surprised", "놀람", "Surprised"),
    ("angry", "화남", "Angry"),
    ("crying", "울음", "Crying"),
)
SIZE = (800, 480)
FPS = 12


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def inspect_face(page, options, external_mouth=None):
    """Only public original APIs; no path, transform or palette rewriting."""
    value = page.evaluate(
        """({options,mouth})=>{
          if(window.__gallerySinging){window.__gallerySinging.dispose();window.__gallerySinging=null;}
          const f=BMOFace;
          f.inspect(options);
          if(mouth){f.setSpeaking(true);f.setMouth(mouth,.25);}
          return f.getState();
        }""",
        {"options": options, "mouth": external_mouth},
    )
    assert value["selectedEmotion"] == value["emotion"] == options["emotion"]
    assert not value["audioPlaying"] and not value["hasAudio"]
    return value


def raw_frame(page):
    # Locator screenshots include visually overlapping siblings, so the kiosk
    # exit button alone is hidden in this temporary page. The SVG is untouched.
    blob = page.locator("svg#face").screenshot(animations="disabled")
    frame = Image.open(io.BytesIO(blob)).convert("RGB")
    assert frame.size == SIZE
    return frame


def png_record(page, output, name, options, external_mouth=None):
    observed = inspect_face(page, options, external_mouth)
    raw_frame(page).save(output / name, optimize=True)
    return {
        "file": name,
        "kind": "original_face_png",
        "input": {"inspect": options, "external_mouth": external_mouth},
        "observed": observed,
    }


def gif_save(frames, path):
    # Quantize only after capturing the actual SVG; no face shapes are edited.
    # One shared palette avoids flicker between GIF frames.
    sample = Image.new("RGB", (SIZE[0], SIZE[1] * min(12, len(frames))))
    chosen = [frames[round(i * (len(frames) - 1) / 11)] for i in range(12)]
    for i, frame in enumerate(chosen):
        sample.paste(frame, (0, i * SIZE[1]))
    palette = sample.quantize(colors=128, method=Image.Quantize.MEDIANCUT)
    indexed = [frame.quantize(palette=palette, dither=Image.Dither.NONE) for frame in frames]
    durations = [(round((i + 1) * 100 / FPS) - round(i * 100 / FPS)) * 10
                 for i in range(len(frames))]
    indexed[0].save(path, save_all=True, append_images=indexed[1:], duration=durations,
                    loop=0, optimize=True, disposal=1)


def font(size, bold=False):
    path = "/usr/share/fonts/opentype/noto/NotoSansCJK-" + ("Bold" if bold else "Regular") + ".ttc"
    if Path(path).is_file():
        return ImageFont.truetype(path, size, index=0)
    return ImageFont.truetype("DejaVuSans.ttf", size)


def overview(output):
    canvas = Image.new("RGB", (1280, 690), "#f6faf6")
    draw = ImageDraw.Draw(canvas)
    draw.text((24, 14), "BMO · 여섯 가지 감정", font=font(29, True), fill="#0b1710")
    draw.text((24, 56), "승인된 R10 얼굴의 실제 렌더 · 무음 시각 예시", font=font(17), fill="#536457")
    for i, (name, label, english) in enumerate(EMOTIONS):
        x, y = 24 + (i % 3) * 416, 98 + (i // 3) * 288
        original = Image.open(output / (name + ".png")).convert("RGB")
        canvas.paste(original.resize((400, 240), Image.Resampling.LANCZOS), (x, y))
        draw.text((x, y + 245), f"{label} · {english}", font=font(19, True), fill="#172c1e")
    canvas.save(output / "emotions-overview.png", optimize=True)


SYNTHETIC_PROFILE = """()=>{
  // A deterministic, locally generated silent control signal. No audio file,
  // audio player or speaker is opened; these arrays only exercise the planner.
  const n=500, rms=[], low=[], high=[];
  for(let i=0;i<n;i++){
    const t=i*.02, phrase=t%2.8, pulse=(t*2.15)%1;
    const gate=phrase<2.35?1:0;
    const envelope=gate*(.08+.28*Math.pow(Math.sin(Math.PI*pulse),2)
      +.12*Math.pow(Math.sin(t*2.4),2));
    rms.push(envelope);low.push(envelope*.7);high.push(envelope*.42);
  }
  window.__galleryProfile=BMOMusicAnalysis.fromEnvelopes(rms,low,high);
  window.__galleryPlans={
    joyful:BMOSingingPlan.compile(__galleryProfile,{mood:'joyful'}),
    gentle:BMOSingingPlan.compile(__galleryProfile,{mood:'gentle'})
  };
  return {analyzer:BMOMusicAnalysis.version,planner:BMOSingingPlan.version,
    renderer:BMOSingingR10A02.version,
    summaries:{joyful:__galleryPlans.joyful.summary,gentle:__galleryPlans.gentle.summary}};
}"""


def singing_start(page, mood):
    page.evaluate(
        """mood=>{
          window.__gallerySinging?.dispose();
          BMOFace.inspect({emotion:'neutral',activity:'idle',time:0,blink:'open'});
          window.__gallerySinging=BMOSingingR10A02.attach(document,{mood,notes:true,acting:true});
          __gallerySinging.start();
        }""", mood,
    )


def singing_at(page, mood, time):
    return page.evaluate(
        """({mood,time})=>{
          const features=BMOMusicAnalysis.at(__galleryProfile,time);
          const plan=BMOSingingPlan.at(__galleryPlans[mood],time);
          return __gallerySinging.update({time,...features,...plan,paused:false,visible:true});
        }""", {"mood": mood, "time": time},
    )


def run(args):
    face = args.face.resolve(strict=True)
    reference = args.candidate_root.resolve(strict=True)
    scripts = reference / "software/bmo_ai/desktop_web"
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    assert digest(face) == FACE_SHA, "The private face is not the approved R10 pin."
    for name, pin in SCRIPT_PINS.items():
        assert digest(scripts / name) == pin, f"Singing source pin mismatch: {name}"

    manifest = {
        "schema": "bmo.emotion-gallery.v1",
        "source": {"filename": face.name, "sha256": FACE_SHA, "copied_to_repository": False},
        "code_reference": {"repository": "GUNOBAE/BGH_BMO", "commit": SOURCE_REF,
                           "singing_script_sha256": SCRIPT_PINS},
        "capture": {"selector": "svg#face", "size_pixels": list(SIZE), "device_scale_factor": 1,
                    "background": "original R10 #CBFAD3", "temporary_hidden_ui": ["#exit"],
                    "face_paths_transforms_and_palette_edited": False},
        "input": {"kind": "synthetic_silent_visual_examples", "paid_api_calls": 0,
                  "device_calls": 0, "external_audio_files": 0, "audio_playback": False},
        "limits": ["Documentation visuals, not Pi LCD or acoustic acceptance.",
                   "GIF timing and synthetic input are examples, not a recorded dialogue or song.",
                   "Singing follows whole-mix energy events; it is not phoneme or lyric recognition."],
        "items": [],
    }
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=str(args.chromium), headless=True,
            args=["--no-sandbox", "--mute-audio", "--disable-gpu", "--disable-dev-shm-usage",
                  "--disable-background-networking", "--disable-component-update", "--disable-sync"])
        try:
            page = browser.new_page(viewport={"width": SIZE[0], "height": SIZE[1]}, device_scale_factor=1)
            page.route("**/*", lambda route: route.continue_()
                if route.request.url.startswith("file:") else route.abort())
            page.add_init_script("""window.__audioPlayCalls=0;
              HTMLMediaElement.prototype.play=function(){window.__audioPlayCalls++;throw Error('Audio disabled for gallery');};""")
            page.goto(face.as_uri() + "?kiosk=1", wait_until="load")
            page.wait_for_function("BMOFace?.getState().artworkRevision==='review-r10'")
            page.evaluate("document.getElementById('exit').style.visibility='hidden'")
            manifest["renderer"] = {"engine": "Chromium", "version": browser.version,
                                    "native_viewport": page.evaluate("BMOScalePreview.getState()")}

            for emotion, _, _ in EMOTIONS:
                manifest["items"].append(png_record(page, output, emotion + ".png",
                    {"emotion": emotion, "activity": "idle", "time": 2, "blink": "open", "tears": True}))

            for name, emotion, activity, moment, eye in (
                ("listening", "happy", "listening", 1.22, [0, 0]),
                ("thinking", "happy", "thinking", 2.0, [-.16, -.08]),
                ("crying-listening", "crying", "listening", 1.22, [0, 0]),
                ("crying-thinking", "crying", "thinking", 2.0, [-.16, -.08]),
            ):
                manifest["items"].append(png_record(page, output, name + ".png",
                    {"emotion": emotion, "activity": activity, "time": moment,
                     "activityStart": 0, "cryStart": 0, "blink": "open", "eyeOnly": eye, "tears": True}))
            manifest["items"].append(png_record(page, output, "speaking.png",
                {"emotion": "happy", "activity": "idle", "time": 2, "blink": "open"}, external_mouth="open"))

            # R10 deliberately has no standalone surprise entry timer: the
            # original embedded demonstration cues drive the coupled mouth/eyes.
            frames, states = [], []
            for i in range(4 * FPS):
                t = i / FPS
                state = inspect_face(page, {"emotion": "surprised", "activity": "idle",
                    "time": t, "talk": True, "talkStart": 0, "blink": "open"})
                frames.append(raw_frame(page)); states.append(state)
            gif_save(frames, output / "surprise.gif")
            manifest["items"].append({"file": "surprise.gif", "kind": "original_demo_cues_gif",
                "fps": FPS, "duration_seconds": 4, "input": "R10 embedded silent demo mouth cues",
                "observed_mouths": sorted({s["mouth"] for s in states}),
                "observed_eye_scales": sorted({s["eyeScale"] for s in states})})

            frames, states = [], []
            for i in range(6 * FPS):
                t = i / FPS
                activity = "idle" if t < .5 or t >= 5.7 else "listening" if t < 2.7 else "thinking" if t < 4.2 else "idle"
                options = {"emotion": "crying", "activity": activity, "time": t,
                    "activityStart": .5 if activity == "listening" else 2.7 if activity == "thinking" else 0,
                    "cryStart": 0, "blink": "open", "tears": True}
                if activity == "thinking": options["eyeOnly"] = [-.16, -.08]
                if 4.2 <= t < 5.7: options.update(talk=True, talkStart=4.2)
                state = inspect_face(page, options)
                frames.append(raw_frame(page)); states.append(state)
            gif_save(frames, output / "crying-cycle.gif")
            manifest["items"].append({"file": "crying-cycle.gif", "kind": "original_activity_examples_gif",
                "fps": FPS, "duration_seconds": 6,
                "input": "Synthetic idle/listening/thinking/speaking/idle schedule; continuous original tear time",
                "observed_emotions": sorted({s["emotion"] for s in states}),
                "observed_max_tears": max(s["tearCount"] for s in states)})

            for name in ("bmo_music_analysis.js", "bmo_singing_plan.js", "bmo_singing_a02.js"):
                page.add_script_tag(content=(scripts / name).read_text())
            manifest["singing_pipeline"] = page.evaluate(SYNTHETIC_PROFILE)
            for mood in ("joyful", "gentle"):
                singing_start(page, mood)
                # Choose a non-closed event with a visible original note, if
                # available, directly from the supplied planner's own events.
                capture_time = page.evaluate("""mood=>{
                  const plan=__galleryPlans[mood];
                  for(let t=.3;t<7;t+=.02){const p=BMOSingingPlan.at(plan,t);
                    if(p.mouth!=='closed'&&p.noteEvents.some(n=>t-n.birth>.25&&t-n.birth<.8))return t;}
                  return 1.1;
                }""", mood)
                observed = singing_at(page, mood, capture_time)
                raw_frame(page).save(output / (mood + ".png"), optimize=True)
                manifest["items"].append({"file": mood + ".png", "kind": "supplied_singing_renderer_png",
                    "input": {"mood": mood, "synthetic_profile_time": capture_time}, "observed": observed})
                singing_start(page, mood)
                frames, states = [], []
                for i in range(4 * FPS):
                    state = singing_at(page, mood, i / FPS)
                    frames.append(raw_frame(page)); states.append(state)
                gif_save(frames, output / (mood + ".gif"))
                manifest["items"].append({"file": mood + ".gif", "kind": "supplied_singing_pipeline_gif",
                    "fps": FPS, "duration_seconds": 4, "input": "Synthetic envelopes through original analyzer/planner/renderer",
                    "observed_mouths": sorted({s["mouth"] for s in states}),
                    "observed_max_notes": max(s["noteCount"] for s in states)})
            assert page.evaluate("window.__audioPlayCalls") == 0
            manifest["checks"] = {"audio_play_calls": 0, "private_face_sha256_after": digest(face)}
        finally:
            browser.close()

    overview(output)
    manifest["items"].append({"file": "emotions-overview.png", "kind": "labeled_contact_sheet",
        "input": "Six original 800x480 PNGs, uniformly resized to 400x240, with labels outside each face"})
    for item in manifest["items"]:
        path = output / item["file"]
        with Image.open(path) as im:
            item.update(size_pixels=list(im.size), frames=getattr(im, "n_frames", 1))
        item.update(sha256=digest(path), bytes=path.stat().st_size)
    assert digest(face) == FACE_SHA
    (output / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps({"status": "rendered", "images": len(manifest["items"]),
                      "output": str(output), "bytes": sum(i["bytes"] for i in manifest["items"])}, ensure_ascii=False))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--face", type=Path, required=True)
    parser.add_argument("--candidate-root", type=Path, required=True)
    parser.add_argument("--chromium", type=Path, required=True)
    parser.add_argument("--output", type=Path, default=Path(__file__).resolve().parents[1] / "images/emotions")
    run(parser.parse_args())
