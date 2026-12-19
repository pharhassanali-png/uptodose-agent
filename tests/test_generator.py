"""Generator + edit-flow simulation with a fake Claude (no network, needs Chromium for rendering)."""
import datetime as dt
import importlib
import json
import os
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
tmp = Path(tempfile.mkdtemp())
(tmp / "posts").mkdir()
os.environ.update(AGENT_ROOT=str(tmp), TELEGRAM_BOT_TOKEN="", TELEGRAM_CHAT_ID="")
sys.path.insert(0, str(REPO / "generator"))
sys.path.insert(0, str(REPO / "agent"))
gen = importlib.import_module("generate")
os.environ.update(TELEGRAM_BOT_TOKEN="t", TELEGRAM_CHAT_ID="42", IG_ACCESS_TOKEN="x", IG_USER_ID="9",
                  MEDIA_BASE_URL="https://example.org/repo")
agent = importlib.import_module("agent")

calls = []


def fake_claude(msg):
    calls.append(msg)
    n = len(calls)
    return {
        "title": f"Test post {n}", "slug": f"test post {n}", "series": "myth", "lang": "ar",
        "caption": "سطر أول\nاحفظه\n#صيدلة_سريرية",
        "verify": ["الرقم في الشريحة 3"],
        "slides": [
            {"kind": "cover", "title": "عنوان", "highlight": "سؤال؟", "subtitle": "سطر فرعي", "icon": "pill"},
            {"kind": "verdict", "verdict": "myth", "statement": "جملة", "text": "شرح **مهم**"},
            {"kind": "points", "heading": "نقاط", "points": [{"icon": "clock", "title": "أ", "text": "ب"}]},
            {"kind": "stat", "number": "8", "label": "أسابيع"},
            {"kind": "summary", "points": ["واحد", "اثنين"]},
            {"kind": "cta", "refs": ["FDA label (2024)"]},
        ],
    }


gen.ask_claude = fake_claude
gen.telegram = lambda text: None
gen.send_exports = lambda folder, title: None
ORIG_CHECK = gen.refs.check_all
gen.refs.check_all = lambda refs: [{"ref": r, "status": "manual", "note": "دليل"} for r in refs]

# an existing post on the Sunday must be skipped
(tmp / "posts" / "2026-12-13-existing").mkdir()
(tmp / "posts" / "2026-12-13-existing" / "post.yaml").write_text("title: existing\n", encoding="utf-8")

from playwright.sync_api import sync_playwright  # noqa: E402

with sync_playwright() as p:
    browser = gen.render.launch(p)
    assert gen.cmd_week("2026-12-12", browser)
    made = sorted(d.name for d in (tmp / "posts").iterdir()
                  if d.name != "2026-12-13-existing" and not d.name.endswith("-reel"))
    assert len(made) == 6, made
    reels = sorted(d.name for d in (tmp / "posts").iterdir() if d.name.endswith("-reel"))
    assert reels == [m + "-reel" for m in made], reels
    assert "Slot: iraqi" in calls[0] and "IRAQI ARABIC" in calls[0]             # Saturday
    assert "Slot: msa" in calls[1] and "Modern Standard Arabic" in calls[1]     # Monday (Sunday skipped)
    assert "Topic: خرافة: الإبرة أقوى" in calls[0]
    st = json.loads((tmp / "state" / "generator.json").read_text(encoding="utf-8"))
    assert len(st["used"]) == 6
    print("1 ✓ week generated: 6 posts, existing day skipped, schedule + topic bank respected")

    post = agent.Post(tmp / "posts" / made[0])
    assert post.errors() == [], post.errors()
    assert len(post.media) == 6 and (post.dir / "slides" / "06.jpg").exists()
    print("2 ✓ slides rendered and post passes validation as ai_draft")

    # the companion Reel: valid reel post, 15–30 s vertical H.264 with an audio track, own approval buttons
    import re as _re
    import subprocess as _sp
    reel = agent.Post(tmp / "posts" / (made[0] + "-reel"))
    assert reel.errors() == [], reel.errors()
    assert reel.type == "reel" and reel.is_companion_reel and reel.meta["reel_of"] == made[0]
    assert str(reel.meta["publish_at"]).endswith(gen.REEL_TIME) and reel.caption == post.caption
    assert (reel.dir / "cover.jpg").exists() and reel.meta["cover"] == "cover.jpg"
    probe = _sp.run([gen.render.find_ffmpeg(), "-i", str(reel.dir / "reel.mp4")], capture_output=True, text=True).stderr
    h_, m_, s_ = _re.search(r"Duration: (\d+):(\d+):([\d.]+)", probe).groups()
    secs = int(h_) * 3600 + int(m_) * 60 + float(s_)
    assert 15 <= secs <= 30.5, secs
    assert "1080x1920" in probe and "h264" in probe and "Audio: aac" in probe, probe
    assert gen.render.reel_timing(10)[0] * 10 - 9 * 0.4 <= 30.01 and gen.render.reel_timing(3)[0] * 3 - 0.8 >= 14.99
    assert gen.existing_titles().count(post.title) == 1  # the Reel does not repeat its title in the prompt
    print(f"2b ✓ Reel made from the slides: {secs:.1f}s, 1080×1920 H.264 + AAC, cover, own reel post")

    # edit flow through Telegram
    from test_flow_helpers import FakeTG  # noqa: E402
    tg = FakeTG()
    agent.load_posts = lambda: [agent.Post(tmp / "posts" / made[0])]
    agent.dispatch_generator = lambda mode: calls.append(f"dispatch:{mode}") or True
    agent.cmd_review(tg)
    text = [p for m, p in tg.sent if m == "sendMessage"][-1]
    assert "تحقق قبل الموافقة" in text["text"] and "الرقم في الشريحة 3" in text["text"]
    assert any(b["callback_data"].startswith("edit:") for row in text["reply_markup"]["inline_keyboard"] for b in row)
    h = json.loads((post.dir / "status.json").read_text())["hash"][:16]
    tg.tap(f"edit:{h}")
    agent.cmd_poll(tg)
    prompt_id = json.loads((post.dir / "status.json").read_text())["note_prompt_id"]
    agent.cmd_review(tg)  # must not resend while waiting for the note
    tg.message("بسّط الشريحة 3", reply_to=prompt_id)
    agent.cmd_poll(tg)
    s = json.loads((post.dir / "status.json").read_text())
    assert s["state"] == "revision_requested" and s["revision_note"] == "بسّط الشريحة 3", s
    assert "dispatch:revise" in calls
    print("3 ✓ ✏️ edit → owner's note saved → generator dispatched")

    assert gen.cmd_revise(browser) == 1
    assert "بسّط الشريحة 3" in calls[-1]
    n_before = len(tg.sent)
    agent.cmd_review(tg)
    assert len(tg.sent) > n_before
    assert "نسخة معدّلة" in [p for m, p in tg.sent if m == "sendMessage"][-1]["text"]
    print("4 ✓ revised post re-rendered and sent again for approval")

    # Reel approval on Telegram: its own buttons; 📲 = send file + caption, never published by the agent
    reel = agent.Post(tmp / "posts" / (made[0] + "-reel"))
    assert not (reel.dir / "status.json").exists()  # rebuilt by the revision → asks again
    agent.load_posts = lambda: [agent.Post(tmp / "posts" / made[0]), agent.Post(reel.dir)]
    n_before = len(tg.sent)
    agent.cmd_review(tg)
    assert any(m == "sendVideo" for m, _ in tg.sent[n_before:])
    rmsg = [p for m, p in tg.sent if m == "sendMessage"][-1]
    datas = [b["callback_data"] for row in rmsg["reply_markup"]["inline_keyboard"] for b in row]
    assert [d.split(":")[0] for d in datas] == ["ok", "no", "man"] and "صوت ترند" in rmsg["text"], datas
    h = json.loads((reel.dir / "status.json").read_text())["hash"][:16]
    tg.tap(f"man:{h}")
    n_before = len(tg.sent)
    agent.cmd_poll(tg)
    assert json.loads((reel.dir / "status.json").read_text())["state"] == "manual"
    assert [m for m, _ in tg.sent[n_before:]].count("sendDocument") == 2  # video + cover
    agent.cmd_review(tg)
    assert json.loads((reel.dir / "status.json").read_text())["state"] == "manual"  # not re-sent
    print("4c ✓ Reel sent for its own approval; 📲 sends the file + caption and keeps it out of auto-publishing")

    # ❌ reject → a replacement for the same day is written and sent for approval
    import datetime as _dt
    future = made[1]
    fpost = agent.Post(tmp / "posts" / future)
    day = str(fpost.meta["publish_at"])[:10]
    agent.now = lambda: _dt.datetime(2026, 12, 12, 9, 0, tzinfo=agent.TZ)
    gen_today = _dt.date(2026, 12, 12)
    freel = tmp / "posts" / (future + "-reel")
    agent.load_posts = lambda: [agent.Post(freel)]
    agent.cmd_review(tg)
    h = json.loads((freel / "status.json").read_text())["hash"][:16]
    tg.tap(f"no:{h}")
    n_calls = len(calls)
    agent.cmd_poll(tg)
    assert json.loads((freel / "status.json").read_text())["state"] == "rejected"
    assert len(calls) == n_calls and gen.rejected_to_replace(gen_today) == []  # skipping a Reel → no replacement
    nw_root = Path(tempfile.mkdtemp())  # needs_work.py (hourly check) must not ask for a replacement either
    nw = nw_root / "posts" / "2099-01-01-x-reel"
    nw.mkdir(parents=True)
    (nw / "post.yaml").write_text('publish_at: "2099-01-01 17:00"\nreel_of: 2099-01-01-x\n', encoding="utf-8")
    (nw / "status.json").write_text('{"state": "rejected"}', encoding="utf-8")
    (nw_root / "posts" / "2099-01-02-y").mkdir()
    (nw_root / "posts" / "2099-01-02-y" / "post.yaml").write_text("title: y\n", encoding="utf-8")
    out = _sp.run([sys.executable, str(REPO / "generator" / "needs_work.py")], capture_output=True, text=True,
                  env={**os.environ, "AGENT_ROOT": str(nw_root)}).stdout.strip()
    assert out != "replace", out
    (freel / "status.json").unlink()  # make the Reel pending again for the carousel-reject check below
    agent.load_posts = lambda: [agent.Post(tmp / "posts" / future), agent.Post(freel)]
    agent.cmd_review(tg)
    h = json.loads((fpost.dir / "status.json").read_text())["hash"][:16]
    tg.tap(f"no:{h}")
    agent.cmd_poll(tg)
    assert json.loads((fpost.dir / "status.json").read_text())["state"] == "rejected"
    assert json.loads((freel / "status.json").read_text())["state"] == "rejected"  # its Reel never goes out alone
    assert calls[-1] == "dispatch:replace"
    assert "بديل" in [p for m, p in tg.sent if m == "sendMessage"][-1]["text"]
    todo = gen.rejected_to_replace(gen_today)
    assert [f.name for f, _, _ in todo] == [future], todo
    orig_rtr = gen.rejected_to_replace
    gen.rejected_to_replace = lambda today=None: orig_rtr(gen_today)
    assert gen.cmd_replace(browser) == 1
    assert "REJECTED" in calls[-1] and fpost.title in calls[-1]
    assert (tmp / "posts" / "_rejected" / future / "post.yaml").exists() and not (tmp / "posts" / future).exists()
    assert (tmp / "posts" / "_rejected" / (future + "-reel")).exists() and not freel.exists()
    new = [d for d in (tmp / "posts").glob(f"{day}-*") if (d / "post.yaml").exists() and not d.name.endswith("-reel")]
    assert len(new) == 1 and new[0].name != future, new
    assert (tmp / "posts" / (new[0].name + "-reel") / "reel.mp4").exists()  # the replacement gets its own Reel
    assert gen.rejected_to_replace(gen_today) == []
    agent.load_posts = lambda: [agent.Post(new[0])]
    n_before = len(tg.sent)
    agent.cmd_review(tg)
    assert len(tg.sent) > n_before  # the replacement goes to Telegram for approval
    # a rejected post whose day has passed is not replaced
    assert gen.rejected_to_replace(_dt.date(2027, 1, 1)) == []
    print("4b ✓ ❌ reject → replacement written for the same day and sent for approval; past days left alone")

# hashtags: brand tags added, duplicates removed, max 12
cap = gen.normalise_caption("سطر\n#صيدلة_سريرية #UpToDose #a #b", "myth", "ar")
tags = cap.strip().splitlines()[-1].split()
assert tags[0] == "#UpToDose" and "#خرافات_طبية" in tags and len(tags) == len(set(t.lower() for t in tags)) <= 12
print("5 ✓ caption hashtags normalised")

# reference checker with fake PubMed / Crossref answers
import refs  # noqa: E402


class R:
    def __init__(self, code, body):
        self.status_code, self._b = code, body

    def json(self):
        return self._b


def fake_get(url, **p):
    if "esummary" in url:
        good = {"title": "Statin toxicity from macrolide antibiotic coprescription", "pubdate": "2013 Jun 18",
                "sortfirstauthor": "Patel AM"}
        return R(200, {"result": {p["id"]: good if p["id"] == "23778904" else {"error": "cannot get document summary"}}})
    if "crossref" in url:
        return R(404 if "bad" in url else 200, {"message": {"title": ["A paper"]}})
    return R(200, {"esearchresult": {"idlist": []}})


refs._get = fake_get
refs.check_all = ORIG_CHECK
refs.time.sleep = lambda s: None
res = refs.check_all(["Patel AM, et al. Ann Intern Med. 2013;158:869-76. PMID: 23778904",
                      "Smith J, et al. 2019. PMID: 11111111",
                      "Jones B, et al. Lancet. 2015. PMID: 23778904",
                      "doi:10.1000/bad.doi", "NICE NG28 (2022)"])
assert [r["status"] for r in res] == ["ok", "bad", "mismatch", "bad", "manual"], res
assert refs.has_errors(res)
print("6 ✓ references: real PMID ok, fake PMID / wrong author / dead DOI flagged, guideline left for review")

print("all generator tests passed")
