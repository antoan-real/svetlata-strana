"""Baut ein Hochkant-Video (1080×1920) für „Светлата страна“:
oben Clips, Zahlen-Karten und Schlagzeile, Mitte Untertitel Wort für Wort,
unten die sprechende Sonne „Слънчо“ mit der Stimme aus voice.wav.

Aufruf: python3 render_video.py <video-ordner> <fontsource-ordner>
Der Ordner enthält video.json, voice.wav und clips/<id>.mp4.
Ergebnis: <video-ordner>/out/video.mp4
"""
import asyncio, html, json, math, pathlib, re, subprocess, sys
import cv2
import numpy as np
from playwright.async_api import async_playwright

NAVY, SUN, CREAM, GREY = "#1B2440", "#F5B400", "#FFF6E5", "#8A93AD"
W, H, FPS = 1080, 1920, 25
CLIP_H = 1080              # Höhe des Clip-Bereichs oben
SUN_CY = 1590              # Mitte der Sonne
CAP_Y = 1135               # obere Kante der Untertitel
TAIL = 1.0                 # Sekunden nach dem letzten Wort

e = html.escape


# ---------- Слънчо ----------
def eye(cx, cy, r, closed):
    if closed:
        return (f'<path d="M{cx-r} {cy+4} Q{cx} {cy+r*0.7} {cx+r} {cy+4}" fill="none" '
                f'stroke="{NAVY}" stroke-width="10" stroke-linecap="round"/>')
    return (f'<ellipse cx="{cx}" cy="{cy}" rx="{r}" ry="{r*1.15}" fill="#fff"/>'
            f'<circle cx="{cx+r*0.1}" cy="{cy+r*0.15}" r="{r*0.62}" fill="{NAVY}"/>'
            f'<circle cx="{cx+r*0.32}" cy="{cy-r*0.12}" r="{r*0.22}" fill="#fff"/>')


def mouth(cx, cy, w, amount):
    lip = "#7A2E2E"
    if amount <= 0:
        return (f'<path d="M{cx-w/2} {cy} Q{cx} {cy+w*0.45} {cx+w/2} {cy}" fill="none" '
                f'stroke="{lip}" stroke-width="{w*0.12}" stroke-linecap="round"/>')
    h = w * 0.62 * amount
    return (f'<path d="M{cx-w/2} {cy} Q{cx} {cy-w*0.08} {cx+w/2} {cy} Q{cx+w*0.42} {cy+h} {cx} {cy+h} '
            f'Q{cx-w*0.42} {cy+h} {cx-w/2} {cy} Z" fill="{lip}"/>'
            + (f'<ellipse cx="{cx}" cy="{cy+h*0.72}" rx="{w*0.24}" ry="{h*0.2}" fill="#E8756A"/>' if amount > 0.6 else ""))


def sun_svg(amount, blink, size=520):
    rays = "".join(
        f'<path d="M300 36 L322 96 L278 96 Z" fill="{SUN}" transform="rotate({a} 300 300)" '
        f'stroke="{SUN}" stroke-width="14" stroke-linejoin="round"/>' for a in range(0, 360, 30))
    return f'''<svg viewBox="0 0 600 600" width="{size}" height="{size}">{rays}
<circle cx="300" cy="300" r="190" fill="{SUN}"/><circle cx="300" cy="300" r="190" fill="none" stroke="#E0A100" stroke-width="8"/>
{eye(238, 272, 34, blink)}{eye(362, 272, 34, blink)}
<path d="M205 222 Q238 204 268 220" stroke="{NAVY}" stroke-width="9" fill="none" stroke-linecap="round"/>
<path d="M332 220 Q362 204 395 222" stroke="{NAVY}" stroke-width="9" fill="none" stroke-linecap="round"/>
<ellipse cx="196" cy="342" rx="30" ry="18" fill="#FF8A5B" opacity=".55"/><ellipse cx="404" cy="342" rx="30" ry="18" fill="#FF8A5B" opacity=".55"/>
{mouth(300, 352, 96, amount)}</svg>'''


def small_sun(size, horizon="#fff"):
    return (f'<svg width="{size}" height="{size}" viewBox="0 0 64 64"><path d="M14 42 A18 18 0 0 1 50 42 Z" fill="{SUN}"/>'
            f'<line x1="32" y1="10" x2="32" y2="18" stroke="{SUN}" stroke-width="4" stroke-linecap="round"/>'
            f'<line x1="12" y1="20" x2="17" y2="25" stroke="{SUN}" stroke-width="4" stroke-linecap="round"/>'
            f'<line x1="52" y1="20" x2="47" y2="25" stroke="{SUN}" stroke-width="4" stroke-linecap="round"/>'
            f'<line x1="6" y1="46" x2="58" y2="46" stroke="{horizon}" stroke-width="4" stroke-linecap="round"/></svg>')


FLAG = ('<div style="width:{s}px;height:{s}px;border-radius:999px;overflow:hidden;border:5px solid #fff;'
        'display:flex;flex-direction:column;box-shadow:0 6px 18px rgba(0,0,0,.35)">'
        '<div style="flex:1;background:#fff"></div><div style="flex:1;background:#00966E"></div>'
        '<div style="flex:1;background:#D62612"></div></div>')


# ---------- Zeitachse ----------
def syllables(word):
    if re.search(r"\d", word):          # Jahreszahlen werden lang gesprochen
        return 3 * len(re.sub(r"\D", "", word))
    return max(1, len(re.findall(r"[аъоуеиюяэыАЪОУЕИЮЯ]", word)))


def speech_segments(wav):
    out = subprocess.run(["ffmpeg", "-nostdin", "-i", str(wav), "-af", "silencedetect=noise=-35dB:d=0.25", "-f", "null", "-"],
                         capture_output=True, text=True).stderr
    dur = float(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(wav)],
                               capture_output=True, text=True).stdout)
    starts = [float(x) for x in re.findall(r"silence_start: ([\d.]+)", out)]
    ends = [float(x) for x in re.findall(r"silence_end: ([\d.]+)", out)]
    segs, cur = [], 0.0
    for s, en in zip(starts, ends + [dur]):
        if s - cur > 0.15:
            segs.append((cur, s))
        cur = en
    if dur - cur > 0.15:
        segs.append((cur, dur))
    return segs, dur


def word_timeline(phrases, segs, dur):
    if len(segs) != len(phrases):       # Notlösung: alles gleichmäßig verteilen
        print(f"Hinweis: {len(segs)} Sprechabschnitte, {len(phrases)} Sätze – verteile gleichmäßig")
        segs = [(0, dur)]
        phrases = [" ".join(phrases)]
    words = []
    for (a, b), ph in zip(segs, phrases):
        ws = ph.split()
        weights = [syllables(w) + 0.6 for w in ws]
        tot, t = sum(weights), a
        for w, wt in zip(ws, weights):
            d = (b - a) * wt / tot
            words.append({"w": w, "a": t, "b": t + d})
            t += d
    return words


def chunks(words, max_words=3, max_chars=20):
    out, cur = [], []
    for w in words:
        if cur and (len(cur) >= max_words or sum(len(x["w"]) for x in cur) + len(w["w"]) > max_chars):
            out.append(cur); cur = []
        cur.append(w)
        if re.search(r"[.?!,–]$", w["w"]) or w["w"] == "–":
            out.append(cur); cur = []
    if cur:
        out.append(cur)
    return out


def mouth_track(wav, n_frames):
    raw = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-i", str(wav), "-ac", "1", "-ar", "16000", "-f", "s16le", "-"],
                         capture_output=True).stdout
    a = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768
    hop = 16000 // FPS
    rms = np.array([np.sqrt(np.mean(a[i*hop:(i+1)*hop] ** 2)) if i*hop < len(a) else 0 for i in range(n_frames)])
    ref = np.percentile(rms[rms > 0], 90) if np.any(rms > 0) else 1
    lvl = np.clip((rms / ref - 0.12) / 0.6, 0, 1)
    states = np.where(lvl > 0.55, 2, np.where(lvl > 0.18, 1, 0))
    for i in range(1, n_frames - 1):     # Einzelbild-Zappeln glätten
        if states[i-1] == states[i+1] != states[i]:
            states[i] = states[i-1]
    return states


# ---------- Grafiken mit dem Browser ----------
async def render_overlays(items, fonts):
    """items: name -> html. Liefert name -> (BGRA-Bild, x, y)."""
    fu = fonts.as_uri()
    head = "".join(f'<link rel="stylesheet" href="{fu}/{f}/{w}.css">' for f, ws in (("unbounded", (600, 700)), ("manrope", (600, 700, 800))) for w in ws)
    res = {}
    async with async_playwright() as pw:
        b = await pw.chromium.launch(args=["--allow-file-access-from-files"])
        pg = await b.new_page(viewport={"width": W, "height": H})
        tmp = pathlib.Path("/tmp/svetlata_overlay.html")
        for name, body in items.items():
            tmp.write_text(f'<!doctype html><html lang="bg"><head><meta charset="utf-8">{head}'
                           f'<style>html,body{{margin:0;background:transparent}}</style></head><body>'
                           f'<div id="o" style="position:absolute;left:0;top:0;width:{W}px">{body}</div></body></html>', encoding="utf-8")
            await pg.goto(tmp.as_uri()); await pg.evaluate("document.fonts.ready")
            el = pg.locator("#o > *").first
            box = await el.bounding_box()
            png = await el.screenshot(omit_background=True)
            img = cv2.imdecode(np.frombuffer(png, np.uint8), cv2.IMREAD_UNCHANGED)
            if img.shape[2] == 3:              # ganz deckende Grafik ohne Alphakanal
                img = cv2.cvtColor(img, cv2.COLOR_BGR2BGRA)
            res[name] = (img, int(round(box["x"])), int(round(box["y"])))
        await b.close()
    return res


def blend(frame, img, x, y, alpha=1.0):
    h, w = img.shape[:2]
    x0, y0, x1, y1 = max(x, 0), max(y, 0), min(x + w, W), min(y + h, H)
    if x0 >= x1 or y0 >= y1:
        return
    sub = img[y0-y:y1-y, x0-x:x1-x]
    a = (sub[:, :, 3:4].astype(np.float32) / 255) * alpha
    roi = frame[y0:y1, x0:x1]
    roi[:] = (sub[:, :, :3] * a + roi * (1 - a)).astype(np.uint8)


def cover_clip(cap, t_local):
    n = int(cap.get(cv2.CAP_PROP_FRAME_COUNT)) or 1
    idx = int(t_local * FPS) % n
    if int(cap.get(cv2.CAP_PROP_POS_FRAMES)) != idx:
        cap.set(cv2.CAP_PROP_POS_FRAMES, idx)
    ok, f = cap.read()
    if not ok:
        return np.full((CLIP_H, W, 3), (64, 36, 27), np.uint8)
    return cv2.resize(f, (W, CLIP_H), interpolation=cv2.INTER_AREA)


async def main(vdir, fonts):
    vdir, fonts = pathlib.Path(vdir).resolve(), pathlib.Path(fonts).resolve()
    cfg = json.loads((vdir / "video.json").read_text(encoding="utf-8"))
    wav = vdir / "voice.wav"
    segs, dur = speech_segments(wav)
    words = word_timeline(cfg["phrases"], segs, dur)
    groups = chunks(words)
    total = dur + TAIL
    n_frames = int(total * FPS)
    mouths = mouth_track(wav, n_frames)

    # Overlays bauen
    items = {}
    for m in (0, 1, 2):
        for bl in (False, True):
            items[f"sun_{m}_{int(bl)}"] = f'<div style="position:absolute;left:{W//2-260}px;top:{SUN_CY-260}px">{sun_svg((0, .5, 1)[m], bl)}</div>'
    for gi, g in enumerate(groups):
        for wi in range(len(g)):
            spans = " ".join(f'<span style="color:{"#fff" if k == wi else GREY}">{e(x["w"].upper())}</span>' for k, x in enumerate(g))
            items[f"cap_{gi}_{wi}"] = (f'<div style="position:absolute;left:60px;top:{CAP_Y}px;width:{W-120}px;text-align:center;'
                                       f'font-family:Manrope;font-weight:800;font-size:60px;line-height:1.15;letter-spacing:.5px">{spans}</div>')
    hook = cfg["hook"]
    items["hook"] = (f'<div style="position:absolute;left:0;top:0;width:{W}px;background:#fff;padding:44px 56px 40px;box-sizing:border-box;'
                     f'text-align:center;box-shadow:0 8px 30px rgba(0,0,0,.25)">'
                     f'<div style="font-family:Manrope;font-weight:800;font-size:34px;color:#C9302C;letter-spacing:1px">{e(hook["kicker"])}</div>'
                     f'<div style="font-family:Unbounded;font-weight:700;font-size:68px;line-height:1.08;color:{NAVY};margin-top:10px">{e(hook["title"])}</div></div>')
    items["flag"] = f'<div style="position:absolute;left:48px;top:{CLIP_H-190}px">{FLAG.format(s=130)}</div>'
    items["credit"] = (f'<div style="position:absolute;right:28px;top:{CLIP_H-64}px;font-family:Manrope;font-weight:700;font-size:24px;'
                       f'color:#fff;background:rgba(27,36,64,.6);padding:6px 14px;border-radius:999px">{e(cfg.get("credit", "Видео: Pexels"))}</div>')
    items["brand"] = (f'<div style="position:absolute;left:0;top:{H-88}px;width:{W}px;display:flex;justify-content:center;align-items:center;gap:14px">'
                      f'{small_sun(46)}<span style="font-family:Unbounded;font-weight:700;font-size:28px;color:#fff">Светлата страна</span>'
                      f'<span style="font-family:Manrope;font-weight:700;font-size:26px;color:{SUN}">· Има и добро</span></div>')
    for ci, c in enumerate(cfg.get("cards", [])):
        flag = FLAG.format(s=110) if c.get("flag") else ""
        items[f"card_{ci}"] = (f'<div style="position:absolute;left:140px;top:{CLIP_H//2-230}px;width:{W-280}px;background:rgba(27,36,64,.94);'
                               f'border-radius:44px;padding:56px 40px;box-sizing:border-box;display:flex;flex-direction:column;align-items:center;gap:14px;'
                               f'box-shadow:0 20px 60px rgba(0,0,0,.4)">{flag}'
                               f'<div style="font-family:Unbounded;font-weight:700;font-size:{c.get("size", 170)}px;line-height:1;color:{SUN}">{e(c["big"])}</div>'
                               f'<div style="font-family:Manrope;font-weight:800;font-size:46px;color:#fff;text-align:center">{e(c["label"])}</div></div>')
    items["end"] = (f'<div style="position:absolute;left:0;top:0;width:{W}px;height:{CLIP_H}px;background:{NAVY};display:flex;flex-direction:column;'
                    f'align-items:center;justify-content:center;gap:26px">{small_sun(200)}'
                    f'<div style="font-family:Unbounded;font-weight:700;font-size:76px;color:#fff">Светлата страна</div>'
                    f'<div style="font-family:Unbounded;font-weight:600;font-size:52px;color:{SUN}">Има и добро.</div>'
                    f'<div style="margin-top:20px;background:{SUN};color:{NAVY};font-family:Manrope;font-weight:800;font-size:40px;'
                    f'padding:22px 50px;border-radius:999px">Последвай ни</div></div>')
    print(f"{len(items)} Grafiken rendern …")
    ov = await render_overlays(items, fonts)

    # Clips öffnen
    caps = {}
    for s in cfg["clips"]:
        p = vdir / "clips" / f'{s["clip"]}.mp4'
        if s["clip"] not in caps and p.exists():
            caps[s["clip"]] = cv2.VideoCapture(str(p))
    sched = sorted(cfg["clips"], key=lambda s: s["start"])

    out_dir = vdir / "out"; out_dir.mkdir(exist_ok=True)
    silent = out_dir / "_silent.mp4"
    ff = subprocess.Popen(["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "bgr24", "-s", f"{W}x{H}", "-r", str(FPS),
                           "-i", "-", "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p", str(silent)], stdin=subprocess.PIPE)
    base = np.zeros((H, W, 3), np.uint8); base[:] = (64, 36, 27)   # NAVY in BGR
    blink_every = 3.3
    for i in range(n_frames):
        t = i / FPS
        f = base.copy()
        # Clip
        cur = None
        for s in sched:
            if s["start"] <= t:
                cur = s
        if t >= cfg.get("end_at", total):
            blend(f, *ov["end"])
        elif cur and cur["clip"] in caps:
            f[:CLIP_H] = cover_clip(caps[cur["clip"]], t - cur["start"])
            blend(f, *ov["credit"])
        # Verlauf unten im Clip
        grad = np.linspace(0, 1, 160)[:, None, None]
        f[CLIP_H-160:CLIP_H] = (f[CLIP_H-160:CLIP_H] * (1 - grad) + np.array([64, 36, 27]) * grad).astype(np.uint8)
        # Schlagzeile + Flagge am Anfang
        if t < hook.get("until", 4.0):
            blend(f, *ov["hook"]); blend(f, *ov["flag"])
        # Karten
        for ci, c in enumerate(cfg.get("cards", [])):
            if c["from"] <= t < c["to"]:
                k = min(1, (t - c["from"]) / 0.18)
                blend(f, *ov[f"card_{ci}"], alpha=k)
        # Untertitel
        for gi, g in enumerate(groups):
            if g[0]["a"] - 0.05 <= t < (groups[gi+1][0]["a"] - 0.05 if gi + 1 < len(groups) else g[-1]["b"] + 0.4):
                wi = max([k for k, x in enumerate(g) if x["a"] <= t + 0.02] or [0])
                blend(f, *ov[f"cap_{gi}_{wi}"])
        # Слънчо
        m = int(mouths[i]) if i < len(mouths) else 0
        bl = (t % blink_every) < 0.12
        img, x, y = ov[f"sun_{m}_{int(bl)}"]
        bob = int(math.sin(t * 2.4) * 10)
        blend(f, img, x, y + bob)
        blend(f, *ov["brand"])
        ff.stdin.write(f.tobytes())
    ff.stdin.close(); ff.wait()
    final = out_dir / "video.mp4"
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", str(silent), "-i", str(wav), "-filter_complex",
                    f"[1:a]apad=pad_dur={TAIL}[a]", "-map", "0:v", "-map", "[a]", "-c:v", "copy", "-c:a", "aac", "-b:a", "160k",
                    "-shortest", str(final)], check=True)
    silent.unlink()
    print(f"Fertig: {final} ({total:.1f} s, {len(groups)} Untertitel-Blöcke)")


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1], sys.argv[2]))
