"""End-to-end simulation with fake Telegram + Instagram (no network)."""
import datetime as dt
import importlib
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

from PIL import Image

REPO = Path(__file__).resolve().parent.parent
tmp = Path(tempfile.mkdtemp())
os.environ.update(AGENT_ROOT=str(tmp), TELEGRAM_BOT_TOKEN="t", TELEGRAM_CHAT_ID="42",
                  IG_ACCESS_TOKEN="x", IG_USER_ID="999", MEDIA_BASE_URL="https://example.org/repo")
sys.path.insert(0, str(REPO / "agent"))
agent = importlib.import_module("agent")
agent.time.sleep = lambda s: None

# --- build a post from the example
src = REPO / "examples" / "2026-12-05-example-carousel"
post_dir = tmp / "posts" / "2026-12-05-cold-antibiotics"
shutil.copytree(src, post_dir)
(post_dir / "slides").mkdir()
for i in (1, 2):
    Image.new("RGB", (1080, 1350), (11, 31, 51)).save(post_dir / f"slides/0{i}.jpg", "JPEG")
past = (dt.datetime.now(agent.TZ) - dt.timedelta(minutes=5)).strftime("%Y-%m-%d %H:%M")
yaml_path = post_dir / "post.yaml"
yaml_path.write_text(yaml_path.read_text(encoding="utf-8")
                     .replace('"2026-12-05 19:00"', f'"{past}"'), encoding="utf-8")


class FakeTG(agent.Telegram):
    def __init__(self):
        self.token, self.chat, self.sent, self.updates, self.n = "t", "42", [], [], 100

    def call(self, method, files=None, **p):
        self.sent.append((method, p))
        if method == "getUpdates":
            u, self.updates = self.updates, []
            return u
        self.n += 1
        return {"message_id": self.n}

    def tap(self, data, user=42):
        msg_id = [p for m, p in self.sent if m == "sendMessage" and "reply_markup" in p][-1]
        self.updates.append({"update_id": len(self.sent) + 1, "callback_query": {
            "id": "cb", "from": {"id": user}, "data": data, "message": {"message_id": self.n}}})


class FakeIG:
    def __init__(self):
        self.calls = []

    def publish(self, post):
        self.calls.append([post.media_url(m) for m in post.media])
        return "1789", "https://www.instagram.com/p/FAKE/"


def state():
    return json.loads((post_dir / "status.json").read_text())["state"]


tg, ig = FakeTG(), FakeIG()

# 1. review blocked until scientific_review is verified
agent.cmd_review(tg)
assert state() == "draft", state()
assert not [m for m, _ in tg.sent if m == "sendMessage"]
print("1 ✓ unverified post stays draft, nothing sent")

yaml_path.write_text(yaml_path.read_text(encoding="utf-8")
                     .replace("scientific_review: pending", "scientific_review: verified"), encoding="utf-8")
agent.cmd_review(tg)
assert state() == "awaiting_approval"
assert any(m == "sendMediaGroup" for m, _ in tg.sent)
print("2 ✓ verified post sent to Telegram with slides + buttons")

# 3. publish does nothing without approval
agent.cmd_publish(tg, ig)
assert not ig.calls and state() == "awaiting_approval"
print("3 ✓ nothing published without approval")

# 4. a stranger cannot approve
h = json.loads((post_dir / "status.json").read_text())["hash"][:16]
tg.tap(f"ok:{h}", user=7)
agent.cmd_poll(tg)
assert state() == "awaiting_approval"
print("4 ✓ tap from another user ignored")

# 5. owner approves, then edits caption → approval cancelled
tg.tap(f"ok:{h}")
agent.cmd_poll(tg)
assert state() == "approved"
yaml_path.write_text(yaml_path.read_text(encoding="utf-8") + "\n#تعديل\n", encoding="utf-8")
agent.cmd_publish(tg, ig)
assert not ig.calls
agent.cmd_review(tg)
assert state() == "awaiting_approval"
assert "تغيّر المحتوى" in [p for m, p in tg.sent if m == "sendMessage"][-1]["text"]
print("5 ✓ edit after approval cancels it and asks again")

# 6. approve new version → published
h = json.loads((post_dir / "status.json").read_text())["hash"][:16]
tg.tap(f"ok:{h}")
agent.cmd_poll(tg)
agent.cmd_publish(tg, ig)
assert state() == "published" and len(ig.calls) == 1
assert ig.calls[0][0] == "https://example.org/repo/posts/2026-12-05-cold-antibiotics/slides/01.jpg"
print("6 ✓ approved post published once, media URLs correct")

# 7. no second publish
agent.cmd_publish(tg, ig)
agent.cmd_review(tg)
assert len(ig.calls) == 1
print("7 ✓ never published twice")

# 8. interrupted publish is not retried automatically
s = json.loads((post_dir / "status.json").read_text())
s["state"] = "publishing"
(post_dir / "status.json").write_text(json.dumps(s))
agent.cmd_publish(tg, ig)
assert state() == "failed" and len(ig.calls) == 1
print("8 ✓ interrupted publish marked failed, owner asked to check")

# 9. real Instagram class builds the right carousel calls
reqs = []


class R:
    def __init__(self, body):
        self.status_code, self._b, self.text = 200, body, ""

    def json(self):
        return self._b


def fake_post(url, data=None, timeout=None):
    reqs.append(("POST", url, dict(data)))
    return R({"id": f"c{len(reqs)}"})


def fake_get(url, params=None, timeout=None):
    if params.get("fields") == "permalink":
        return R({"permalink": "https://www.instagram.com/p/X/"})
    return R({"status_code": "FINISHED"})


agent.requests.post, agent.requests.get = fake_post, fake_get
p = agent.Post(post_dir)
mid, link = agent.Instagram().publish(p)
kinds = [(u.rsplit("/", 1)[1], d.get("media_type"), d.get("is_carousel_item")) for _, u, d in reqs]
assert kinds == [("media", None, "true"), ("media", None, "true"),
                 ("media", "CAROUSEL", None), ("media_publish", None, None)], kinds
assert reqs[2][2]["children"] == "c1,c2" and reqs[3][2]["creation_id"] == "c3"
assert all(u.startswith("https://graph.facebook.com/v25.0/999/") for _, u, _ in reqs)
print("9 ✓ Instagram carousel API sequence correct")
# 10. stale tap: Telegram refuses to answer it, agent must not crash and must confirm
class StaleTG(FakeTG):
    def call(self, method, files=None, **p):
        if method == "answerCallbackQuery":
            raise RuntimeError("Bad Request: query is too old")
        return super().call(method, files, **p)
st = StaleTG()
s2 = json.loads((post_dir / "status.json").read_text()); s2["state"] = "approved"; s2.pop("confirm_sent", None)
(post_dir / "status.json").write_text(json.dumps(s2))
st.sent.append(("sendMessage", {"reply_markup": 1}))
st.tap(f"ok:{s2['hash'][:16]}")
agent.cmd_poll(st)
assert any("تمت الموافقة" in p.get("text", "") for m, p in st.sent if m == "sendMessage")
print("10 ✓ stale tap answered gracefully, confirmation still sent")
n_before = sum(1 for m, p in st.sent if m == "sendMessage" and "تمت الموافقة" in p.get("text", ""))
st.tap(f"ok:{s2['hash'][:16]}"); st.tap(f"ok:{s2['hash'][:16]}")
agent.cmd_poll(st)
n_after = sum(1 for m, p in st.sent if m == "sendMessage" and "تمت الموافقة" in p.get("text", ""))
assert n_after == n_before, (n_before, n_after)
print("11 ✓ repeated taps confirmed only once")

# 12. a Reply on the preview (without tapping ✏️) becomes an edit request; stray text gets an answer
agent.dispatch_generator = lambda mode: True
s3 = json.loads((post_dir / "status.json").read_text())
s3.update(state="awaiting_approval", telegram_message_id=555)
(post_dir / "status.json").write_text(json.dumps(s3))
yaml_path.write_text(yaml_path.read_text(encoding="utf-8") + "\ndesign: {template: x}\n", encoding="utf-8")
def text(t, reply_to=None, uid=len(st.sent) + 1000):
    m = {"message_id": 900, "chat": {"id": 42}, "text": t}
    if reply_to:
        m["reply_to_message"] = {"message_id": reply_to}
    st.updates.append({"update_id": uid, "message": m})
text("بسّط الشريحة 3")
agent.cmd_poll(st)
assert state() == "awaiting_approval"
assert "ما عرفت" in [p for m, p in st.sent if m == "sendMessage"][-1]["text"]
text("بسّط الشريحة 3", reply_to=555, uid=5000)
agent.cmd_poll(st)
s4 = json.loads((post_dir / "status.json").read_text())
assert s4["state"] == "revision_requested" and s4["revision_note"] == "بسّط الشريحة 3", s4
print("12 ✓ Reply on preview starts a revision; unmatched text is answered, not ignored")
print("\nALL TESTS PASSED")
