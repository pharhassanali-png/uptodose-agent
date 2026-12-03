#!/usr/bin/env python3
"""
يحوّل وصف الشرائح في post.yaml (المفتاح design) إلى صور JPEG بمقاس 1080×1350.
Renders the `design:` block of a post.yaml into 1080x1350 JPEG slides.

    python generator/render.py posts/2026-12-08-some-post        # one post
    python generator/render.py --all                              # every post with a design block

Each slide is a small HTML page (fonts embedded) screenshotted with Playwright/Chromium.
Text that does not fit is shrunk automatically; if it still overflows, rendering fails
with a clear error so nothing ugly reaches Telegram.
"""
import base64
import html
import os
import re
import sys
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent
FONTS = HERE / "fonts"
W, H = 1080, 1350
HANDLE = "@up.to.dose_rx"

NAVY, TEAL, OFF, SOFT, RED, AMBER = "#0B1F33", "#0D9488", "#F8FAFC", "#DBEAFE", "#DC2626", "#F59E0B"

# series → accent colour + default badge
SERIES = {
    "iraqi":    {"accent": AMBER,     "badge_ar": "توعية دوائية",       "badge_en": "Drug Awareness"},
    "myth":     {"accent": RED,       "badge_ar": "خرافة أو حقيقة؟",    "badge_en": "Myth or Fact?"},
    "msa":      {"accent": "#3B82F6", "badge_ar": "تثقيف صحي",          "badge_en": "Health Education"},
    "clinical": {"accent": TEAL,      "badge_ar": "صيدلة سريرية",       "badge_en": "Clinical Pharmacy"},
    "evidence": {"accent": "#8B5CF6", "badge_ar": "دليل علمي",          "badge_en": "Evidence Update"},
    "ddi":      {"accent": AMBER,     "badge_ar": "تداخل دوائي",        "badge_en": "Drug Interaction"},
    "case":     {"accent": RED,       "badge_ar": "حالة سريرية",        "badge_en": "Clinical Case"},
    "safety":   {"accent": RED,       "badge_ar": "سلامة الدواء",       "badge_en": "Medication Safety"},
}
LEVEL = {"red": RED, "orange": "#EA580C", "yellow": "#CA8A04", "green": TEAL, "blue": "#2563EB"}

# minimal line icons (24x24, stroke=currentColor)
ICONS = {
    "pill": '<path d="M10.5 20.5 3.5 13.5a5 5 0 0 1 7-7l7 7a5 5 0 0 1-7 7Z"/><path d="m8.5 8.5 7 7"/>',
    "warning": '<path d="M12 3 2 20h20L12 3Z"/><path d="M12 10v4"/><path d="M12 17h.01"/>',
    "check": '<circle cx="12" cy="12" r="9"/><path d="m8 12 3 3 5-6"/>',
    "cross": '<circle cx="12" cy="12" r="9"/><path d="m9 9 6 6M15 9l-6 6"/>',
    "info": '<circle cx="12" cy="12" r="9"/><path d="M12 11v6"/><path d="M12 7.5h.01"/>',
    "clock": '<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/>',
    "heart": '<path d="M12 20s-7-4.5-7-10a4 4 0 0 1 7-2.6A4 4 0 0 1 19 10c0 5.5-7 10-7 10Z"/>',
    "flask": '<path d="M9 3h6M10 3v6l-5 9a2 2 0 0 0 2 3h10a2 2 0 0 0 2-3l-5-9V3"/><path d="M7 15h10"/>',
    "child": '<circle cx="12" cy="5" r="2.5"/><path d="M12 8v7M8 11h8M10 21l2-6 2 6"/>',
    "elderly": '<circle cx="11" cy="4.5" r="2.5"/><path d="M11 7v6l-3 8M11 13l3 3v5M17 12v9M11 9l4 2"/>',
    "pregnancy": '<circle cx="11" cy="4.5" r="2.5"/><path d="M10 7c-2 2-2 6 0 8M10 15v6M13 21v-5"/><path d="M11 9c3 0 5 2 5 4s-2 3-5 3"/>',
    "kidney": '<path d="M8 4c-3 0-5 3-5 8s2 8 5 8 4-3 3-6 2-3 2-5-1-5-5-5Z"/><path d="M13 12h4a3 3 0 0 0 3-3"/>',
    "liver": '<path d="M3 9c0-3 3-4 7-4h7c2 0 4 1 4 3 0 5-6 11-11 11-3 0-4-2-4-4 0-2-3-3-3-6Z"/>',
    "heartbeat": '<path d="M3 12h4l2-5 4 10 2-5h6"/>',
    "drop": '<path d="M12 3s6 7 6 11a6 6 0 0 1-12 0c0-4 6-11 6-11Z"/>',
    "food": '<path d="M7 3v8M5 3v5a2 2 0 0 0 4 0V3M7 11v10M16 3c-2 0-3 3-3 6s1 4 3 4v8"/>',
    "bacteria": '<rect x="6" y="8" width="12" height="8" rx="4"/><path d="M6 12H3M21 12h-3M9 8V5M15 8V5M9 16v3M15 16v3"/>',
    "book": '<path d="M4 5a2 2 0 0 1 2-2h13v16H6a2 2 0 0 0-2 2V5Z"/><path d="M4 19a2 2 0 0 1 2-2h13"/>',
    "stethoscope": '<path d="M6 3v6a4 4 0 0 0 8 0V3"/><path d="M10 13v3a5 5 0 0 0 10 0v-2"/><circle cx="20" cy="12" r="2"/>',
    "question": '<circle cx="12" cy="12" r="9"/><path d="M9.5 9a2.5 2.5 0 1 1 3.5 2.3c-.7.3-1 .9-1 1.7"/><path d="M12 17h.01"/>',
    "syringe": '<path d="m18 2 4 4M17 7l3-3M19 9 9 19l-4 1 1-4L16 6l3 3ZM12 10l2 2M9 13l2 2"/>',
    "thermometer": '<path d="M14 14.8V4a2 2 0 0 0-4 0v10.8a4 4 0 1 0 4 0Z"/><path d="M12 9v7"/>',
    "shield": '<path d="M12 3 4 6v6c0 5 3.5 8 8 9 4.5-1 8-4 8-9V6l-8-3Z"/><path d="m9 12 2 2 4-4"/>',
    "sun": '<circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M2 12h2M20 12h2M5 5l1.5 1.5M17.5 17.5 19 19M5 19l1.5-1.5M17.5 6.5 19 5"/>',
}


def icon(name, color, size=44):
    path = ICONS.get(name or "", ICONS["info"])
    return (f'<svg class="ic" width="{size}" height="{size}" viewBox="0 0 24 24" fill="none" '
            f'stroke="{color}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">{path}</svg>')


def fmt(text):
    """escape + **bold** + line breaks"""
    t = html.escape(str(text or "").strip())
    t = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", t)
    return t.replace("\n", "<br>")


def font_face():
    def b64(name):
        return base64.b64encode((FONTS / name).read_bytes()).decode()
    return (f"@font-face{{font-family:Cairo;src:url(data:font/ttf;base64,{b64('Cairo.ttf')}) format('truetype');font-weight:200 1000;}}"
            f"@font-face{{font-family:Inter;src:url(data:font/ttf;base64,{b64('Inter.ttf')}) format('truetype');font-weight:100 900;}}")


_FONTS_CSS = None

CSS = """
*{box-sizing:border-box;margin:0;padding:0}
html,body{width:1080px;height:1350px;overflow:hidden}
body{font-family:Inter,Cairo,sans-serif;background:var(--bg);color:var(--fg);position:relative;
     -webkit-font-smoothing:antialiased}
body.ar{font-family:Cairo,Inter,sans-serif}
.top{position:absolute;top:78px;left:88px;right:88px;display:flex;justify-content:space-between;
     font:700 26px Inter,sans-serif;direction:ltr}
.top .h{color:var(--accent2)} .top .n{color:var(--muted)}
.bar{position:absolute;bottom:0;left:0;height:12px;background:var(--accent)}
.foot{position:absolute;bottom:52px;left:88px;right:88px;font-size:23px;font-weight:600;color:var(--muted);
      line-height:1.35}
.content{position:absolute;top:170px;bottom:120px;left:88px;right:88px;display:flex;flex-direction:column;
         justify-content:var(--justify,flex-start);gap:calc(30px*var(--s));overflow:hidden}
.badge{align-self:flex-start;background:var(--accent);color:#fff;font-weight:800;font-size:calc(32px*var(--s));
       padding:12px 30px;border-radius:999px;line-height:1.3}
h1{font-size:calc(96px*var(--s));line-height:1.12;font-weight:900;letter-spacing:-.5px}
h1 .hl{color:var(--accent)}
h2{font-size:calc(74px*var(--s));line-height:1.2;font-weight:900}
.sub{font-size:calc(44px*var(--s));line-height:1.4;font-weight:700}
.p{font-size:calc(40px*var(--s));line-height:1.55;font-weight:500;color:var(--fg2)}
.note{font-size:calc(32px*var(--s));color:var(--muted);font-weight:600}
b{font-weight:800;color:var(--strong)}
.item{display:flex;gap:calc(26px*var(--s));align-items:flex-start;background:var(--card);border-radius:28px;
      padding:calc(28px*var(--s)) calc(32px*var(--s));border:2px solid var(--line)}
.item .ic{flex:none;margin-top:4px}
.item .t{font-size:calc(44px*var(--s));font-weight:800;line-height:1.3;color:var(--strong)}
.item .d{font-size:calc(36px*var(--s));font-weight:500;line-height:1.5;color:var(--fg2);margin-top:4px}
.num{flex:none;width:calc(62px*var(--s));height:calc(62px*var(--s));border-radius:50%;background:var(--accent);
     color:#fff;font:800 calc(32px*var(--s)) Inter;display:flex;align-items:center;justify-content:center}
.lvl{border-width:3px}
.lvl .tag{font-size:calc(38px*var(--s));font-weight:900;line-height:1.3}
.lvl .name{flex:none;width:36%;font-size:calc(40px*var(--s));font-weight:800;color:var(--strong);line-height:1.3;
           direction:ltr;text-align:var(--start)}
.cmp{display:flex;gap:28px;align-items:stretch}
.col{flex:1;border-radius:28px;padding:34px 30px;display:flex;flex-direction:column;gap:calc(22px*var(--s))}
.col .ch{display:flex;gap:16px;align-items:center;font-size:calc(40px*var(--s));font-weight:900}
.col .li{font-size:calc(37px*var(--s));line-height:1.45;font-weight:600}
.verdict{font-size:calc(120px*var(--s));font-weight:900;line-height:1}
.stmt{font-size:calc(50px*var(--s));font-weight:800;line-height:1.35;padding-inline-start:30px;
      border-inline-start:10px solid var(--accent)}
.big{font:900 calc(190px*var(--s))/1 Inter,Cairo;color:var(--accent);direction:ltr;text-align:var(--start)}
.case{background:var(--card);border:2px solid var(--line);border-radius:28px;padding:38px 40px;
      display:flex;flex-direction:column;gap:14px}
.case .row{font-size:calc(38px*var(--s));line-height:1.45;font-weight:600}
.case .row::before{content:"•";color:var(--accent);font-weight:900;margin-inline-end:14px}
.cover-ic{position:absolute;bottom:90px;inset-inline-end:70px;opacity:.16}
.q{background:var(--accent);color:#fff;border-radius:28px;padding:34px 40px;font-size:calc(42px*var(--s));
   font-weight:900;line-height:1.35}
.sum{background:var(--card2);border-radius:32px;padding:44px 44px;display:flex;flex-direction:column;
     gap:calc(24px*var(--s));border:3px dashed var(--accent)}
.sum .li{display:flex;gap:20px;font-size:calc(42px*var(--s));font-weight:700;line-height:1.4;color:var(--strong)}
.save{display:flex;gap:16px;align-items:center;font-size:calc(32px*var(--s));font-weight:800;color:var(--accent2)}
.refs{font-size:calc(24px*var(--s));line-height:1.5;color:var(--muted);direction:ltr;text-align:left;font-weight:500}
.disc{font-size:calc(24px*var(--s));color:var(--muted);line-height:1.5}
.cta-actions{display:flex;flex-direction:column;gap:22px}
.cta-actions div{display:flex;gap:20px;align-items:center;font-size:calc(40px*var(--s));font-weight:800}
"""

FIT_JS = """
() => {
  const c = document.querySelector('.content');
  let s = 1;
  const fits = () => c.scrollHeight <= c.clientHeight + 1 && c.scrollWidth <= c.clientWidth + 1;
  while (!fits() && s > 0.62) { s -= 0.03; document.body.style.setProperty('--s', s.toFixed(2)); }
  return {scale: s, overflow: !fits()};
}
"""


def theme(dark, accent):
    if dark:
        return dict(bg=NAVY, fg="#FFFFFF", fg2="#CBD5E1", strong="#FFFFFF", muted="#94A3B8",
                    card="#12304D", card2="#12304D", line="#1E3A5F", accent=accent, accent2=TEAL)
    return dict(bg=OFF, fg=NAVY, fg2="#334155", strong=NAVY, muted="#64748B",
                card="#FFFFFF", card2=SOFT, line="#E2E8F0", accent=accent, accent2=TEAL)


# ---------------------------------------------------------------- slide bodies
def body_cover(s, ctx):
    out = [f'<div class="badge">{fmt(s.get("badge") or ctx["badge"])}</div>']
    title = fmt(s.get("title"))
    if s.get("highlight"):
        title += f'<br><span class="hl">{fmt(s["highlight"])}</span>'
    out.append(f"<h1>{title}</h1>")
    if s.get("subtitle"):
        out.append(f'<div class="sub">{fmt(s["subtitle"])}</div>')
    if s.get("text"):
        out.append(f'<div class="p">{fmt(s["text"])}</div>')
    swipe = s.get("note") or ("اسحب ←" if ctx["ar"] else "Swipe →")
    out.append(f'<div class="note" style="margin-top:20px">{fmt(swipe)}</div>')
    if s.get("icon"):
        out.append(f'<div class="cover-ic">{icon(s["icon"], ctx["accent"], 260)}</div>')
    return "\n".join(out), "center"


def body_points(s, ctx):
    out = []
    if s.get("heading"):
        out.append(f"<h2>{fmt(s['heading'])}</h2>")
    if s.get("text"):
        out.append(f'<div class="p">{fmt(s["text"])}</div>')
    numbered = s.get("numbered")
    for i, p in enumerate(s.get("points") or [], 1):
        p = p if isinstance(p, dict) else {"title": p}
        lead = (f'<div class="num">{i}</div>' if numbered
                else icon(p.get("icon"), ctx["accent"]))
        d = f'<div class="d">{fmt(p["text"])}</div>' if p.get("text") else ""
        out.append(f'<div class="item">{lead}<div><div class="t">{fmt(p.get("title"))}</div>{d}</div></div>')
    return "\n".join(out), "center"


def body_levels(s, ctx):
    out = [f"<h2>{fmt(s.get('heading'))}</h2>"] if s.get("heading") else []
    for it in s.get("items") or []:
        c = LEVEL.get(it.get("level"), ctx["accent"])
        text = f'<div class="d">{fmt(it["text"])}</div>' if it.get("text") else ""
        out.append(f'<div class="item lvl" style="border-color:{c}">'
                   f'<div class="name">{fmt(it.get("name"))}</div>'
                   f'<div><div class="tag" style="color:{c}">{fmt(it.get("label"))}</div>{text}</div></div>')
    return "\n".join(out), "center"


def body_compare(s, ctx):
    out = [f"<h2>{fmt(s.get('heading'))}</h2>"] if s.get("heading") else []
    cols = []
    for side, ic, col, bg in (("bad", "cross", RED, "#FEF2F2"), ("good", "check", TEAL, "#F0FDFA")):
        d = s.get(side) or {}
        if ctx["dark"]:
            bg = "#12304D"
        lis = "".join(f'<div class="li">{fmt(x)}</div>' for x in d.get("items") or [])
        cols.append(f'<div class="col" style="background:{bg};border:3px solid {col}">'
                    f'<div class="ch" style="color:{col}">{icon(ic, col, 46)}{fmt(d.get("title"))}</div>{lis}</div>')
    out.append(f'<div class="cmp">{"".join(cols)}</div>')
    return "\n".join(out), "center"


def body_verdict(s, ctx):
    v = (s.get("verdict") or "myth").lower()
    word, col = {"myth": (("خرافة" if ctx["ar"] else "MYTH"), RED),
                 "fact": (("حقيقة" if ctx["ar"] else "FACT"), TEAL),
                 "partly": (("نص ونص" if ctx["ar"] else "PARTLY TRUE"), "#EA580C")}.get(v, ("?", RED))
    out = [f'<div class="stmt">{fmt(s.get("statement"))}</div>',
           f'<div class="verdict" style="color:{col}">{icon("cross" if v == "myth" else "check", col, 96)} {word}</div>']
    if s.get("text"):
        out.append(f'<div class="p">{fmt(s["text"])}</div>')
    return "\n".join(out), "center"


def body_stat(s, ctx):
    out = []
    if s.get("heading"):
        out.append(f"<h2>{fmt(s['heading'])}</h2>")
    out.append(f'<div class="big">{fmt(s.get("number"))}</div>')
    if s.get("label"):
        out.append(f'<div class="sub">{fmt(s["label"])}</div>')
    if s.get("text"):
        out.append(f'<div class="p">{fmt(s["text"])}</div>')
    return "\n".join(out), "center"


def body_case(s, ctx):
    out = [f"<h2>{fmt(s.get('heading') or ('حالة سريرية' if ctx['ar'] else 'Clinical case'))}</h2>"]
    rows = "".join(f'<div class="row">{fmt(r)}</div>' for r in s.get("details") or [])
    patient = f'<div class="sub">{fmt(s["patient"])}</div>' if s.get("patient") else ""
    out.append(f'<div class="case">{patient}{rows}</div>')
    if s.get("question"):
        out.append(f'<div class="q">{fmt(s["question"])}</div>')
    return "\n".join(out), "center"


def body_summary(s, ctx):
    out = [f"<h2>{fmt(s.get('heading') or ('الخلاصة' if ctx['ar'] else 'Key takeaways'))}</h2>"]
    lis = "".join(f'<div class="li">{icon("check", ctx["accent"], 44)}<div>{fmt(x)}</div></div>'
                  for x in s.get("points") or [])
    out.append(f'<div class="sum">{lis}</div>')
    save = "احفظها كمرجع سريع" if ctx["ar"] else "Save this for quick reference"
    out.append(f'<div class="save">{icon("book", TEAL, 40)}{save}</div>')
    return "\n".join(out), "center"


def body_cta(s, ctx):
    ar = ctx["ar"]
    out = [f"<h2>{fmt(s.get('title') or ('شاركها مع اللي يحتاجها' if ar else 'Share it with a colleague'))}</h2>"]
    if s.get("text"):
        out.append(f'<div class="p">{fmt(s["text"])}</div>')
    acts = s.get("actions") or ((["احفظ المنشور", "دزّه لواحد يحتاجه", "تابع @up.to.dose_rx"]) if ar
                                else ["Save this post", "Share with a colleague", "Follow @up.to.dose_rx"])
    ics = ["book", "heart", "check"]
    out.append('<div class="cta-actions">' + "".join(
        f'<div>{icon(ics[i % 3], ctx["accent"], 48)}{fmt(a)}</div>' for i, a in enumerate(acts)) + "</div>")
    if s.get("refs"):
        out.append('<div class="refs"><b style="color:inherit">References</b><br>'
                   + "<br>".join(fmt(r) for r in s["refs"]) + "</div>")
    disc = ("المحتوى للتثقيف الصحي ولا يغني عن استشارة الطبيب أو الصيدلي." if ar
            else "Educational content — not a substitute for professional medical advice.")
    out.append(f'<div class="disc">{disc}</div>')
    return "\n".join(out), "center"


KINDS = {"cover": body_cover, "points": body_points, "levels": body_levels, "compare": body_compare,
         "verdict": body_verdict, "stat": body_stat, "case": body_case, "summary": body_summary,
         "cta": body_cta}


def slide_html(design, slide, i, n):
    global _FONTS_CSS
    if _FONTS_CSS is None:
        _FONTS_CSS = font_face()
    lang = slide.get("lang") or design.get("lang") or "ar"
    ar = lang == "ar"
    series = SERIES.get(design.get("series"), SERIES["clinical"])
    kind = slide.get("kind", "points")
    dark = slide.get("dark", kind in ("cover", "verdict") or (kind == "stat" and i == 1))
    accent = series["accent"]
    ctx = {"ar": ar, "accent": accent, "dark": dark,
           "badge": design.get("badge") or series["badge_ar" if ar else "badge_en"]}
    if kind not in KINDS:
        raise ValueError(f"نوع شريحة غير معروف: {kind}")
    body, justify = KINDS[kind](slide, ctx)
    t = theme(dark, accent)
    vars_ = ";".join(f"--{k}:{v}" for k, v in t.items())
    foot = f'<div class="foot">{fmt(slide["source"])}</div>' if slide.get("source") else ""
    return f"""<!DOCTYPE html><html lang="{lang}" dir="{'rtl' if ar else 'ltr'}"><head><meta charset="utf-8">
<style>{_FONTS_CSS}{CSS}</style></head>
<body class="{'ar' if ar else 'en'}" style="{vars_};--s:1;--justify:{justify};--start:{'right' if ar else 'left'}">
<div class="top"><span class="h">{HANDLE}</span><span class="n">{i}/{n}</span></div>
<div class="content">{body}</div>{foot}
<div class="bar" style="width:{round(W * i / n)}px"></div>
</body></html>"""


def launch(p):
    exe = os.environ.get("CHROME_PATH")
    return p.chromium.launch(executable_path=exe) if exe else p.chromium.launch()


def render_post(folder: Path, browser=None):
    """Render folder/post.yaml design → slides/NN.jpg, update media list. Returns list of problems."""
    meta_path = folder / "post.yaml"
    meta = yaml.safe_load(meta_path.read_text(encoding="utf-8")) or {}
    design = meta.get("design")
    if not design:
        return []
    slides = design.get("slides") or []
    if not 2 <= len(slides) <= 10:
        return [f"عدد الشرائح {len(slides)} — المطلوب من 2 إلى 10"]
    out_dir = folder / "slides"
    out_dir.mkdir(exist_ok=True)
    for old in out_dir.glob("*.jpg"):
        old.unlink()
    problems, media = [], []
    own = browser is None
    if own:
        from playwright.sync_api import sync_playwright
        pw = sync_playwright().start()
        browser = launch(pw)
    try:
        page = browser.new_page(viewport={"width": W, "height": H})
        for i, s in enumerate(slides, 1):
            page.set_content(slide_html(design, s, i, len(slides)), wait_until="load")
            page.evaluate("document.fonts.ready")
            fit = page.evaluate(FIT_JS)
            if fit["overflow"]:
                problems.append(f"الشريحة {i}: النص أطول من المساحة حتى بعد التصغير")
            name = f"slides/{i:02d}.jpg"
            page.screenshot(path=str(folder / name), type="jpeg", quality=92)
            media.append(name)
        page.close()
    finally:
        if own:
            browser.close()
            pw.stop()
    # keep the rest of the yaml as is; only rewrite media list
    meta["media"] = media
    meta["type"] = "carousel"
    meta_path.write_text(yaml.safe_dump(meta, allow_unicode=True, sort_keys=False, width=1000),
                         encoding="utf-8")
    return problems


def main():
    args = sys.argv[1:]
    root = Path(os.environ.get("AGENT_ROOT", HERE.parent))
    if args == ["--all"]:
        folders = [d for d in sorted((root / "posts").iterdir()) if (d / "post.yaml").exists()]
    else:
        folders = [Path(a) for a in args]
    bad = 0
    for f in folders:
        probs = render_post(f)
        for pr in probs:
            print(f"⚠️ {f.name}: {pr}")
        bad += bool(probs)
        print(f"rendered {f.name}")
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
