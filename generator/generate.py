#!/usr/bin/env python3
"""
مولّد المحتوى الأسبوعي — يكتب المنشورات بـ Claude ويصممها تلقائياً.
Weekly content generator: writes posts with an AI model and renders their slides.\nFree with Google Gemini (GEMINI_API_KEY, free tier); uses Claude instead if ANTHROPIC_API_KEY is set.

    python generator/generate.py week            # next Saturday → Friday (7 posts), skips days that already have a post
    python generator/generate.py week 2026-12-12 # a specific week start
    python generator/generate.py fill            # tomorrow's post only (the daily rhythm)
    python generator/generate.py revise          # rewrite posts the owner asked to edit from Telegram
    python generator/generate.py replace         # write a new post for each day whose post the owner rejected

Every carousel also gets a companion Reel (posts/<folder>-reel/: reel.mp4 + cover.jpg, type reel,
`reel_of: <folder>`), built from its story slides and sent for its own approval on Telegram.

Nothing here publishes anything: generated posts are marked `scientific_review: ai_draft`
and still go through the Telegram approval of agent.py.
"""
import datetime as dt
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent
ROOT = Path(os.environ.get("AGENT_ROOT", HERE.parent))
POSTS = ROOT / "posts"
STATE = ROOT / "state"
TOPICS = Path(os.environ.get("TOPICS_FILE", HERE / "topics.yaml"))
TZ = dt.timezone(dt.timedelta(hours=3))
MODEL = os.environ.get("CLAUDE_MODEL", "").strip() or "claude-opus-5-5"
PUBLISH_TIME = os.environ.get("PUBLISH_TIME", "").strip() or "20:00"
REEL_TIME = os.environ.get("REEL_TIME", "").strip() or "17:00"   # the day's Reel goes out before the carousel

sys.path.insert(0, str(HERE))
import refs  # noqa: E402
import render  # noqa: E402

# Python weekday: Mon=0 … Sun=6
SCHEDULE = {
    5: {"slot": "iraqi", "lang": "ar", "dialect": "iraqi"},       # السبت
    6: {"slot": "clinical", "lang": "en", "dialect": "en"},       # الأحد
    0: {"slot": "msa", "lang": "ar", "dialect": "msa"},           # الاثنين
    1: {"slot": "iraqi", "lang": "ar", "dialect": "iraqi"},       # الثلاثاء
    2: {"slot": "evidence", "lang": "en", "dialect": "en"},       # الأربعاء
    3: {"slot": "safety", "lang": None, "dialect": None},         # الخميس (ar/en alternating)
    4: {"slot": "iraqi", "lang": "ar", "dialect": "iraqi"},       # الجمعة
}
AUDIENCE = {
    "iraqi": "the general Iraqi public (patients, families) — no jargon",
    "msa": "the general Arab public — clear educational Modern Standard Arabic",
    "clinical": "pharmacists, pharmacy and medical students",
    "evidence": "pharmacists, physicians, pharmacy and medical students",
    "safety": "pharmacists and pharmacy students (cases) or the public (safety awareness)",
}
DIALECT_RULE = {
    "iraqi": "Write ALL Arabic text (slides and caption) in natural, friendly IRAQI ARABIC dialect "
             "(e.g. شنو، شلون، هواية، لازم، مو، اكو، ماكو، دزّه). Use the words most Iraqis understand: injection = إبرة (never شكة)، tablet = حباية. Drug names in English.",
    "msa": "Write ALL Arabic text in clear Modern Standard Arabic (الفصحى), simple and warm. Drug names in English.",
    "en": "Write slides in professional English. The caption: first a short English summary, then a short "
          "Arabic (Iraqi-friendly) explanation so local followers engage too.",
    "ar": "Write slides in Arabic (clear, may lean Iraqi for the public; precise terms for professionals). "
          "Drug names in English.",
}

SYSTEM = """You write evidence-based Instagram carousel posts for @up.to.dose_rx, the clinical pharmacy
account of Hassan Ali Al-Hasnawy, a lecturer at an Iraqi College of Pharmacy. The goal: local engagement
plus international scientific credibility.

ACCURACY (most important)
- State only well-established facts consistent with current product labels (FDA/EMA/MHRA), major
  guidelines (WHO, NICE, ADA, ACC/AHA, KDIGO, IDSA…) and standard references (BNF, Lexicomp).
- Never invent a study, statistic, PMID, DOI or guideline recommendation. Cite a specific paper only
  if you are certain it exists, and then give its PMID (format "PMID: 12345678"): every PMID is checked
  automatically against PubMed and a wrong one is reported to the owner. Otherwise cite the
  guideline/label/reference by name and year. Put the references in the cta slide `refs` (2–5 items).
- Put every claim a pharmacist should double-check before approval in `verify` (doses, numbers,
  contraindications, study results). The owner reviews this list before approving.
- No individual dosing instructions for the public; send them to their pharmacist/doctor when relevant.
- Iraq context matters: many medicines are bought without prescription; summer heat is extreme;
  injections and corticosteroid shots are often overused.

DESIGN (the slides are rendered from your JSON by a fixed template — you only supply text)
- 6 to 9 slides. Slide 1 is ALWAYS kind=cover. The last slide is ALWAYS kind=cta with `refs`.
  The slide before it is usually kind=summary (the save-worthy one).
- Cover: `title` + `highlight` together ≤ 9 words, a hook (question, surprise, myth); `subtitle` ≤ 12 words.
  For series myth, slide 2 should be kind=verdict.
- Max ~30 words per slide. Short lines. Use **bold** for the 1–3 key words of a slide.
- NO emoji anywhere in slide text (the caption may use emoji).
- Mix slide kinds for rhythm (choose what fits the content, 3+ different kinds per post):
  points (3–4 items with icons) · levels (risk cards: items name/level/label/text) · compare (bad vs good)
  · stat (one big number) · case (patient + details + question) · summary · cta (refs)
  · drug_card (generic, class, icon, fields label/value ×3–5) · table (columns + rows, ≤4 rows × ≤3 cols)
  · steps (numbered how-to points) · timeline (events when/title/text) · flow (mechanism chain, 3–4 points)
  · checklist (points) · quote (text + label: a clinical pearl) · grid (4 points with icons)
  · redflags (points + action: when to go to the emergency department) · qa (items q/a, 2–3)
- Icons must come from the enum (medical icon set): choose ones that mean something for the item.
- Put a short `source` footnote on slides that state numbers or recommendations.

CAPTION
- Line 1 is a hook. Then 4–8 short lines with the key message and one practical takeaway, a question
  for comments, "احفظه/شاركه" call to action, the disclaimer line, a "📚 المصادر" list, and 6–10 hashtags
  (mix Arabic + English, always include #صيدلة_سريرية or #ClinicalPharmacy). Max 1900 characters.
"""

SLIDE_SCHEMA = {
    "type": "object",
    "properties": {
        "kind": {"type": "string", "enum": list(render.KINDS)},
        "badge": {"type": "string"}, "title": {"type": "string"}, "highlight": {"type": "string"},
        "subtitle": {"type": "string"}, "text": {"type": "string"}, "heading": {"type": "string"},
        "icon": {"type": "string", "enum": render.ICONS},
        "numbered": {"type": "boolean"},
        "points": {"type": "array", "items": {"anyOf": [
            {"type": "string"},
            {"type": "object", "properties": {
                "icon": {"type": "string", "enum": render.ICONS},
                "title": {"type": "string"}, "text": {"type": "string"}}, "required": ["title"]}]}},
        "items": {"type": "array", "description": "levels: name/level/label/text · qa: q/a",
                  "items": {"type": "object", "properties": {
                      "name": {"type": "string"}, "level": {"type": "string", "enum": list(render.LEVEL)},
                      "label": {"type": "string"}, "text": {"type": "string"},
                      "q": {"type": "string"}, "a": {"type": "string"}}}},
        "bad": {"type": "object", "properties": {"title": {"type": "string"},
                                                 "items": {"type": "array", "items": {"type": "string"}}}},
        "good": {"type": "object", "properties": {"title": {"type": "string"},
                                                  "items": {"type": "array", "items": {"type": "string"}}}},
        "verdict": {"type": "string", "enum": ["myth", "fact", "partly"]},
        "statement": {"type": "string"},
        "number": {"type": "string"}, "label": {"type": "string"},
        "patient": {"type": "string"}, "details": {"type": "array", "items": {"type": "string"}},
        "question": {"type": "string"},
        "refs": {"type": "array", "items": {"type": "string"}},
        "source": {"type": "string"},
        "generic": {"type": "string"}, "class": {"type": "string"},
        "fields": {"type": "array", "items": {"type": "object", "properties": {
            "label": {"type": "string"}, "value": {"type": "string"}}, "required": ["label", "value"]}},
        "columns": {"type": "array", "items": {"type": "string"}},
        "rows": {"type": "array", "items": {"type": "array", "items": {"type": "string"}}},
        "events": {"type": "array", "items": {"type": "object", "properties": {
            "when": {"type": "string"}, "title": {"type": "string"}, "text": {"type": "string"}}, "required": ["when", "title"]}},
        "action": {"type": "string"},
    },
    "required": ["kind"],
}
POST_TOOL = {
    "name": "submit_post",
    "description": "Submit the finished Instagram carousel post.",
    "input_schema": {
        "type": "object",
        "properties": {
            "title": {"type": "string", "description": "short internal title"},
            "slug": {"type": "string", "description": "2-5 lowercase English words joined by hyphens"},
            "series": {"type": "string", "enum": list(render.SERIES)},
            "lang": {"type": "string", "enum": ["ar", "en"]},
            "slides": {"type": "array", "items": SLIDE_SCHEMA, "minItems": 6, "maxItems": 9},
            "caption": {"type": "string"},
            "verify": {"type": "array", "items": {"type": "string"},
                       "description": "claims the pharmacist must double-check before approving"},
        },
        "required": ["title", "slug", "series", "lang", "slides", "caption", "verify"],
    },
}


def log(msg):
    print(f"[{dt.datetime.now(TZ):%Y-%m-%d %H:%M}] {msg}", flush=True)


# ---------------------------------------------------------------- state
def load_state():
    f = STATE / "generator.json"
    return json.loads(f.read_text(encoding="utf-8")) if f.exists() else {"used": [], "titles": []}


def save_state(st):
    STATE.mkdir(exist_ok=True)
    (STATE / "generator.json").write_text(json.dumps(st, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def existing_titles():
    out = []
    for d in sorted(POSTS.glob("*/post.yaml")):
        try:
            meta = yaml.safe_load(d.read_text(encoding="utf-8")) or {}
            if not meta.get("reel_of"):  # a Reel repeats its carousel's title
                out.append(str(meta.get("title", "")))
        except yaml.YAMLError:
            pass
    return out


def pick_topic(slot, st):
    bank = (yaml.safe_load(TOPICS.read_text(encoding="utf-8")) or {}) if TOPICS.exists() else {}
    for t in bank.get(slot) or []:
        t = t if isinstance(t, dict) else {"topic": str(t)}
        if t["topic"] not in st["used"]:
            return t
    return None


# ---------------------------------------------------------------- Claude
def ask_claude(user_msg):
    """Claude if ANTHROPIC_API_KEY is set (paid), otherwise Google Gemini's free tier (GEMINI_API_KEY)."""
    if os.environ.get("ANTHROPIC_API_KEY", "").strip():
        return _ask_anthropic(user_msg)
    if os.environ.get("GEMINI_API_KEY", "").strip():
        return _ask_gemini(user_msg)
    raise RuntimeError("أضف السر GEMINI_API_KEY (مجاني من aistudio.google.com)")


def _ask_anthropic(user_msg):
    import anthropic
    client = anthropic.Anthropic()
    resp = client.messages.create(
        model=MODEL, max_tokens=8000, system=SYSTEM,
        tools=[POST_TOOL], tool_choice={"type": "tool", "name": "submit_post"},
        messages=[{"role": "user", "content": user_msg}])
    for block in resp.content:
        if block.type == "tool_use":
            return block.input
    raise RuntimeError("Claude لم يرجع منشوراً")


GEMINI_API = "https://generativelanguage.googleapis.com/v1beta"
_GEMINI_MODEL = None
_GEMINI_MODELS = None


def gemini_models():
    """Candidate models, best first: GEMINI_MODEL if set, then stable Flash, then Flash-Lite (names change often)."""
    global _GEMINI_MODELS
    if _GEMINI_MODELS:
        return _GEMINI_MODELS
    forced = os.environ.get("GEMINI_MODEL", "").strip()
    import requests
    r = requests.get(f"{GEMINI_API}/models", params={"key": os.environ["GEMINI_API_KEY"], "pageSize": 1000},
                     timeout=60)
    r.raise_for_status()
    names = [m["name"] for m in r.json().get("models", [])
             if "generateContent" in m.get("supportedGenerationMethods", [])]

    def score(n):
        base = n.split("/")[-1]
        m = re.fullmatch(r"gemini-(\d+(?:\.\d+)?)-flash(-lite)?(-preview[\w-]*|-\d{3})?", base)
        if m:
            ver = float(m.group(1))
            return (0 if m.group(2) else 1, 0 if m.group(3) and "preview" in m.group(3) else 1, ver)
        if base in ("gemini-flash-latest", "gemini-flash-lite-latest"):
            return (0 if "lite" in base else 1, 0, 0)  # aliases: last resort within their group
        return None
    scored = [(score(n), n) for n in names]
    ranked = [n for sc, n in sorted((x for x in scored if x[0] is not None), reverse=True)]
    if forced:
        forced = forced if forced.startswith("models/") else f"models/{forced}"
        ranked = [forced] + [n for n in ranked if n != forced]
    if not ranked:
        raise RuntimeError(f"ما لكيت نموذج Gemini Flash مناسب: {names[:10]}")
    _GEMINI_MODELS = ranked[:5]
    log("Gemini models: " + ", ".join(m.split("/")[-1] for m in _GEMINI_MODELS))
    return _GEMINI_MODELS


def _ask_gemini(user_msg):
    """Free tier: on overload (503) or quota (429) move on to the next model instead of waiting long."""
    global _GEMINI_MODEL
    import time
    import requests
    schema = json.dumps(POST_TOOL["input_schema"], ensure_ascii=False)
    prompt = (user_msg + "\n\nReturn ONLY one JSON object (no markdown) that matches this JSON schema:\n" + schema)
    body = {
        "systemInstruction": {"parts": [{"text": SYSTEM}]},
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "generationConfig": {"responseMimeType": "application/json", "temperature": 0.4,
                             "maxOutputTokens": 16000},
    }
    errors = []
    models = gemini_models()
    if _GEMINI_MODEL in models:  # keep using the model that worked last
        models = [_GEMINI_MODEL] + [m for m in models if m != _GEMINI_MODEL]
    for model in models:
        for attempt in range(2):
            try:
                r = requests.post(f"{GEMINI_API}/{model}:generateContent",
                                  params={"key": os.environ["GEMINI_API_KEY"]}, json=body, timeout=150)
            except requests.RequestException as ex:
                log(f"Gemini {model.split('/')[-1]}: {type(ex).__name__}")
                r = type("R", (), {"status_code": 503, "text": str(ex)})()
            if r.status_code in (500, 503) and attempt == 0:  # noqa: SIM102
                time.sleep(20)
                continue
            break
        if r.status_code == 404:  # model retired
            errors.append(f"{model.split('/')[-1]}: 404")
            continue
        if r.status_code in (429, 500, 503):
            errors.append(f"{model.split('/')[-1]}: {r.status_code}")
            log(f"Gemini {model.split('/')[-1]} HTTP {r.status_code} → next model")
            continue
        if r.status_code >= 400:
            raise RuntimeError(f"Gemini {r.status_code}: {r.text[:300]}")
        _GEMINI_MODEL = model
        break
    else:
        raise RuntimeError("كل نماذج Gemini المجانية مشغولة أو خلص حدها اليومي: " + ", ".join(errors))
    try:
        parts = r.json()["candidates"][0]["content"]["parts"]
    except (ValueError, KeyError, IndexError):
        raise RuntimeError(f"Gemini رد غير متوقع: {r.text[:300]!r}")
    text = "".join(p.get("text", "") for p in parts if not p.get("thought")).strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text)
    data = json.loads(text)
    missing = [k for k in POST_TOOL["input_schema"]["required"] if k not in data]
    slides = data.get("slides") or []
    bad = [s.get("kind") for s in slides if s.get("kind") not in render.KINDS]
    if missing or len(slides) < 3 or bad:
        raise RuntimeError(f"منشور ناقص من Gemini: {missing or bad or 'شرائح قليلة'}")
    if data.get("series") not in render.SERIES:
        data["series"] = "clinical"
    return data


def model_name():
    if os.environ.get("ANTHROPIC_API_KEY", "").strip():
        return MODEL
    return (_GEMINI_MODEL or "gemini").split("/")[-1]


def brief(day, cfg, topic, recent):
    lang = topic.get("lang") or cfg["lang"] or "ar"
    dialect = cfg["dialect"] or lang
    if cfg["slot"] == "safety":
        dialect = lang
    lines = [f"Publish date: {day:%A %Y-%m-%d}.",
             f"Slot: {cfg['slot']}. Audience: {AUDIENCE[cfg['slot']]}.",
             f"Slide language: {lang}. {DIALECT_RULE[dialect]}"]
    if topic.get("topic"):
        lines.append(f"Topic: {topic['topic']}")
        if topic.get("series"):
            lines.append(f"Series (template): {topic['series']}")
        if topic.get("notes"):
            lines.append(f"Notes from the owner: {topic['notes']}")
    else:
        lines.append("The topic bank is empty for this slot: choose a fresh, useful, high-engagement topic "
                     "that fits the slot and is NOT a repeat of the recent posts below.")
    if recent:
        lines.append("Recent posts (do not repeat): " + " | ".join(recent[-30:]))
    return "\n".join(lines)


# ---------------------------------------------------------------- writing posts
def slugify(text):
    s = re.sub(r"[^a-z0-9]+", "-", str(text).lower()).strip("-")
    return "-".join(s.split("-")[:6]) or "post"


def write_post(folder: Path, data, publish_at, extra=None, ref_check=None):
    folder.mkdir(parents=True, exist_ok=True)
    verify = list(data.get("verify") or [])
    if ref_check:
        verify += [f"المرجع: {line}" for line in refs.summary_lines(ref_check)
                   if not line.startswith(refs.ICON["ok"])]
    meta = {
        "title": data["title"],
        "type": "carousel",
        "media": [],
        "publish_at": publish_at,
        "audience": extra.get("audience", "") if extra else "",
        "pillar": data["series"],
        "scientific_review": "ai_draft",
        "generated_by": model_name(),
        "verify": verify,
        "ref_check": ref_check or [],
        "caption": normalise_caption(data["caption"], data["series"], data["lang"]),
        "design": {"series": data["series"], "lang": data["lang"], "slides": data["slides"]},
    }
    if extra:
        meta.update({k: v for k, v in extra.items() if k != "audience"})
    (folder / "post.yaml").write_text(
        yaml.safe_dump(meta, allow_unicode=True, sort_keys=False, width=1000), encoding="utf-8")


def post_refs(data):
    return [r for s in data.get("slides") or [] if s.get("kind") == "cta" for r in s.get("refs") or []]


HASHTAG = re.compile(r"#[\w\u0600-\u06FF_]+")


def normalise_caption(caption, series, lang):
    """Keep the model's hashtags, add the brand ones from brand.yaml, de-duplicate, max 12, one line at the end."""
    tags_cfg = render.BRAND.get("hashtags") or {}
    found = HASHTAG.findall(caption)
    body = HASHTAG.sub("", caption)
    body = "\n".join(line.rstrip() for line in body.strip().splitlines()).strip()
    body = re.sub(r"\n{3,}", "\n\n", body)
    wanted = (tags_cfg.get("always") or []) + ((tags_cfg.get("series") or {}).get(series) or []) + found \
        + (tags_cfg.get(lang) or []) + (tags_cfg.get("en" if lang == "ar" else "ar") or [])[:2]
    seen, tags = set(), []
    for t in wanted:
        k = t.lower()
        if k not in seen:
            seen.add(k)
            tags.append(t)
    caption = f"{body}\n\n{' '.join(tags[:12])}\n"
    return caption[:2150]


def produce(folder, browser, user_msg, publish_at, extra, data=None):
    """Ask → verify references → write → render (+ one shortening retry) → send exports. Returns (data, problems)."""
    data = data or ask_claude(user_msg)
    check = refs.check_all(post_refs(data))
    if refs.has_errors(check):
        bad = "; ".join(f"{r['ref']} ({r['note']})" for r in check if r["status"] in ("bad", "mismatch"))
        log(f"{folder.name}: wrong references → asking for a fix")
        data = ask_claude(user_msg + "\n\nThese references failed the PubMed/Crossref check: " + bad +
                          ". Fix them (correct PMID) or replace them with guideline/label references.")
        check = refs.check_all(post_refs(data))
    write_post(folder, data, publish_at, extra, check)
    problems = render.render_post(folder, browser)
    if problems:
        log(f"{folder.name}: {problems} — asking for shorter text")
        data = ask_claude(user_msg + "\n\nYour previous draft overflowed the slide template: "
                          + "; ".join(problems) + ". Write it again with clearly shorter slide text.")
        check = refs.check_all(post_refs(data))
        write_post(folder, data, publish_at, extra, check)
        problems = render.render_post(folder, browser)
    make_reel_post(folder)
    send_exports(folder, data["title"])
    return data, problems


def reel_folder(folder: Path) -> Path:
    return folder.with_name(folder.name + "-reel")


def make_reel_post(folder: Path):
    """Companion Reel for a carousel: posts/<folder>-reel/ with the MP4 the renderer made from the story
    slides. It is a normal `reel` post for agent.py, so it gets its own Telegram approval before publishing.
    Returns the Reel folder, or None (reels disabled, no ffmpeg, or the Reel is already out)."""
    cfg = render.BRAND.get("reel") or {}
    mp4 = folder / "export" / f"{folder.name}-reel.mp4"
    target = reel_folder(folder)
    if not cfg.get("enabled", True) or not mp4.exists():
        return None
    status_file = target / "status.json"
    if status_file.exists():
        state = json.loads(status_file.read_text(encoding="utf-8")).get("state")
        if state in ("published", "publishing"):
            return None  # never touch a Reel that is already on Instagram
    meta = yaml.safe_load((folder / "post.yaml").read_text(encoding="utf-8")) or {}
    target.mkdir(exist_ok=True)
    shutil.copyfile(mp4, target / "reel.mp4")
    story_cover = folder / "export" / "story" / "01.png"
    (target / "cover.jpg").unlink(missing_ok=True)
    if story_cover.exists():  # 9:16 cover for the Reels grid = the story version of the cover slide
        subprocess.run([render.find_ffmpeg(), "-y", "-loglevel", "error", "-i", str(story_cover),
                        "-q:v", "3", str(target / "cover.jpg")])
    day = str(meta.get("publish_at", ""))[:10]
    reel = {
        "title": f"🎬 Reel — {meta.get('title', folder.name)}",
        "type": "reel",
        "media": ["reel.mp4"],
        "publish_at": f"{day} {REEL_TIME}",
        "reel_of": folder.name,
        "audience": meta.get("audience", ""),
        "pillar": meta.get("pillar", ""),
        "scientific_review": meta.get("scientific_review", "ai_draft"),
        "generated_by": meta.get("generated_by", ""),
        "verify": ["نفس محتوى الكاروسيل — راجع قائمة التحقق في معاينته"],
        "caption": meta.get("caption", ""),
    }
    if (target / "cover.jpg").exists():
        reel["cover"] = "cover.jpg"
    (target / "post.yaml").write_text(
        yaml.safe_dump(reel, allow_unicode=True, sort_keys=False, width=1000), encoding="utf-8")
    if status_file.exists():  # rebuilt after an edit: a fresh approval is asked for the new video
        status_file.unlink()
    log(f"reel ready: {target.name}")
    return target


def send_exports(folder, title):
    """Exports are not committed (too big for git): they go to Telegram as files."""
    token, chat = os.environ.get("TELEGRAM_BOT_TOKEN", ""), os.environ.get("TELEGRAM_CHAT_ID", "")
    exp = folder / "export"
    if not (token and chat and exp.exists()):
        return
    import requests
    for f in sorted(exp.glob("*.zip")):  # the Reel comes separately, as its own post for approval
        if f.stat().st_size > 49 * 1024 * 1024:
            continue
        label = "📦 ZIP"
        try:
            with open(f, "rb") as fh:
                requests.post(f"https://api.telegram.org/bot{token}/sendDocument", timeout=120,
                              data={"chat_id": chat, "caption": f"{label} — {title}"[:1000]},
                              files={"document": (f.name, fh)})
        except requests.RequestException as ex:
            log(f"telegram export failed: {ex}")


def telegram(text):
    token, chat = os.environ.get("TELEGRAM_BOT_TOKEN", ""), os.environ.get("TELEGRAM_CHAT_ID", "")
    if not (token and chat):
        return
    import requests
    try:
        requests.post(f"https://api.telegram.org/bot{token}/sendMessage",
                      data={"chat_id": chat, "text": text[:4096]}, timeout=30)
    except requests.RequestException as ex:
        log(f"telegram notify failed: {ex}")


def next_saturday(today):
    return today + dt.timedelta(days=(5 - today.weekday()) % 7 or 7)


def generate_day(day, st, recent, browser, note=""):
    """Write + design the post for one date. Returns (line for Telegram, error)."""
    cfg = SCHEDULE[day.weekday()]
    topic = pick_topic(cfg["slot"], st) or {}
    if cfg["slot"] == "safety" and not topic.get("lang"):
        topic["lang"] = "ar" if day.isocalendar()[1] % 2 else "en"
    msg = brief(day, cfg, topic, recent)
    if note:
        msg += "\n" + note
    publish_at = f"{day:%Y-%m-%d} {PUBLISH_TIME}"
    extra = {"audience": AUDIENCE[cfg["slot"]], "slot": cfg["slot"]}
    try:
        data = ask_claude(msg)
        folder = POSTS / f"{day:%Y-%m-%d}-{slugify(data.get('slug') or data['title'])}"
        data, problems = produce(folder, browser, msg, publish_at, extra, data)
    except Exception as ex:  # noqa: BLE001 — one bad day must not stop the others
        log(f"FAILED {day}: {ex}")
        return None, f"{day:%a %m-%d}: {str(ex)[:150]}"
    if topic.get("topic"):
        st["used"].append(topic["topic"])
    st.setdefault("titles", []).append(data["title"])
    recent.append(data["title"])
    save_state(st)
    log(f"generated {folder.name}")
    return f"• {day:%a %m-%d} — {data['title']}" + (" ⚠️ نص طويل" if problems else ""), None


def has_post(day):
    return any(POSTS.glob(f"{day:%Y-%m-%d}-*/post.yaml"))


def cmd_week(start=None, browser=None):
    today = dt.datetime.now(TZ).date()
    start = dt.date.fromisoformat(start) if start else next_saturday(today)
    st = load_state()
    recent = existing_titles() + st.get("titles", [])
    made, skipped, failed = [], [], []
    for i in range(7):
        day = start + dt.timedelta(days=i)
        if has_post(day):
            skipped.append(f"{day:%a %m-%d}")
            continue
        line, err = generate_day(day, st, recent, browser)
        (made.append(line) if line else failed.append(err))
    text = f"🗓 منشورات الأسبوع ({start:%m-%d} → {start + dt.timedelta(days=6):%m-%d})\n"
    text += "\n".join(made) if made else "لم يُولَّد شيء جديد."
    if failed:
        text += ("\n\n⏳ أيام ما انكتبت لأن نماذج Gemini المجانية مشغولة — راح أكملها تلقائياً خلال الساعات الجاية:\n"
                 + "\n".join(f"• {f.split(':')[0]}" for f in failed))
    if made:
        text += "\n\nالمعاينات توصلك للموافقة خلال دقائق. راجع قائمة «تحقق قبل الموافقة» بكل منشور."
    telegram(text)
    return True


FILL_HORIZON = 1  # daily rhythm: only tomorrow's post is written, one day ahead
# (the hourly schedule starts it from 10:00 Baghdad — see needs_work.py; /generate runs it any time)


def missing_days(horizon=FILL_HORIZON):
    today = dt.datetime.now(TZ).date()
    return [d for d in (today + dt.timedelta(days=i) for i in range(1, horizon + 1)) if not has_post(d)]


def cmd_fill(browser=None, max_posts=1):
    """Daily: write tomorrow's post (one post a day, sent alone for approval). Retries hourly if Gemini is busy."""
    days = missing_days()[:max_posts]
    if not days:
        return True
    st = load_state()
    recent = existing_titles() + st.get("titles", [])
    made = []
    for day in days:
        line, err = generate_day(day, st, recent, browser)
        if line:
            made.append(line)
        elif "مشغولة" in (err or "") or "429" in (err or "") or "503" in (err or ""):
            break  # the free models are busy now: try again next hour
    if made:
        telegram("📝 منشور باجر جاهز:\n" + "\n".join(made) + "\n\nالمعاينة توصلك للموافقة خلال دقائق.")
    return True


REJECTED = POSTS / "_rejected"  # rejected posts are kept here (outside the publishing queue) once replaced


def rejected_to_replace(today=None):
    """Posts the owner rejected (❌ on Telegram) whose publish day is today or later: each needs a replacement."""
    today = today or dt.datetime.now(TZ).date()
    out = []
    for status_file in sorted(POSTS.glob("*/status.json")):
        try:
            status = json.loads(status_file.read_text(encoding="utf-8"))
            meta = yaml.safe_load((status_file.parent / "post.yaml").read_text(encoding="utf-8")) or {}
            day = dt.date.fromisoformat(str(meta.get("publish_at", ""))[:10])
        except (ValueError, OSError, yaml.YAMLError):
            continue
        if meta.get("reel_of"):
            continue  # a skipped Reel needs no replacement: the day still has its carousel
        # an "error" means the generator itself gave up on it (e.g. a hand-designed post): leave those alone
        if status.get("state") == "rejected" and not status.get("error") and day >= today:
            out.append((status_file.parent, meta, day))
    return out


def cmd_replace(browser=None):
    """Write a new post, on a different topic, for each day whose post the owner rejected. Sent for approval as usual."""
    todo = rejected_to_replace()
    if not todo:
        return 0
    st = load_state()
    recent = existing_titles() + st.get("titles", [])
    done = 0
    for folder, meta, day in todo:
        old = str(meta.get("title", folder.name))
        note = (f"The owner REJECTED the earlier post for this day («{old}»). Write a replacement on a clearly "
                f"DIFFERENT topic that still fits this slot, and do not reuse that title or angle.")
        line, err = generate_day(day, st, recent, browser, note=note)
        if not line:
            log(f"replace failed {folder.name}: {err}")
            if "مشغولة" in (err or "") or "429" in (err or "") or "503" in (err or ""):
                break  # the free models are busy now: the hourly run tries again
            continue
        REJECTED.mkdir(exist_ok=True)
        for old_dir in (folder, reel_folder(folder)):  # the rejected post's Reel goes with it
            if not old_dir.exists():
                continue
            target = REJECTED / old_dir.name
            if target.exists():
                shutil.rmtree(target)
            shutil.move(str(old_dir), str(target))
        telegram(f"🔁 منشور بديل عن «{old}»:\n{line}\n\nالمعاينة توصلك للموافقة خلال دقائق.")
        done += 1
        log(f"replaced {folder.name}")
    return done


def cmd_revise(browser=None):
    done = 0
    for status_file in sorted(POSTS.glob("*/status.json")):
        status = json.loads(status_file.read_text(encoding="utf-8"))
        if status.get("state") != "revision_requested":
            continue
        folder = status_file.parent
        meta = yaml.safe_load((folder / "post.yaml").read_text(encoding="utf-8")) or {}
        note = status.get("revision_note", "")
        previous = {"title": meta.get("title"), "series": (meta.get("design") or {}).get("series"),
                    "lang": (meta.get("design") or {}).get("lang"),
                    "slides": (meta.get("design") or {}).get("slides"), "caption": meta.get("caption")}
        msg = ("Revise this post according to the owner's request. Keep everything that the request does not "
               "touch. Keep the same slug.\n\nOWNER'S REQUEST:\n" + note +
               "\n\nCURRENT POST (JSON):\n" + json.dumps(previous, ensure_ascii=False))
        if not meta.get("design"):
            status.update(state="rejected", error="هذا المنشور مصمم يدوياً — عدّله بنفسك")
            status_file.write_text(json.dumps(status, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            telegram(f"⚠️ «{meta.get('title')}» مصمم يدوياً، ما أكدر أعدله آلياً.")
            continue
        extra = {k: meta[k] for k in ("audience", "slot") if k in meta}
        try:
            produce(folder, browser, msg, str(meta.get("publish_at")), extra)
        except Exception as ex:  # noqa: BLE001
            log(f"revise failed {folder.name}: {ex}")
            telegram(f"❌ ما كدرت أعدّل «{meta.get('title')}»: {str(ex)[:300]}")
            continue
        history = status.get("revisions", []) + [{"note": note, "at": dt.datetime.now(TZ).isoformat(timespec="minutes")}]
        status_file.write_text(json.dumps({"state": "new", "revisions": history}, ensure_ascii=False, indent=2) + "\n",
                               encoding="utf-8")
        done += 1
        log(f"revised {folder.name}")
    return done


def main():
    args = sys.argv[1:] or ["week"]
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        browser = render.launch(p)
        try:
            if args[0] == "week":
                ok = cmd_week(args[1] if len(args) > 1 else None, browser)
                cmd_revise(browser)
                sys.exit(0 if ok else 1)
            elif args[0] == "revise":
                cmd_revise(browser)
            elif args[0] == "replace":
                cmd_revise(browser)
                cmd_replace(browser)
            elif args[0] == "fill":
                cmd_revise(browser)
                cmd_replace(browser)
                cmd_fill(browser)
            else:
                sys.exit(f"unknown command {args[0]}")
        finally:
            browser.close()


if __name__ == "__main__":
    main()
