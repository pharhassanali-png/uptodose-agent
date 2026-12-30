#!/usr/bin/env python3
"""
UpToDose design engine — يحوّل وصف الشرائح (design: في post.yaml) إلى تصاميم جاهزة.

    python generator/render.py posts/2026-12-08-some-post            # render one post
    python generator/render.py --all                                  # every post with a design block
    python generator/render.py --gallery out/                         # every template, AR + EN, post + story

Outputs for a post folder:
    slides/NN.jpg                  1080×1350 JPEG — what the agent publishes after approval
    export/png/NN.png              high-res PNG (brand.yaml export.png_scale; default 2160×2700)
    export/story/NN.png            1080×1920 Stories/Reels version of every slide
    export/<slug>-carousel.zip     ZIP of the high-res PNGs (+ caption.txt)
    export/<slug>-story.zip        ZIP of the story PNGs
    export/<slug>-reel.mp4         silent 1080×1920 slideshow for a Reel (needs ffmpeg)

Brand (colours, fonts, logo, badges) comes from generator/brand.yaml. Text that does not fit
is shrunk step by step; if it still overflows, the slide is reported as a problem.
"""
import base64
import html
import os
import re
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent
FONTS = HERE / "fonts"
ICON_DIR = HERE / "icons"
BRAND = yaml.safe_load((HERE / "brand.yaml").read_text(encoding="utf-8"))
C = BRAND["colors"]
FORMATS = BRAND["formats"]
W = FORMATS["post"]["width"]
H = FORMATS["post"]["height"]
HANDLE = BRAND["handle"]


def colour(v):
    return C.get(v, v)


SERIES = {k: {"accent": colour(v["accent"]), "badge_ar": v["badge_ar"], "badge_en": v["badge_en"]}
          for k, v in BRAND["series"].items()}
LEVEL = {"red": C["red"], "orange": C["orange"], "yellow": C["yellow"], "green": C["teal"], "blue": C["blue"]}

# ---------------------------------------------------------------- icons
# a few line icons (stroke) + the Healthicons medical set (CC0, vendored in generator/icons)
LINE_ICONS = {
    "check": '<circle cx="12" cy="12" r="9"/><path d="m8 12 3 3 5-6"/>',
    "cross": '<circle cx="12" cy="12" r="9"/><path d="m9 9 6 6M15 9l-6 6"/>',
    "warning": '<path d="M12 3 2 20h20L12 3Z"/><path d="M12 10v4"/><path d="M12 17h.01"/>',
    "clock": '<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/>',
    "arrow": '<path d="M5 12h14M13 6l6 6-6 6"/>',
    "shield": '<path d="M12 3 4 6v6c0 5 3.5 8 8 9 4.5-1 8-4 8-9V6l-8-3Z"/><path d="m9 12 2 2 4-4"/>',
    "sun": '<circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M2 12h2M20 12h2M5 5l1.5 1.5M17.5 17.5 19 19M5 19l1.5-1.5M17.5 6.5 19 5"/>',
    "flask": '<path d="M9 3h6M10 3v6l-5 9a2 2 0 0 0 2 3h10a2 2 0 0 0 2-3l-5-9V3"/><path d="M7 15h10"/>',
    "save": '<path d="M6 3h12v18l-6-4-6 4V3Z"/>',
    "share": '<circle cx="18" cy="5" r="3"/><circle cx="6" cy="12" r="3"/><circle cx="18" cy="19" r="3"/><path d="m8.6 13.5 6.8 4M15.4 6.5l-6.8 4"/>',
    "follow": '<circle cx="9" cy="8" r="4"/><path d="M2 21a7 7 0 0 1 14 0M19 8v6M16 11h6"/>',
}
HEALTH_ICONS = {p.stem: p.read_text(encoding="utf-8") for p in sorted(ICON_DIR.glob("*.svg"))}
ALIASES = {"pregnancy": "pregnancy", "drop": "blood", "thermometer": "fever"}  # names used by older posts
ICONS = sorted(set(LINE_ICONS) | set(HEALTH_ICONS))


def icon(name, color, size=44):
    name = ALIASES.get(name, name) or "info"
    if name in LINE_ICONS:
        return (f'<svg class="ic" width="{size}" height="{size}" viewBox="0 0 24 24" fill="none" '
                f'stroke="{color}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">'
                f'{LINE_ICONS[name]}</svg>')
    svg = HEALTH_ICONS.get(name) or HEALTH_ICONS.get("info") or ""
    size = round(size * 1.2)
    svg = re.sub(r'\swidth="\d+"', "", svg, count=1)
    svg = re.sub(r'\sheight="\d+"', "", svg, count=1)
    return svg.replace("<svg", f'<svg class="ic" width="{size}" height="{size}" style="color:{color}"', 1)


# Latin words, numbers, units and symbols inside Arabic text are isolated as left-to-right runs,
# so "500 mg × 3", "≤ 20 mg", "25°C" and "@handle" are not scrambled by the bidi algorithm.
_LTR_RUN = re.compile(r"[(≤≥<>±~@A-Za-z0-9][A-Za-z0-9@._%°+\-–×≤≥/:,()' ]*[A-Za-z0-9%°)_]|[@A-Za-z0-9]")


def _isolate(t):
    if not re.search(r"[\u0600-\u06FF]", t):
        return f'<bdi dir="ltr">{t}</bdi>' if t else t  # e.g. a table cell "500 mg × 3" inside an RTL slide
    return _LTR_RUN.sub(lambda m: f'<bdi dir="ltr">{m.group(0)}</bdi>', t)


_LABEL_KEYS = ("title", "name", "label", "when", "q")
_TEXT_KEYS = ("text", "value", "a")


def split_item(v):
    """A list item → (title, text). The model may send "text" or {"title": …, "text": …} for any list."""
    if not isinstance(v, dict):
        return v, None
    title = next((v[k] for k in _LABEL_KEYS if v.get(k)), None)
    text = next((v[k] for k in _TEXT_KEYS if v.get(k)), None)
    if title is None and text is None:  # unknown keys: keep the words, never the raw dict
        text = " — ".join(plain(x) for k, x in v.items() if k not in ("icon", "level") and x)
    return (title, text) if title is not None else (text, None)


def plain(v):
    """Any value from the model → readable text (a dict or list must never reach a slide as Python source)."""
    if isinstance(v, dict):
        title, text = split_item(v)
        if not text:
            return plain(title)
        return f"**{plain(title).replace('**', '').rstrip(' :')}:** {plain(text)}"
    if isinstance(v, (list, tuple)):
        return "\n".join(plain(x) for x in v)
    return str(v if v is not None else "").strip()


def fmt(text):
    """escape + bidi isolation + **bold** + line breaks"""
    t = html.escape(plain(text), quote=False)
    t = "\n".join(_isolate(line) for line in t.split("\n"))
    t = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", t)
    return t.replace("\n", "<br>")


# ---------------------------------------------------------------- fonts / logo
def _b64(path):
    return base64.b64encode(path.read_bytes()).decode()


def font_css():
    out = [f"@font-face{{font-family:Cairo;src:url(data:font/ttf;base64,{_b64(FONTS / 'Cairo.ttf')});font-weight:200 1000}}",
           f"@font-face{{font-family:Inter;src:url(data:font/ttf;base64,{_b64(FONTS / 'Inter.ttf')});font-weight:100 900}}"]
    for w, n in ((400, "Regular"), (500, "Medium"), (600, "SemiBold"), (700, "Bold")):
        f = FONTS / f"IBMPlexSansArabic-{n}.ttf"
        if f.exists():
            out.append(f"@font-face{{font-family:'IBM Plex Sans Arabic';src:url(data:font/ttf;base64,{_b64(f)});"
                       f"font-weight:{w}}}")
    return "".join(out)


def logo_html(dark):
    path = BRAND.get("logo")
    fg = "#FFFFFF" if dark else colour("navy")
    if path and (HERE / path).exists():
        p = HERE / path
        if p.suffix.lower() == ".svg":
            return f'<span class="logo" style="color:{fg}">{p.read_text(encoding="utf-8")}</span>'
        mime = "image/png" if p.suffix.lower() == ".png" else "image/jpeg"
        return f'<img class="logo" src="data:{mime};base64,{_b64(p)}">'
    return f'<span class="h">{html.escape(HANDLE)}</span>'


_FONT_CSS = None

CSS = """
*{box-sizing:border-box;margin:0;padding:0}
html,body{width:var(--W);height:var(--H);overflow:hidden}
body{z-index:0;font-family:var(--latin),var(--body-ar),sans-serif;background:var(--bg);color:var(--fg);position:relative;
     -webkit-font-smoothing:antialiased}
body.ar{font-family:var(--body-ar),var(--latin),sans-serif}
h1,h2,.t,.tag,.ch,.q,.badge,.sub,.stmt,.quote,.qq,.er,.k{font-family:var(--heading-ar),var(--latin),sans-serif}
body.en h1,body.en h2,body.en .t,body.en .ch,body.en .q,body.en .sub,body.en .badge,body.en .stmt,
body.en .quote,body.en .qq,body.en .er,body.en .k{font-family:var(--latin),sans-serif}
.top{position:absolute;top:var(--top-y);left:88px;right:88px;display:flex;justify-content:space-between;
     align-items:center;direction:ltr;font:700 26px var(--latin),sans-serif}
.top .h{color:var(--accent2)}
.aud{background:var(--pill);color:var(--pillfg);font:800 28px/1.4 var(--heading-ar),var(--latin);padding:8px 28px;border-radius:999px}
.cover .aud{align-self:flex-start;font-size:34px;padding:8px 34px}
.pg{position:absolute;bottom:calc(var(--bottom) - 72px);right:88px;font:800 24px var(--latin);color:var(--muted);direction:ltr}
.swipe{position:absolute;bottom:calc(var(--bottom) - 76px);right:88px;font:800 32px var(--heading-ar),var(--latin);color:var(--fig-note);z-index:2}
.ser{position:absolute;bottom:calc(var(--bottom) - 76px);left:88px;font:700 30px var(--heading-ar),var(--latin);color:var(--fig-ser);z-index:2}
.logo{display:block;height:46px} .logo svg{height:46px;width:auto;display:block}
.cover .content{bottom:calc(var(--bottom) + 480px);justify-content:flex-start;gap:calc(24px*var(--s))}
.handle{position:absolute;bottom:calc(var(--bottom) - 72px);left:88px;font:600 22px var(--latin);color:var(--muted);direction:ltr}
.bar{position:absolute;bottom:0;left:0;height:12px;background:var(--accent)}
.foot{position:absolute;bottom:calc(var(--bottom) - 72px);right:170px;left:340px;font-size:22px;font-weight:500;
      color:var(--muted);line-height:1.35;text-align:end}
.content{position:absolute;top:var(--top);bottom:var(--bottom);left:88px;right:88px;display:flex;flex-direction:column;
         justify-content:var(--justify,center);gap:calc(30px*var(--s));overflow:hidden}
.badge{align-self:flex-start;background:var(--accent);color:#fff;font-weight:800;font-size:calc(32px*var(--s));
       padding:10px 30px;border-radius:999px;line-height:1.35}
h1{font-size:calc(118px*var(--s));line-height:1.1;font-weight:900;letter-spacing:-.5px}
body.ar h1{line-height:1.25;font-size:calc(112px*var(--s))}
h1 .hl{color:var(--accent)}
h2{font-size:calc(72px*var(--s));line-height:1.2;font-weight:900}
.sub{font-size:calc(46px*var(--s));line-height:1.4;font-weight:700}
.p{font-size:calc(40px*var(--s));line-height:1.6;font-weight:500;color:var(--fg2)}
.note{font-size:calc(32px*var(--s));color:var(--muted);font-weight:600}
b{font-weight:700;color:var(--strong)}
.quote b,.stmt b,.sum b,.sub b,h1 b,h2 b{font-weight:inherit;color:var(--accent)}
.item{display:flex;gap:calc(26px*var(--s));align-items:flex-start;background:var(--card);border-radius:28px;
      padding:calc(28px*var(--s)) calc(32px*var(--s));border:2px solid var(--line)}
.item .ic{flex:none;margin-top:4px}
.t{font-size:calc(44px*var(--s));font-weight:800;line-height:1.3;color:var(--strong)}
.d{font-size:calc(36px*var(--s));font-weight:500;line-height:1.55;color:var(--fg2);margin-top:4px}
.num{flex:none;width:calc(66px*var(--s));height:calc(66px*var(--s));border-radius:50%;background:var(--accent);
     color:#fff;font:800 calc(34px*var(--s)) var(--latin);display:flex;align-items:center;justify-content:center}
.lvl{border-width:3px}
.lvl .tag{font-size:calc(38px*var(--s));font-weight:900;line-height:1.3}
.lvl .name{flex:none;width:36%;font-size:calc(40px*var(--s));font-weight:800;color:var(--strong);line-height:1.3;
           direction:ltr;text-align:var(--start);font-family:var(--latin)}
.cmp{display:flex;gap:28px;align-items:stretch}
.col{flex:1;border-radius:28px;padding:34px 30px;display:flex;flex-direction:column;gap:calc(22px*var(--s))}
.ch{display:flex;gap:16px;align-items:center;font-size:calc(42px*var(--s));font-weight:900}
.col .li{font-size:calc(37px*var(--s));line-height:1.45;font-weight:600}
.verdict{display:flex;gap:24px;align-items:center;font:900 calc(124px*var(--s))/1 var(--heading-ar),var(--latin)}
.stmt{font-size:calc(52px*var(--s));font-weight:800;line-height:1.35;padding-inline-start:30px;
      border-inline-start:10px solid var(--accent)}
.big{font:900 calc(200px*var(--s))/1 var(--latin),var(--heading-ar);color:var(--accent);direction:ltr;text-align:var(--start)}
.box{background:var(--card);border:2px solid var(--line);border-radius:28px;padding:38px 40px;
     display:flex;flex-direction:column;gap:14px}
.row{font-size:calc(38px*var(--s));line-height:1.45;font-weight:600}
.row::before{content:"•";color:var(--accent);font-weight:900;margin-inline-end:14px}
.q{background:var(--accent);color:#fff;border-radius:28px;padding:34px 40px;font-size:calc(44px*var(--s));
   font-weight:900;line-height:1.35}
.sum{background:var(--card2);border-radius:32px;padding:44px;display:flex;flex-direction:column;
     gap:calc(24px*var(--s));border:3px dashed var(--accent)}
.sum .li,.chk .li{display:flex;gap:20px;align-items:flex-start;font-size:calc(42px*var(--s));font-weight:700;line-height:1.4;color:var(--strong)}
.sum .li .ic,.chk .li .ic{flex:none;margin-top:6px}
.save{display:flex;gap:16px;align-items:center;font-size:calc(32px*var(--s));font-weight:800;color:var(--accent2)}
.refs{font:500 calc(24px*var(--s))/1.5 var(--latin);color:var(--muted);direction:ltr;text-align:left}
.disc{font-size:calc(24px*var(--s));color:var(--muted);line-height:1.5}
.acts{display:flex;flex-direction:column;gap:22px}
.acts div{display:flex;gap:20px;align-items:center;font-size:calc(42px*var(--s));font-weight:800}
.fig-c{position:absolute;inset:0;z-index:-1}
.fig-i{position:absolute;left:105px;bottom:calc(var(--bottom) - 10px)}
.days{position:absolute;left:88px;right:88px;bottom:calc(var(--bottom) + 20px);display:grid;grid-template-columns:repeat(5,1fr);gap:20px;direction:ltr}
.days div{height:var(--dh);border-radius:26px;display:flex;align-items:center;justify-content:center;font:900 70px var(--latin);
          border:4px solid var(--off);color:var(--offfg)}
.days .on{background:var(--accent);border-color:var(--accent);color:var(--onfg)}
.bars{display:flex;flex-direction:column;gap:calc(28px*var(--s))}
.bl{display:flex;justify-content:space-between;align-items:baseline;gap:20px;font-size:calc(37px*var(--s));font-weight:700;line-height:1.35;margin-bottom:10px;color:var(--strong)}
.bl .v{font-weight:900;white-space:nowrap;color:var(--c)}
.bk{height:calc(48px*var(--s));background:var(--line);border-radius:14px;position:relative;overflow:hidden}
.bk i{position:absolute;top:0;bottom:0;inset-inline-start:0;border-radius:14px;background:var(--c)}
.bk i.r{opacity:.4}
.drug{display:flex;gap:28px;align-items:center}
.drug .gen{font:900 calc(76px*var(--s))/1.1 var(--latin);direction:ltr;color:var(--strong)}
.drug .cls{font-size:calc(36px*var(--s));color:var(--accent);font-weight:700;margin-top:6px}
.kv{display:grid;grid-template-columns:auto 1fr;gap:calc(20px*var(--s)) 28px;background:var(--card);
    border:2px solid var(--line);border-radius:28px;padding:36px 40px}
.kv .k{font-size:calc(34px*var(--s));font-weight:800;color:var(--accent);white-space:nowrap}
.kv .v{font-size:calc(34px*var(--s));font-weight:500;line-height:1.45;color:var(--fg2)}
table{width:100%;border-collapse:separate;border-spacing:0;border-radius:24px;overflow:hidden;border:2px solid var(--line);
      background:var(--card)}
th{background:var(--accent);color:#fff;font-size:calc(32px*var(--s));font-weight:800;padding:20px 22px;text-align:start}
td{font-size:calc(31px*var(--s));padding:18px 22px;border-top:2px solid var(--line);line-height:1.4;font-weight:500}
tr:nth-child(even) td{background:var(--zebra)}
.steps{display:flex;flex-direction:column;gap:calc(26px*var(--s))}
.step{display:flex;gap:26px;align-items:center}
.tl{display:flex;flex-direction:column;border-inline-start:6px solid var(--accent);margin-inline-start:20px}
.tl .ev{position:relative;padding-inline-start:44px;padding-bottom:calc(34px*var(--s))}
.tl .ev::before{content:"";position:absolute;inset-inline-start:-19px;top:8px;width:32px;height:32px;border-radius:50%;
                background:var(--bg);border:6px solid var(--accent);box-sizing:border-box}
.tl .when{font:800 calc(32px*var(--s)) var(--latin),var(--heading-ar);color:var(--accent)}
.flow{display:flex;flex-direction:column;align-items:stretch;gap:8px}
.node{display:flex;gap:24px;align-items:center;background:var(--card);border:3px solid var(--accent);border-radius:26px;
      padding:calc(22px*var(--s)) 32px}
.node.end{background:var(--accent)}.node.end .t,.node.end .d,.node.end b{color:#fff}
.down{align-self:center;color:var(--accent);font:900 calc(48px*var(--s))/1 var(--latin)}
.quote{font-size:calc(60px*var(--s));font-weight:800;line-height:1.45}
.qmark{font:900 220px/0.6 Georgia,serif;color:var(--accent)}
.who{font-size:calc(32px*var(--s));color:var(--muted);font-weight:700}
.grid{display:grid;grid-template-columns:1fr 1fr;gap:24px}
.cell{background:var(--card);border:2px solid var(--line);border-radius:28px;padding:32px;display:flex;flex-direction:column;gap:14px}
.cell .t{font-size:calc(38px*var(--s))}.cell .d{font-size:calc(31px*var(--s))}
.flag{display:flex;gap:22px;align-items:center;background:var(--flagbg);border:3px solid var(--red);border-radius:24px;
      padding:calc(22px*var(--s)) 30px;font-size:calc(40px*var(--s));font-weight:800;color:var(--strong)}
.er{background:var(--red);color:#fff;border-radius:24px;padding:28px 34px;font-size:calc(40px*var(--s));font-weight:900;
    display:flex;gap:20px;align-items:center}
.qa{display:flex;flex-direction:column;gap:calc(20px*var(--s))}
.qq{display:flex;gap:18px;font-size:calc(40px*var(--s));font-weight:800;color:var(--strong)}
.aa{display:flex;gap:18px;font-size:calc(36px*var(--s));font-weight:500;line-height:1.5;color:var(--fg2);
    padding-bottom:calc(20px*var(--s));border-bottom:2px solid var(--line)}
.m{flex:none;font:900 calc(40px*var(--s)) var(--latin),var(--heading-ar);color:var(--accent)}
"""

FIT_JS = """
() => {
  const c = document.querySelector('.content');
  let s = 1;
  const fits = () => c.scrollHeight <= c.clientHeight + 1 && c.scrollWidth <= c.clientWidth + 1;
  while (!fits() && s > 0.6) { s -= 0.03; document.body.style.setProperty('--s', s.toFixed(2)); }
  return {scale: +s.toFixed(2), overflow: !fits()};
}
"""


def theme(dark, accent):
    if dark:
        return dict(bg=C["navy"], fg="#FFFFFF", fg2="#CBD5E1", strong="#FFFFFF", muted="#94A3B8",
                    card="#12304D", card2="#12304D", line="#1E3A5F", zebra="#0F2A44", flagbg="#3B1218",
                    accent=accent, accent2=C["teal"], red=C["red"], pill=accent, pillfg=C["navy"], off="#29455F", offfg="#5B7A96", onfg=C["navy"])
    return dict(bg=C["off_white"], fg=C["navy"], fg2="#334155", strong=C["navy"], muted="#64748B",
                card="#FFFFFF", card2=C["soft_blue"], line="#E2E8F0", zebra="#F1F5F9", flagbg="#FEF2F2",
                accent=accent, accent2=C["teal"], red=C["red"], pill=C["navy"], pillfg="#FFFFFF", off="#CBD5E1", offfg="#64748B", onfg="#FFFFFF")


def _t(ctx, ar, en):
    return ar if ctx["ar"] else en


def heading(s, default=None):
    h = s.get("heading") or s.get("title") or default  # the model often sends "title" instead of "heading"
    out = [f"<h2>{fmt(h)}</h2>"] if h else []
    if s.get("subtitle"):
        out.append(f'<div class="p">{fmt(s["subtitle"])}</div>')
    return out


def _pt(p):
    return p if isinstance(p, dict) else {"title": p}


def _td(p):
    p = _pt(p)
    return (f'<div class="t">{fmt(p.get("title"))}</div>'
            + (f'<div class="d">{fmt(p["text"])}</div>' if p.get("text") else ""))


def _li(p):
    """List item for checklist / summary / redflags: plain text, or title + text when the item has both."""
    title, text = split_item(p)
    return _td({"title": title, "text": text}) if text else fmt(title)


# ---------------------------------------------------------------- the 20 templates
def _int(v, default=0):
    m = re.search(r"\d+(?:\.\d+)?", str(v if v is not None else ""))
    return float(m.group(0)) if m else default


def cover_figure(s, ctx):
    """Bottom half of the cover: a 1..N day/number grid (`days`) or the topic icon on a big circle."""
    d = s.get("days") if isinstance(s.get("days"), dict) else {}
    total, on = int(_int(d.get("total"))), int(_int(d.get("on")))
    if 2 <= total <= 10 and 0 < on <= total:
        cells = "".join(f'<div class="{"on" if i <= on else ""}">{i}</div>' for i in range(1, total + 1))
        return f'<div class="days" style="--dh:{170 if total > 5 else 220}px">{cells}</div>'
    circle = C["teal"]
    cy = ctx["h"] - ctx["bottom"] - 50
    svg = (f'<svg class="fig-c" width="{ctx["w"]}" height="{ctx["h"]}"><circle cx="270" cy="{cy}" r="410" fill="{circle}"/></svg>')
    return svg + f'<div class="fig-i">{icon(s.get("icon") or ctx["icon"], "#FFFFFF", 290)}</div>'


def t_cover(s, ctx):
    out = [f'<div class="aud">{fmt(ctx["aud"])}</div>']
    title = fmt(s.get("title"))
    if s.get("highlight"):
        title += f'<br><span class="hl">{fmt(s["highlight"])}</span>'
    out.append(f"<h1>{title}</h1>")
    if s.get("subtitle"):
        out.append(f'<div class="sub" style="color:var(--fg2)">{fmt(s["subtitle"])}</div>')
    if s.get("text"):
        out.append(f'<div class="p">{fmt(s["text"])}</div>')
    return out


def t_bars(s, ctx):
    """Horizontal bars: items {name, value, value_to?, label, level?}; `max` sets the full width."""
    items = [x for x in s.get("items") or [] if isinstance(x, dict)]
    vals = [(_int(x.get("value")), _int(x.get("value_to"))) for x in items]
    top = max([_int(s.get("max"))] + [max(v) for v in vals] + [1e-9])
    rows = []
    for x, (v, to) in zip(items, vals):
        c = LEVEL.get(x.get("level"), ctx["accent"])
        rng = f'<i class="r" style="width:{to / top * 100:.1f}%"></i>' if to > v else ""
        rows.append(f'<div style="--c:{c}"><div class="bl"><span>{fmt(x.get("name"))}</span>'
                    f'<span class="v">{fmt(x.get("label") or x.get("value"))}</span></div>'
                    f'<div class="bk">{rng}<i style="width:{v / top * 100:.1f}%"></i></div></div>')
    return heading(s) + [f'<div class="bars">{"".join(rows)}</div>']


def t_verdict(s, ctx):
    v = (s.get("verdict") or "myth").lower()
    word, col = {"myth": (_t(ctx, "خرافة", "MYTH"), C["red"]), "fact": (_t(ctx, "حقيقة", "FACT"), C["teal"]),
                 "partly": (_t(ctx, "نص ونص", "PARTLY TRUE"), C["orange"])}.get(v, ("?", C["red"]))
    out = [f'<div class="stmt">{fmt(s.get("statement"))}</div>',
           f'<div class="verdict" style="color:{col}">{icon("cross" if v == "myth" else "check", col, 110)}{word}</div>']
    if s.get("text"):
        out.append(f'<div class="p">{fmt(s["text"])}</div>')
    return out


def t_points(s, ctx):
    out = heading(s)
    if s.get("text"):
        out.append(f'<div class="p">{fmt(s["text"])}</div>')
    for i, p in enumerate(s.get("points") or [], 1):
        lead = f'<div class="num">{i}</div>' if s.get("numbered") else icon(_pt(p).get("icon"), ctx["accent"], 52)
        out.append(f'<div class="item">{lead}<div>{_td(p)}</div></div>')
    return out


def t_levels(s, ctx):
    out = heading(s)
    for it in s.get("items") or []:
        c = LEVEL.get(it.get("level"), ctx["accent"])
        text = f'<div class="d">{fmt(it["text"])}</div>' if it.get("text") else ""
        out.append(f'<div class="item lvl" style="border-color:{c}"><div class="name">{fmt(it.get("name"))}</div>'
                   f'<div><div class="tag" style="color:{c}">{fmt(it.get("label"))}</div>{text}</div></div>')
    return out


def t_compare(s, ctx):
    out = heading(s)
    cols = []
    for side, ic, col, bg in (("bad", "cross", C["red"], "#FEF2F2"), ("good", "check", C["teal"], "#F0FDFA")):
        d = s.get(side) or {}
        bg = "#12304D" if ctx["dark"] else bg
        lis = "".join(f'<div class="li">{fmt(x)}</div>' for x in d.get("items") or [])
        title = d.get("title") or (_t(ctx, "غلط", "Don't") if side == "bad" else _t(ctx, "صح", "Do"))
        cols.append(f'<div class="col" style="background:{bg};border:3px solid {col}">'
                    f'<div class="ch" style="color:{col}">{icon(ic, col, 48)}{fmt(title)}</div>{lis}</div>')
    out.append(f'<div class="cmp">{"".join(cols)}</div>')
    return out


def t_stat(s, ctx):
    out = heading(s)
    out.append(f'<div class="big">{fmt(s.get("number"))}</div>')
    if s.get("label"):
        out.append(f'<div class="sub">{fmt(s["label"])}</div>')
    if s.get("text"):
        out.append(f'<div class="p">{fmt(s["text"])}</div>')
    return out


def t_case(s, ctx):
    out = heading(s, _t(ctx, "حالة سريرية", "Clinical case"))
    rows = "".join(f'<div class="row">{fmt(r)}</div>' for r in s.get("details") or [])
    patient = f'<div class="sub">{fmt(s["patient"])}</div>' if s.get("patient") else ""
    out.append(f'<div class="box">{patient}{rows}</div>')
    if s.get("question"):
        out.append(f'<div class="q">{fmt(s["question"])}</div>')
    return out


def t_summary(s, ctx):
    out = heading(s, _t(ctx, "الخلاصة", "Key takeaways"))
    lis = "".join(f'<div class="li">{icon("check", ctx["accent"], 46)}<div>{_li(x)}</div></div>'
                  for x in s.get("points") or [])
    out.append(f'<div class="sum">{lis}</div>')
    out.append(f'<div class="save">{icon("save", C["teal"], 40)}{_t(ctx, "احفظها كمرجع سريع", "Save this for quick reference")}</div>')
    return out


def t_cta(s, ctx):
    out = [f"<h2>{fmt(s.get('title') or _t(ctx, 'شاركها مع اللي يحتاجها', 'Share it with a colleague'))}</h2>"]
    if s.get("text"):
        out.append(f'<div class="p">{fmt(s["text"])}</div>')
    acts = s.get("actions") or _t(ctx, ["احفظ المنشور", "دزّه لواحد يحتاجه", f"تابع {HANDLE}"],
                                  ["Save this post", "Share with a colleague", f"Follow {HANDLE}"])
    ics = ["save", "share", "follow"]
    out.append('<div class="acts">' + "".join(
        f'<div>{icon(ics[i % 3], ctx["accent"], 50)}{fmt(a)}</div>' for i, a in enumerate(acts)) + "</div>")
    if s.get("refs"):
        out.append('<div class="refs"><b style="color:inherit">References</b><br>'
                   + "<br>".join(f"{i}. {fmt(r)}" for i, r in enumerate(s["refs"], 1)) + "</div>")
    out.append('<div class="disc">' + _t(ctx, "المحتوى للتثقيف الصحي ولا يغني عن استشارة الطبيب أو الصيدلي.",
                                         "Educational content — not a substitute for professional medical advice.") + "</div>")
    return out


def t_drug_card(s, ctx):
    out = [f'<div class="drug">{icon(s.get("icon") or "pill", ctx["accent"], 110)}<div>'
           f'<div class="gen">{fmt(s.get("generic"))}</div>'
           + (f'<div class="cls">{fmt(s["class"])}</div>' if s.get("class") else "") + "</div></div>"]
    rows = "".join(f'<div class="k">{fmt(f.get("label"))}</div><div class="v">{fmt(f.get("value"))}</div>'
                   for f in s.get("fields") or [])
    out.append(f'<div class="kv">{rows}</div>')
    return out


def t_table(s, ctx):
    out = heading(s)
    head = "".join(f"<th>{fmt(c)}</th>" for c in s.get("columns") or [])
    body = "".join("<tr>" + "".join(f"<td>{fmt(c)}</td>" for c in r) + "</tr>" for r in s.get("rows") or [])
    out.append(f"<table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>")
    if s.get("text"):
        out.append(f'<div class="p">{fmt(s["text"])}</div>')
    return out


def t_steps(s, ctx):
    out = heading(s)
    st = "".join(f'<div class="step"><div class="num">{i}</div><div>{_td(p)}</div></div>'
                 for i, p in enumerate(s.get("points") or [], 1))
    out.append(f'<div class="steps">{st}</div>')
    return out


def t_timeline(s, ctx):
    out = heading(s)
    ev = "".join(f'<div class="ev"><div class="when">{fmt(e.get("when"))}</div>{_td(e)}</div>'
                 for e in s.get("events") or [])
    out.append(f'<div class="tl">{ev}</div>')
    return out


def t_flow(s, ctx):
    out = heading(s)
    nodes = s.get("points") or []
    parts = []
    for i, p in enumerate(nodes):
        last = i == len(nodes) - 1
        parts.append(f'<div class="node{" end" if last else ""}">'
                     f'{icon(_pt(p).get("icon") or "arrow", "#fff" if last else ctx["accent"], 50)}<div>{_td(p)}</div></div>')
        if not last:
            parts.append('<div class="down">↓</div>')
    out.append(f'<div class="flow">{"".join(parts)}</div>')
    return out


def t_checklist(s, ctx):
    out = heading(s)
    lis = "".join(f'<div class="li">{icon("check", C["teal"], 48)}<div>{_li(x)}</div></div>' for x in s.get("points") or [])
    out.append(f'<div class="box chk" style="gap:26px">{lis}</div>')
    return out


def t_quote(s, ctx):
    out = ['<div class="qmark">“</div>', f'<div class="quote">{fmt(s.get("text"))}</div>']
    if s.get("label"):
        out.append(f'<div class="who">— {fmt(s["label"])}</div>')
    return out


def t_grid(s, ctx):
    out = heading(s)
    cells = "".join(f'<div class="cell">{icon(_pt(p).get("icon"), ctx["accent"], 64)}{_td(p)}</div>'
                    for p in (s.get("points") or [])[:6])
    out.append(f'<div class="grid">{cells}</div>')
    return out


def t_redflags(s, ctx):
    out = heading(s, _t(ctx, "علامات خطر", "Red flags"))
    out += [f'<div class="flag">{icon("warning", C["red"], 50)}<div>{_li(x)}</div></div>' for x in s.get("points") or []]
    out.append(f'<div class="er">{icon("ambulance", "#fff", 56)}'
               f'{fmt(s.get("action") or _t(ctx, "راجع الطوارئ فوراً", "Seek emergency care now"))}</div>')
    return out


def t_qa(s, ctx):
    out = heading(s)
    qa = "".join(f'<div class="qq"><span class="m">{_t(ctx, "س", "Q")}</span><div>{fmt(x.get("q"))}</div></div>'
                 f'<div class="aa"><span class="m">{_t(ctx, "ج", "A")}</span><div>{fmt(x.get("a"))}</div></div>'
                 for x in s.get("items") or [])
    out.append(f'<div class="qa">{qa}</div>')
    return out


KINDS = {"cover": t_cover, "verdict": t_verdict, "points": t_points, "levels": t_levels, "compare": t_compare,
         "stat": t_stat, "case": t_case, "summary": t_summary, "cta": t_cta, "drug_card": t_drug_card,
         "table": t_table, "steps": t_steps, "timeline": t_timeline, "flow": t_flow, "checklist": t_checklist,
         "quote": t_quote, "grid": t_grid, "redflags": t_redflags, "qa": t_qa, "bars": t_bars}
TOP_ALIGNED = {"table", "bars", "drug_card", "qa", "timeline"}
DARK_KINDS = {"cover", "verdict", "quote"}      # dark navy for professionals, light for the public
PRO_SERIES = {"clinical", "evidence", "ddi", "case"}
SERIES_ICON = {"iraqi": "pills", "myth": "question", "msa": "info", "clinical": "stethoscope", "evidence": "book",
               "ddi": "capsule", "case": "doctor", "safety": "alert"}


# the list each slide kind draws; the model sometimes sends the list under another key
LIST_KEY = {"points": "points", "steps": "points", "flow": "points", "checklist": "points", "grid": "points",
            "summary": "points", "redflags": "points", "timeline": "events", "levels": "items", "qa": "items",
            "bars": "items", "table": "rows", "drug_card": "fields"}


def normalise_slide(slide):
    """Move a misplaced list (e.g. flow + "events") to the key its template reads."""
    key = LIST_KEY.get(slide.get("kind", "points"))
    if key in ("points", "events") and not slide.get(key):
        other = next((k for k in ("points", "events", "items") if slide.get(k)), None)
        if other:
            return dict(slide, **{key: slide[other]})
    return slide


def is_empty(slide):
    """True when the slide would show a heading (or nothing) without its content."""
    slide = normalise_slide(slide)
    key = LIST_KEY.get(slide.get("kind", "points"))
    return bool(key) and not slide.get(key) and not slide.get("text")


def audience_of(design):
    """"public" or "pro": the post's own design.audience, otherwise a default from its series and language."""
    a = design.get("audience")
    if a in ("public", "pro"):
        return a
    return "pro" if design.get("series") in PRO_SERIES or design.get("lang") == "en" else "public"


def slide_html(design, slide, i, n, fmt_name="post"):
    global _FONT_CSS
    if _FONT_CSS is None:
        _FONT_CSS = font_css()
    slide = normalise_slide(slide)
    lang = slide.get("lang") or design.get("lang") or "ar"
    ar = lang == "ar"
    series = SERIES.get(design.get("series"), SERIES["clinical"])
    kind = slide.get("kind", "points")
    if kind not in KINDS:
        raise ValueError(f"نوع شريحة غير معروف: {kind}")
    pro = audience_of(design) == "pro"
    dark = slide.get("dark", pro and kind in DARK_KINDS)
    accent = colour(design.get("accent") or ("teal_bright" if dark else "teal"))
    w, h = FORMATS[fmt_name]["width"], FORMATS[fmt_name]["height"]
    ctx = {"ar": ar, "accent": accent, "dark": dark, "w": w, "h": h, "bottom": 340 if fmt_name == "story" else 120,
           "aud": BRAND["audience"]["pro" if pro else "public"],
           "icon": SERIES_ICON.get(design.get("series"), "pills"),
           "badge": series["badge_ar" if ar else "badge_en"]}
    body = "\n".join(KINDS[kind](slide, ctx))
    cover = kind == "cover"
    days = cover and 'class="days"' in cover_figure(slide, ctx)
    story = fmt_name == "story"
    t = theme(dark, accent)
    t.update({"W": f"{w}px", "H": f"{h}px", "s": "1",
              "top": "320px" if story else "170px", "bottom": "340px" if story else "120px",
              "top-y": "200px" if story else "70px",
              "justify": "flex-start" if kind in TOP_ALIGNED else "center", "start": "right" if ar else "left",
              "heading-ar": f"'{BRAND['fonts']['heading_ar']}'", "body-ar": f"'{BRAND['fonts']['body_ar']}'",
              "latin": f"'{BRAND['fonts']['latin']}'"})
    vars_ = ";".join(f"--{k}:{v}" for k, v in t.items())
    vars_ += f";--fig-note:{t['fg']};--fig-ser:{t['muted'] if days else '#FFFFFF'}"
    foot = f'<div class="foot">{fmt(slide["source"])}</div>' if slide.get("source") else ""
    handle = f'<div class="handle">{html.escape(HANDLE)}</div>' if BRAND.get("logo") else ""
    if cover:
        foot = (cover_figure(slide, ctx) + f'<div class="ser">{fmt(ctx["badge"])}</div>'
                f'<div class="swipe">{fmt(slide.get("note") or _t(ctx, "اسحب ←", "Swipe →"))}</div>')
        handle = pill = ""
    else:
        handle += f'<div class="pg">{i}/{n}</div>'
        pill = f'<span class="aud">{fmt(ctx["aud"])}</span>'
    return f"""<!DOCTYPE html><html lang="{lang}" dir="{'rtl' if ar else 'ltr'}"><head><meta charset="utf-8">
<style>{_FONT_CSS}{CSS}</style></head>
<body class="{'ar' if ar else 'en'}{' cover' if cover else ''}" style="{vars_}">
<div class="top">{logo_html(dark)}{pill}</div>
<div class="content">{body}</div>{foot}{handle}
<div class="bar" style="width:{round(w * i / n)}px;background:{series['accent']}"></div>
</body></html>"""


# ---------------------------------------------------------------- rendering & export
def launch(p):
    exe = os.environ.get("CHROME_PATH")
    return p.chromium.launch(executable_path=exe) if exe else p.chromium.launch()


def _shoot(browser, html_doc, fmt_name, path, scale=1, jpeg=False):
    w, h = FORMATS[fmt_name]["width"], FORMATS[fmt_name]["height"]
    page = browser.new_page(viewport={"width": w, "height": h}, device_scale_factor=scale)
    try:
        page.set_content(html_doc, wait_until="load")
        page.evaluate("document.fonts.ready")
        fit = page.evaluate(FIT_JS)
        if jpeg:
            page.screenshot(path=str(path), type="jpeg", quality=92)
        else:
            page.screenshot(path=str(path), type="png")
        return fit
    finally:
        page.close()


def make_reel(story_pngs, out_mp4, seconds):
    """Silent 1080×1920 slideshow (add music in the Instagram app). Needs ffmpeg; skipped otherwise."""
    ff = shutil.which("ffmpeg")
    if not ff or not story_pngs:
        return False
    listfile = out_mp4.with_suffix(".txt")
    lines = []
    for p in story_pngs:
        lines += [f"file '{p.resolve()}'", f"duration {seconds}"]
    lines.append(f"file '{story_pngs[-1].resolve()}'")
    listfile.write_text("\n".join(lines) + "\n")
    cmd = [ff, "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", str(listfile),
           "-vf", "scale=1080:1920:flags=lanczos,fps=30,format=yuv420p", "-c:v", "libx264", "-preset", "veryfast",
           "-crf", "20", "-movflags", "+faststart", str(out_mp4)]
    ok = subprocess.run(cmd).returncode == 0
    listfile.unlink(missing_ok=True)
    return ok


def render_post(folder: Path, browser=None, exports=None):
    """Render folder/post.yaml design → slides/*.jpg (+ exports). Returns a list of problems."""
    if exports is None:
        exports = os.environ.get("RENDER_EXPORTS", "1") != "0"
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
    exp = folder / "export"
    if exports:
        shutil.rmtree(exp, ignore_errors=True)
        (exp / "png").mkdir(parents=True)
        (exp / "story").mkdir()
    problems, media = [], []
    own = browser is None
    if own:
        from playwright.sync_api import sync_playwright
        pw = sync_playwright().start()
        browser = launch(pw)
    n = len(slides)
    scale = BRAND["export"].get("png_scale", 2)
    try:
        for i, s in enumerate(slides, 1):
            name = f"slides/{i:02d}.jpg"
            if is_empty(s):
                problems.append(f"الشريحة {i}: فارغة، المحتوى ناقص")
            post_html = slide_html(design, s, i, n, "post")
            fit = _shoot(browser, post_html, "post", folder / name, jpeg=True)
            if fit["overflow"]:
                problems.append(f"الشريحة {i}: النص أطول من المساحة حتى بعد التصغير")
            media.append(name)
            if exports:
                _shoot(browser, post_html, "post", exp / "png" / f"{i:02d}.png", scale=scale)
                sfit = _shoot(browser, slide_html(design, s, i, n, "story"), "story", exp / "story" / f"{i:02d}.png")
                if sfit["overflow"]:
                    problems.append(f"الشريحة {i} (ستوري): النص طويل")
    finally:
        if own:
            browser.close()
            pw.stop()
    if exports:
        slug = folder.name
        caption = str(meta.get("caption", ""))
        for kind, sub in (("carousel", "png"), ("story", "story")):
            with zipfile.ZipFile(exp / f"{slug}-{kind}.zip", "w", zipfile.ZIP_DEFLATED) as z:
                for p in sorted((exp / sub).glob("*.png")):
                    z.write(p, f"{slug}/{p.name}")
                z.writestr(f"{slug}/caption.txt", caption)
        make_reel(sorted((exp / "story").glob("*.png")), exp / f"{slug}-reel.mp4",
                  BRAND["export"].get("reel_seconds_per_slide", 3.5))
    meta["media"] = media
    meta["type"] = "carousel"
    meta_path.write_text(yaml.safe_dump(meta, allow_unicode=True, sort_keys=False, width=1000), encoding="utf-8")
    return problems


# ---------------------------------------------------------------- gallery (visual QA of every template)
SAMPLES_AR = {
    "cover": {"title": "الأوميبرازول", "highlight": "تاخذه على طول؟", "subtitle": "مو كل حرقة تحتاج حبة يومية", "icon": "stomach"},
    "verdict": {"verdict": "myth", "statement": "الإبرة دائماً أقوى من الحبة", "text": "أغلب الأدوية الفموية **بنفس الفعالية** إذا انبلعت صح."},
    "points": {"heading": "شوكت تراجع؟", "points": [{"icon": "calendar", "title": "أكثر من 8 أسابيع", "text": "بدون مراجعة السبب"},
               {"icon": "elderly", "title": "كبار السن", "text": "خطر نقص المغنيسيوم أعلى"}, {"icon": "pills", "title": "أدوية ثانية", "text": "مثل **clopidogrel**"}]},
    "levels": {"heading": "حسب الستاتين", "source": "FDA labels · MHRA", "items": [{"name": "Simvastatin", "level": "red", "label": "ممنوع", "text": "يتوقف طول الكورس"},
               {"name": "Atorvastatin", "level": "orange", "label": "تجنّب", "text": "أو ≤ 20 mg"}, {"name": "Rosuvastatin", "level": "green", "label": "يكمل"}]},
    "compare": {"heading": "الصح والغلط", "bad": {"items": ["بعد الأكل", "توقفه فجأة"]}, "good": {"items": ["قبل الفطور بنص ساعة", "تدريجياً مع الطبيب"]}},
    "stat": {"number": "4 g", "label": "الحد الأقصى اليومي للباراسيتامول", "text": "للبالغين الأصحاء — وأقل لمرضى الكبد.", "source": "FDA label"},
    "case": {"patient": "امرأة 72 سنة", "details": ["simvastatin 40 mg", "انوصفلها clarithromycin"], "question": "شنو توصيتك؟"},
    "summary": {"points": ["أقل جرعة لأقصر مدة", "لا توقفه فجأة", "راجع الصيدلي"]},
    "cta": {"refs": ["Freedberg DE, et al. Gastroenterology. 2017;152:706-15. PMID: 28257716"]},
    "drug_card": {"generic": "Metformin", "class": "Biguanide", "icon": "diabetes", "fields": [
        {"label": "الاستخدام", "value": "سكري النوع الثاني"}, {"label": "أشيع عرض", "value": "اضطراب المعدة — يقل مع الأكل"},
        {"label": "تحذير", "value": "راجع وظائف الكلى (eGFR)"}, {"label": "مراقبة", "value": "B12 عند الاستخدام الطويل"}]},
    "table": {"heading": "مقارنة سريعة", "columns": ["الدواء", "الجرعة", "ملاحظة"], "rows": [["Amoxicillin", "500 mg × 3", "مع أو بدون أكل"],
              ["Azithromycin", "500 mg × 1", "3 أيام"], ["Doxycycline", "100 mg × 2", "بعيد عن الحليب"]]},
    "steps": {"heading": "شلون تستخدم البخاخ", "points": [{"title": "رجّ البخاخ"}, {"title": "طلّع النفس كامل"}, {"title": "اضغط واسحب نفس بطيء"}, {"title": "احبس النفس 10 ثواني"}]},
    "timeline": {"heading": "بعد ما تبدي الدواء", "events": [{"when": "أول أسبوع", "title": "غثيان خفيف", "text": "طبيعي ويخف"},
                 {"when": "4 أسابيع", "title": "يبدي التأثير"}, {"when": "3 أشهر", "title": "فحص HbA1c"}]},
    "flow": {"heading": "شلون يصير التداخل؟", "points": [{"icon": "pill", "title": "Clarithromycin"}, {"icon": "liver", "title": "يثبط CYP3A4"},
             {"icon": "blood", "title": "يرتفع تركيز الستاتين"}, {"icon": "warning", "title": "خطر انحلال العضلات"}]},
    "checklist": {"heading": "قبل ما تاخذ أي دواء", "points": ["اقرا الاسم العلمي", "تأكد من الجرعة", "اسأل عن التداخلات", "تأكد من تاريخ الانتهاء"]},
    "quote": {"text": "الدواء الصحيح، بالجرعة الصحيحة، للمريض الصحيح، بالوقت الصحيح.", "label": "قاعدة الحقوق الخمسة"},
    "grid": {"heading": "وين تخزن الدواء؟", "points": [{"icon": "sun", "title": "بعيد عن الشمس"}, {"icon": "water", "title": "بعيد عن الرطوبة"},
             {"icon": "child", "title": "بعيد عن الأطفال"}, {"icon": "fever", "title": "أقل من 25°C"}]},
    "redflags": {"points": ["ألم صدر مفاجئ", "ضيق نفس شديد", "تورم الوجه أو اللسان"]},
    "bars": {"heading": "كم تبقى صالحة؟", "max": 28, "items": [{"name": "مثال أ", "value": 7, "label": "7 أيام", "level": "red"},
             {"name": "مثال ب", "value": 14, "value_to": 28, "label": "14–28 يوم"}]},
    "qa": {"heading": "أسئلة تتكرر", "items": [{"q": "أكدر آخذه وأنا صايم؟", "a": "أغلب الأدوية نعم، بس اسأل صيدليك عن التوقيت."},
           {"q": "نسيت جرعة؟", "a": "خذها إذا تذكرت قريب، ولا تضاعف الجرعة."}]},
}
SAMPLES_EN = {
    "cover": {"title": "Clarithromycin", "highlight": "+ Statins", "subtitle": "Which statin can stay?", "icon": "pills"},
    "bars": {"heading": "How many days are enough?", "max": 10, "source": "ATS 2025; ACP 2021", "items": [
        {"name": "Cystitis: TMP-SMX", "value": 3, "label": "3 days"}, {"name": "CAP, nonsevere and stable", "value": 3, "value_to": 5, "label": "3–5 days"},
        {"name": "Strep pharyngitis", "value": 10, "label": "10 days", "level": "orange"}]},
    "drug_card": {"generic": "Warfarin", "class": "Vitamin K antagonist", "icon": "blood", "fields": [
        {"label": "Target", "value": "INR 2–3 for most indications"}, {"label": "Watch", "value": "Antibiotics, azoles, amiodarone"},
        {"label": "Counsel", "value": "Consistent vitamin K intake"}]},
    "table": {"heading": "Renal dosing snapshot", "columns": ["Drug", "CrCl 30–50", "CrCl < 30"],
              "rows": [["Gabapentin", "Reduce", "Reduce further"], ["Metformin", "Max 1 g/day", "Avoid"]]},
    "flow": {"heading": "Mechanism", "points": [{"icon": "pill", "title": "Inhibitor"}, {"icon": "liver", "title": "CYP3A4 blocked"}, {"icon": "warning", "title": "Toxicity"}]},
    "summary": {"points": ["Check the statin", "Prefer azithromycin", "Counsel on muscle pain"]},
    "cta": {"refs": ["Patel AM, et al. Ann Intern Med. 2013;158:869-76. PMID: 23778904"]},
}


def gallery(out_dir: Path):
    from playwright.sync_api import sync_playwright
    out_dir.mkdir(parents=True, exist_ok=True)
    report = []
    with sync_playwright() as p:
        browser = launch(p)
        for lang, samples in (("ar", SAMPLES_AR), ("en", SAMPLES_EN)):
            for fmt_name in ("post", "story"):
                kinds = list(samples)
                for i, k in enumerate(kinds, 1):
                    design = {"series": "clinical" if lang == "en" else "iraqi", "lang": lang}
                    path = out_dir / f"{lang}-{fmt_name}-{i:02d}-{k}.png"
                    fit = _shoot(browser, slide_html(design, dict(samples[k], kind=k), i, len(kinds), fmt_name),
                                 fmt_name, path)
                    report.append(f"{path.name}: scale {fit['scale']}{'  OVERFLOW' if fit['overflow'] else ''}")
        browser.close()
    (out_dir / "report.txt").write_text("\n".join(report) + "\n")
    return report


def main():
    args = sys.argv[1:]
    root = Path(os.environ.get("AGENT_ROOT", HERE.parent))
    if args[:1] == ["--gallery"]:
        for line in gallery(Path(args[1] if len(args) > 1 else "gallery")):
            print(line)
        return
    folders = ([d for d in sorted((root / "posts").iterdir()) if (d / "post.yaml").exists()]
               if args == ["--all"] else [Path(a) for a in args])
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
