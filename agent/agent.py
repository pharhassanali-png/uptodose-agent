#!/usr/bin/env python3
"""
وكيل نشر إنستغرام مع موافقة بشرية عبر تيليغرام.
Instagram publishing agent with human approval via Telegram.

Commands:
  validate   check every post folder (run before pushing a new post)
  poll       read approve / reject / retry taps from Telegram
  review     send new or changed posts to Telegram for approval
  publish    publish approved posts whose time has come
  run        poll + review + publish (what the scheduled workflow runs)

Telegram commands: /status, /generate (write tomorrow's post now), /cancel (drop a pending edit request).
Posts with a `design:` block (made by generator/) get a third button "✏️ اطلب تعديل".
The daily Reel (a `reel` post with `reel_of:`) gets ✅ auto-publish · ❌ skip · 📲 post it yourself
with trending audio (the API cannot add music); skipping a Reel never triggers a replacement post.
  refresh    refresh the long-lived Instagram token (writes it to new_token.txt)

Safety rules built in:
  * nothing is published unless the owner tapped "approve" in Telegram;
  * approval is tied to a fingerprint of the caption + media: any change after
    approval cancels it and asks again;
  * only the configured TELEGRAM_CHAT_ID can approve;
  * a post interrupted mid-publish is never retried automatically (no duplicates).
"""
import datetime as dt
import hashlib
import json
import os
import sys
import time
import urllib.parse
from pathlib import Path

import requests
import yaml

ROOT = Path(os.environ.get("AGENT_ROOT", Path(__file__).resolve().parent.parent))
POSTS = ROOT / "posts"
STATE = ROOT / "state"
# New Meta apps use "Unified login": a never-expiring system-user token on graph.facebook.com.
# Older apps with "Instagram login" use graph.instagram.com and a 60-day token (set IG_API for those).
IG_API = os.environ.get("IG_API", "").strip() or (
    "https://graph.instagram.com/v25.0"          # Instagram-user tokens start with "IG"
    if os.environ.get("IG_ACCESS_TOKEN", "").strip().startswith("IG")
    else "https://graph.facebook.com/v25.0")
IG_HOST = IG_API.rsplit("/", 1)[0]
UNIFIED = "graph.facebook.com" in IG_API
TZ = dt.timezone(dt.timedelta(hours=3))  # Baghdad
IMAGE_EXT = {".jpg", ".jpeg"}
VIDEO_EXT = {".mp4", ".mov"}
TYPES = {"image", "carousel", "reel"}
HTTP_TIMEOUT = 60


# ---------------------------------------------------------------- helpers
def log(msg):
    print(f"[{dt.datetime.now(TZ):%Y-%m-%d %H:%M}] {msg}", flush=True)


def env(name, required=True):
    val = os.environ.get(name, "").strip()
    if required and not val:
        sys.exit(f"Missing environment variable / secret: {name}")
    return val


def now():
    return dt.datetime.now(TZ)


def parse_time(value):
    if isinstance(value, dt.datetime):
        return value if value.tzinfo else value.replace(tzinfo=TZ)
    if isinstance(value, dt.date):
        return dt.datetime(value.year, value.month, value.day, tzinfo=TZ)
    text = str(value).strip().replace("T", " ")
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
        try:
            return dt.datetime.strptime(text, fmt).replace(tzinfo=TZ)
        except ValueError:
            pass
    raise ValueError(f"publish_at غير مفهوم: {value!r} (الصيغة: 2026-12-05 19:00)")


class Post:
    def __init__(self, folder: Path):
        self.dir = folder
        self.slug = folder.name
        self.meta = yaml.safe_load((folder / "post.yaml").read_text(encoding="utf-8")) or {}
        self.status_file = folder / "status.json"
        self.status = (json.loads(self.status_file.read_text(encoding="utf-8"))
                       if self.status_file.exists() else {"state": "new"})

    # content
    @property
    def type(self):
        return str(self.meta.get("type", "")).lower()

    @property
    def media(self):
        return [str(m) for m in (self.meta.get("media") or [])]

    @property
    def caption(self):
        return str(self.meta.get("caption", "")).strip()

    @property
    def title(self):
        return str(self.meta.get("title", self.slug))

    @property
    def is_companion_reel(self):
        """The daily Reel that generator/ builds from a carousel (posts/<carousel>-reel/)."""
        return self.type == "reel" and bool(self.meta.get("reel_of"))

    @property
    def publish_at(self):
        return parse_time(self.meta["publish_at"])

    def fingerprint(self):
        h = hashlib.sha256((self.dir / "post.yaml").read_bytes())
        for m in self.media + ([self.meta["cover"]] if self.meta.get("cover") else []):
            h.update(m.encode())
            h.update((self.dir / m).read_bytes())
        return h.hexdigest()

    def errors(self):
        e = []
        if not self.slug.isascii() or " " in self.slug:
            e.append("اسم المجلد يجب أن يكون بالإنجليزية وبدون مسافات (مثال: 2026-12-05-cold-antibiotics)")
        if self.type not in TYPES:
            e.append(f"type يجب أن يكون واحداً من {sorted(TYPES)}")
        if not self.caption:
            e.append("caption فارغ")
        elif len(self.caption) > 2200:
            e.append(f"caption أطول من 2200 حرف ({len(self.caption)})")
        if self.caption.count("#") > 30:
            e.append("أكثر من 30 هاشتاك")
        try:
            self.publish_at
        except (KeyError, ValueError) as ex:
            e.append(f"publish_at: {ex}")
        n = len(self.media)
        if self.type == "image" and n != 1:
            e.append("منشور image يحتاج صورة واحدة")
        if self.type == "carousel" and not 2 <= n <= 10:
            e.append("الكاروسيل يحتاج من 2 إلى 10 ملفات")
        if self.type == "reel" and n != 1:
            e.append("الريل يحتاج فيديو واحد")
        for m in self.media:
            p = self.dir / m
            ext = p.suffix.lower()
            if not p.exists():
                e.append(f"الملف غير موجود: {m}")
            elif self.type == "reel" and ext not in VIDEO_EXT:
                e.append(f"الريل يجب أن يكون MP4/MOV: {m}")
            elif self.type != "reel" and ext not in IMAGE_EXT:
                e.append(f"إنستغرام يقبل صور JPEG فقط: {m}")
            elif not m.isascii() or " " in m:
                e.append(f"اسم الملف يجب أن يكون بالإنجليزية وبدون مسافات: {m}")
        if self.meta.get("scientific_review") not in ("verified", "ai_draft"):
            e.append("scientific_review ليس verified — لن يُرسل للموافقة قبل اكتمال المراجعة العلمية")
        return e

    def save(self, **changes):
        self.status.update(changes)
        self.status["updated_at"] = now().isoformat(timespec="minutes")
        self.status_file.write_text(json.dumps(self.status, ensure_ascii=False, indent=2) + "\n",
                                    encoding="utf-8")

    def media_url(self, name):
        base = env("MEDIA_BASE_URL").rstrip("/")
        return f"{base}/posts/{urllib.parse.quote(self.slug)}/{urllib.parse.quote(name)}"


def load_posts():
    if not POSTS.exists():
        return []
    return [Post(d) for d in sorted(POSTS.iterdir()) if (d / "post.yaml").exists()]


# ---------------------------------------------------------------- Telegram
class Telegram:
    def __init__(self):
        self.token = env("TELEGRAM_BOT_TOKEN")
        self.chat = env("TELEGRAM_CHAT_ID")

    def call(self, method, files=None, **params):
        url = f"https://api.telegram.org/bot{self.token}/{method}"
        data = {k: (json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else v)
                for k, v in params.items()}
        r = requests.post(url, data=data, files=files, timeout=HTTP_TIMEOUT)
        body = r.json()
        if not body.get("ok"):
            raise RuntimeError(f"Telegram {method}: {body.get('description')}")
        return body["result"]

    def answer(self, callback_id, text):
        try:
            self.call("answerCallbackQuery", callback_query_id=callback_id, text=text)
        except RuntimeError as ex:  # tap older than Telegram's answer window: harmless
            log(f"telegram: could not answer tap ({ex})")

    def send(self, text, buttons=None, reply_to=None):
        params = {"chat_id": self.chat, "text": text[:4096]}
        if buttons:
            params["reply_markup"] = {"inline_keyboard": buttons}
        if reply_to:
            params["reply_to_message_id"] = reply_to
        return self.call("sendMessage", **params)

    def send_preview(self, post: Post):
        """Send the actual slides / video so the owner approves what will be posted."""
        if post.type == "reel":
            with open(post.dir / post.media[0], "rb") as f:
                self.call("sendVideo", files={"video": f}, chat_id=self.chat,
                          caption=f"🎬 {post.title}")
            return
        handles, group = [], []
        try:
            for i, m in enumerate(post.media):
                f = open(post.dir / m, "rb")
                handles.append(f)
                group.append({"type": "photo", "media": f"attach://f{i}"})
            group[0]["caption"] = f"🖼 {post.title} ({len(group)} شرائح)"
            files = {f"f{i}": h for i, h in enumerate(handles)}
            if len(group) == 1:
                self.call("sendPhoto", files={"photo": handles[0]}, chat_id=self.chat,
                          caption=group[0]["caption"])
            else:
                self.call("sendMediaGroup", files=files, chat_id=self.chat, media=group)
        finally:
            for h in handles:
                h.close()


# ---------------------------------------------------------------- Instagram
class Instagram:
    def __init__(self):
        self.token = env("IG_ACCESS_TOKEN")
        self.user = env("IG_USER_ID", required=False)
        expected = env("IG_USERNAME", required=False).lstrip("@").lower()
        if UNIFIED:
            if not self.user:
                accounts = self.get("me/assigned_instagram_accounts", fields="id,username").get("data", [])
                match = [a for a in accounts if not expected or a.get("username", "").lower() == expected]
                if len(match) != 1:
                    names = ", ".join("@" + a.get("username", "?") for a in accounts) or "لا يوجد"
                    raise RuntimeError(f"لم أحدد حساب إنستغرام من الرمز (الحسابات: {names}) — أضف IG_USER_ID")
                self.user = match[0]["id"]
            username = self.get(self.user, fields="username").get("username", "")
        else:
            me = self.get("me", fields="user_id,username")
            self.user = self.user or me["user_id"]
            username = me.get("username", "")
        if expected and username.lower() != expected:
            raise RuntimeError(f"الرمز يخص حساب @{username} وليس @{expected} — أوقفت النشر")

    def _check(self, r):
        try:
            body = r.json()
        except ValueError:
            body = {"error": {"message": r.text[:300]}}
        if r.status_code >= 400 or "error" in body:
            err = body.get("error", {})
            raise RuntimeError(f"Instagram API: {err.get('message')} (code {err.get('code')})")
        return body

    def get(self, path, **params):
        params["access_token"] = self.token
        return self._check(requests.get(f"{IG_API}/{path}", params=params, timeout=HTTP_TIMEOUT))

    def post(self, path, **params):
        params["access_token"] = self.token
        return self._check(requests.post(f"{IG_API}/{path}", data=params, timeout=HTTP_TIMEOUT))

    def wait_ready(self, container_id, video=False):
        tries = 30 if video else 10
        for _ in range(tries):
            status = self.get(container_id, fields="status_code,status").get("status_code")
            if status in ("FINISHED", "PUBLISHED"):
                return
            if status in ("ERROR", "EXPIRED"):
                detail = self.get(container_id, fields="status").get("status", "")
                raise RuntimeError(f"Instagram رفض الملف ({status}) {detail}")
            time.sleep(20 if video else 5)
        raise RuntimeError("انتهت مهلة معالجة الملف في إنستغرام")

    def publish(self, post: Post):
        uid = self.user
        if post.type == "image":
            c = self.post(f"{uid}/media", image_url=post.media_url(post.media[0]),
                          caption=post.caption)["id"]
            self.wait_ready(c)
        elif post.type == "carousel":
            children = []
            for m in post.media:
                cid = self.post(f"{uid}/media", image_url=post.media_url(m),
                                is_carousel_item="true")["id"]
                children.append(cid)
            for cid in children:
                self.wait_ready(cid)
            c = self.post(f"{uid}/media", media_type="CAROUSEL",
                          children=",".join(children), caption=post.caption)["id"]
            self.wait_ready(c)
        else:  # reel
            params = dict(media_type="REELS", video_url=post.media_url(post.media[0]),
                          caption=post.caption, share_to_feed="true")
            if post.meta.get("cover"):
                params["cover_url"] = post.media_url(post.meta["cover"])
            c = self.post(f"{uid}/media", **params)["id"]
            self.wait_ready(c, video=True)
        media_id = self.post(f"{uid}/media_publish", creation_id=c)["id"]
        try:
            link = self.get(media_id, fields="permalink").get("permalink", "")
        except RuntimeError:
            link = ""
        return media_id, link


# ---------------------------------------------------------------- commands
def cmd_validate():
    posts = load_posts()
    bad = 0
    for p in posts:
        errs = p.errors()
        print(f"{'✅' if not errs else '⚠️'} {p.slug}")
        for e in errs:
            print(f"    - {e}")
        bad += bool(errs)
    print(f"{len(posts)} منشور، {bad} يحتاج تصحيحاً")
    return bad == 0


def buttons_for(fp, editable=False, reel=False):
    short = fp[:16]
    if reel:  # the daily Reel made from the carousel: auto-publish, post it yourself with audio, or skip
        return [[{"text": "✅ انشره تلقائياً بالموعد", "callback_data": f"ok:{short}"},
                 {"text": "❌ تخطي الريل", "callback_data": f"no:{short}"}],
                [{"text": "📲 أنشره بنفسي مع صوت ترند", "callback_data": f"man:{short}"}]]
    rows = [[{"text": "✅ موافق — انشر في الموعد", "callback_data": f"ok:{short}"},
             {"text": "❌ رفض", "callback_data": f"no:{short}"}]]
    if editable:
        rows.append([{"text": "✏️ اطلب تعديل", "callback_data": f"edit:{short}"}])
    return rows


def dispatch_generator(mode):
    """Start the generator workflow now (falls back to its hourly schedule if this fails)."""
    repo, token = os.environ.get("GITHUB_REPOSITORY", ""), os.environ.get("GITHUB_TOKEN", "")
    if not (repo and token):
        log("generator dispatch skipped (no GITHUB_TOKEN) — hourly schedule will pick it up")
        return False
    r = requests.post(f"https://api.github.com/repos/{repo}/actions/workflows/generate.yml/dispatches",
                      headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"},
                      json={"ref": os.environ.get("GITHUB_REF_NAME", "main"), "inputs": {"mode": mode}},
                      timeout=HTTP_TIMEOUT)
    log(f"generator dispatch ({mode}): HTTP {r.status_code}")
    return r.status_code == 204


def cmd_review(tg=None):
    tg = tg or Telegram()
    for p in load_posts():
        state = p.status.get("state")
        if state in ("published", "publishing", "awaiting_note", "revision_requested"):
            continue
        errs = p.errors()
        if errs:
            if state != "draft" or p.status.get("errors") != errs:
                p.save(state="draft", errors=errs)
            continue
        fp = p.fingerprint()
        if state in ("awaiting_approval", "approved", "rejected", "failed", "manual") and p.status.get("hash") == fp:
            continue  # nothing changed since last time
        note = ""
        if state == "approved":
            note = "⚠️ تغيّر المحتوى بعد موافقتك، لذلك أُلغيت الموافقة السابقة.\n\n"
        tg.send_preview(p)
        ai = p.meta.get("scientific_review") == "ai_draft"
        if ai:
            checks = "\n".join(f"☐ {c}" for c in p.meta.get("verify") or []) or "☐ كل الأرقام والجرعات والمصادر"
            rc = p.meta.get("ref_check") or []
            ok_refs = sum(1 for r in rc if r.get("status") == "ok")
            refs_line = f"📚 المراجع: {ok_refs} من {len(rc)} تحققت آلياً من PubMed/Crossref\n" if rc else ""
            note += ("🤖 مسودة مولّدة آلياً — موافقتك هي المراجعة العلمية.\n" + refs_line +
                     f"🔎 تحقق قبل الموافقة:\n{checks}\n\n")
        if p.status.get("revisions"):
            note += f"✏️ نسخة معدّلة حسب طلبك: «{p.status['revisions'][-1].get('note', '')[:200]}»\n\n"
        if p.is_companion_reel:
            text = (f"{note}🎬 ريل اليوم بانتظار موافقتك (من شرائح «{p.meta['reel_of']}»)\n"
                    f"موعد النشر: {p.publish_at:%Y-%m-%d %H:%M} (بغداد)\n"
                    f"🔇 الفيديو بدون صوت. الـ API ما يسمح بإضافة صوت ترند، فعندك خيارين:\n"
                    f"• ✅ ينشر تلقائياً بموعده (صامت)\n"
                    f"• 📲 أدزلك الملف والكابشن، وتنشره من التطبيق وتضيف صوت ترند (أفضل للوصول)\n"
                    f"─────────\n{p.caption}")
        else:
            text = (f"{note}📝 منشور جديد بانتظار موافقتك\n"
                    f"العنوان: {p.title}\nالنوع: {p.type}\n"
                    f"موعد النشر: {p.publish_at:%Y-%m-%d %H:%M} (بغداد)\n"
                    f"⏱ بعد الضغط، التأكيد يوصلك خلال ~5 دقائق\n"
                    f"─────────\n{p.caption}")
        msg = tg.send(text, buttons=buttons_for(fp, editable=bool(p.meta.get("design")),
                                                reel=p.is_companion_reel))
        p.save(state="awaiting_approval", hash=fp, errors=[], telegram_message_id=msg["message_id"])
        log(f"sent for approval: {p.slug}")


def _offset_file():
    STATE.mkdir(exist_ok=True)
    return STATE / "telegram_offset.json"


def cmd_poll(tg=None):
    tg = tg or Telegram()
    of = _offset_file()
    offset = json.loads(of.read_text())["offset"] if of.exists() else 0
    log(f"telegram bot: @{tg.call('getMe').get('username')}")
    updates = tg.call("getUpdates", offset=offset, timeout=0,
                      allowed_updates=["callback_query", "message"])
    posts = load_posts()
    log(f"telegram: {len(updates)} new update(s)")
    for u in updates:
        offset = max(offset, u["update_id"] + 1)
        of.write_text(json.dumps({"offset": offset}))
        cq = u.get("callback_query")
        msg = u.get("message")
        if msg and str(msg.get("chat", {}).get("id")) != tg.chat:
            log("telegram: message from a chat that is not TELEGRAM_CHAT_ID — ignored")
            try:
                tg.call("sendMessage", chat_id=msg["chat"]["id"],
                        text="⛔ هذا البوت خاص. إذا كنت صاحبه: رقمك لا يطابق TELEGRAM_CHAT_ID في GitHub.")
            except RuntimeError:
                pass
            continue
        if msg and msg.get("text", "").startswith("/generate"):
            ok = dispatch_generator("fill")
            tg.send("🛠 بدأت أجهّز منشور باجر، ياخذ ~5 دقائق (إذا موجود ما أكرره)." if ok
                    else "⚠️ ما كدرت أشغّل المولّد الآن. شغّله من GitHub ← Actions ← Generate daily post.")
            continue
        waiting = [p for p in posts if p.status.get("state") == "awaiting_note"]
        if msg and msg.get("text", "").startswith("/cancel") and waiting:
            for p in waiting:
                p.save(state="new")  # review() sends the preview again with its buttons
            tg.send("تمام، لغيت طلب التعديل. راح توصلك المعاينة من جديد.")
            continue
        if msg and msg.get("text") and not msg["text"].startswith("/") and waiting:
            reply_id = (msg.get("reply_to_message") or {}).get("message_id")
            target = next((p for p in waiting if p.status.get("note_prompt_id") == reply_id), None)
            if target is None and len(waiting) == 1:
                target = waiting[0]
            if target is None:
                tg.send("عندي أكثر من منشور ينتظر تعديل — سوّ Reply على رسالة المنشور المقصود.")
                continue
            target.save(state="revision_requested", revision_note=msg["text"][:1500])
            dispatch_generator("revise")
            tg.send(f"👍 وصل طلب التعديل على «{target.title}». أعدّله وأرجعلك بالمعاينة الجديدة خلال ~10 دقائق.",
                    reply_to=msg["message_id"])
            continue
        if msg and msg.get("text", "").startswith("/status"):
            lines = [f"{p.status.get('state', 'new'):18} {p.slug}" for p in posts] or ["لا توجد منشورات"]
            tg.send("الحالة:\n" + "\n".join(lines))
            continue
        if not cq:
            continue
        if str(cq["from"]["id"]) != tg.chat:
            tg.answer(cq["id"], "غير مصرح")
            log(f"ignored tap from unauthorised user {cq['from']['id']}")
            continue
        action, _, short = cq.get("data", "").partition(":")
        post = next((p for p in posts if p.status.get("hash", "").startswith(short)), None)
        reply = "هذا الطلب قديم أو تغيّر المحتوى — راجع الرسالة الأحدث"
        silent = False
        if post:
            fp = post.fingerprint()
            state = post.status.get("state")
            if fp != post.status.get("hash"):
                pass  # content changed; review() will send a fresh request
            elif action == "ok" and state == "approved":
                reply = f"تمت الموافقة ✅ سيُنشر {post.publish_at:%Y-%m-%d %H:%M}"
                if post.status.get("confirm_sent"):
                    silent = True  # repeated tap on an already-confirmed approval
            elif action == "ok" and state == "awaiting_approval":
                post.save(state="approved", approved_at=now().isoformat(timespec="minutes"), confirm_sent=True)
                reply = f"تمت الموافقة ✅ سيُنشر {post.publish_at:%Y-%m-%d %H:%M}"
            elif action == "no" and state == "awaiting_approval" and post.is_companion_reel:
                post.save(state="rejected")
                reply = "تم تخطي الريل ❌ (منشور الكاروسيل ما يتأثر)"
            elif action == "man" and state == "awaiting_approval" and post.is_companion_reel:
                post.save(state="manual")
                send_reel_for_manual(tg, post)
                reply = "📲 دزيتلك الفيديو والكابشن. انشره من التطبيق وأضف صوت ترند — أنا ما راح أنشره."
            elif action == "no" and state == "awaiting_approval":
                post.save(state="rejected")
                for r in posts:  # the rejected post's Reel must not go out on its own
                    if r.meta.get("reel_of") == post.slug and r.status.get("state") not in ("published", "publishing"):
                        r.save(state="rejected", hash=r.fingerprint() if not r.errors() else "",
                               reason="carousel rejected")
                if post.publish_at.date() >= now().date():
                    dispatch_generator("replace")
                    reply = (f"تم الرفض ❌ راح أسوّي منشور بديل ليوم {post.publish_at:%Y-%m-%d} "
                             f"وأدزّه إلك للموافقة خلال ~10 دقائق.")
                else:
                    reply = "تم الرفض ❌ (يومه فات، فما راح أسوّي بديل)"
            elif action == "edit" and state == "awaiting_approval":
                prompt = tg.send(f"✏️ شنو التعديل المطلوب على «{post.title}»؟\n"
                                 f"اكتبه كـ Reply على هذه الرسالة (مثلاً: بسّط الشريحة 3، أو غيّر الغلاف لسؤال).",
                                 buttons=None)
                post.save(state="awaiting_note", note_prompt_id=prompt["message_id"])
                reply = "بانتظار ملاحظتك ✏️"
                silent = True
            elif action == "retry" and state == "failed":
                post.save(state="approved", error="")
                reply = "سأعيد المحاولة في الدورة القادمة 🔁"
        tg.answer(cq["id"], reply[:190])
        try:
            tg.call("editMessageReplyMarkup", chat_id=tg.chat,
                    message_id=cq["message"]["message_id"], reply_markup={"inline_keyboard": []})
        except RuntimeError:
            pass
        if not silent:
            tg.send(reply, reply_to=cq["message"]["message_id"])
            if post and post.status.get("state") == "approved":
                post.save(confirm_sent=True)
    of.write_text(json.dumps({"offset": offset}))


def send_reel_for_manual(tg, post: Post):
    """Owner chose to post the Reel from the app (to add trending audio): send the file + caption to copy."""
    try:
        with open(post.dir / post.media[0], "rb") as f:
            tg.call("sendDocument", files={"document": (f"{post.slug}.mp4", f)}, chat_id=tg.chat,
                    caption=f"🎬 {post.title}\nإنستغرام ← + ← Reel ← اختر الفيديو ← 🎵 أضف صوت ترند"[:1000])
        if post.meta.get("cover"):
            with open(post.dir / post.meta["cover"], "rb") as f:
                tg.call("sendDocument", files={"document": (f"{post.slug}-cover.jpg", f)}, chat_id=tg.chat,
                        caption="🖼 الغلاف (Edit cover ← Add from camera roll)")
        tg.send("📋 الكابشن (انسخه):\n\n" + post.caption)
    except (OSError, RuntimeError) as ex:
        tg.send(f"⚠️ ما كدرت أدز ملف الريل: {ex}")


def cmd_publish(tg=None, ig=None):
    tg = tg or Telegram()
    due = []
    for p in load_posts():
        st = p.status.get("state")
        if st == "publishing":
            # interrupted mid-publish last time: never retry blindly (could duplicate)
            p.save(state="failed", error="انقطع النشر في منتصفه — تأكد من الحساب قبل إعادة المحاولة")
            tg.send(f"⚠️ {p.title}: انقطع النشر في منتصفه. افتح إنستغرام وتأكد هل نُشر، "
                    f"وإذا لم يُنشر اضغط إعادة المحاولة.",
                    buttons=[[{"text": "🔁 إعادة المحاولة", "callback_data": f"retry:{p.status['hash'][:16]}"}]])
            continue
        if st == "approved" and p.publish_at <= now():
            due.append(p)
    if not due:
        return
    try:
        ig = ig or Instagram()
    except Exception as ex:  # noqa: BLE001
        tg.send(f"❌ لم أنشر شيئاً: {ex}")
        log(f"Instagram setup failed: {ex}")
        return
    for p in due:
        if p.errors() or p.fingerprint() != p.status.get("hash"):
            continue  # changed after approval → review() cancels approval and asks again
        p.save(state="publishing")
        try:
            media_id, link = ig.publish(p)
        except Exception as ex:  # noqa: BLE001
            p.save(state="failed", error=str(ex)[:500])
            tg.send(f"❌ فشل نشر «{p.title}»\n{ex}",
                    buttons=[[{"text": "🔁 إعادة المحاولة", "callback_data": f"retry:{p.status['hash'][:16]}"}]])
            log(f"FAILED {p.slug}: {ex}")
            continue
        p.save(state="published", media_id=media_id, permalink=link,
               published_at=now().isoformat(timespec="minutes"))
        tg.send(f"🎉 تم نشر «{p.title}»\n{link}")
        log(f"published {p.slug} → {link}")


def cmd_check(tg=None):
    """Connection test: verifies token + account and reads the publishing quota. Publishes nothing."""
    tg = tg or Telegram()
    try:
        ig = Instagram()
        name = ig.get(ig.user, fields="username").get("username", "?")
        quota = ig.get(f"{ig.user}/content_publishing_limit", fields="quota_usage,config").get("data", [{}])[0]
        used = quota.get("quota_usage", 0)
        total = (quota.get("config") or {}).get("quota_total", "?")
    except Exception as ex:  # noqa: BLE001
        tg.send(f"❌ فحص الاتصال بإنستغرام فشل:\n{ex}")
        log(f"check failed: {ex}")
        sys.exit(1)
    tg.send(f"✅ الاتصال بإنستغرام سليم\nالحساب: @{name}\n"
            f"النشر عبر الـ API خلال آخر 24 ساعة: {used} من {total}\n"
            f"(هذا فحص فقط — لم يُنشر أي شيء)")
    log(f"check ok: @{name}, quota {used}/{total}")


def cmd_refresh():
    if UNIFIED:
        log("Unified login system-user token does not expire — nothing to refresh")
        return
    token = env("IG_ACCESS_TOKEN")
    r = requests.get(f"{IG_HOST}/refresh_access_token",
                     params={"grant_type": "ig_refresh_token", "access_token": token},
                     timeout=HTTP_TIMEOUT)
    body = r.json()
    if "access_token" not in body:
        sys.exit(f"refresh failed: {body.get('error', body)}")
    Path("new_token.txt").write_text(body["access_token"])
    log(f"token refreshed, valid for {int(body.get('expires_in', 0)) // 86400} days")


def main():
    cmd = sys.argv[1] if len(sys.argv) > 1 else "run"
    if cmd == "validate":
        sys.exit(0 if cmd_validate() else 1)
    if cmd == "refresh":
        return cmd_refresh()
    if cmd == "check":
        return cmd_check()
    tg = Telegram()
    if cmd in ("poll", "run"):
        try:
            cmd_poll(tg)
        except Exception as ex:  # noqa: BLE001 — never let a Telegram hiccup block publishing
            log(f"poll failed, continuing: {ex}")
    if cmd in ("publish", "run"):
        cmd_publish(tg)  # publish before review so a just-approved post goes out now
    if cmd in ("review", "run"):
        cmd_review(tg)


if __name__ == "__main__":
    main()
