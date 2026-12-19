#!/usr/bin/env python3
"""Cheap check (stdlib only) for the hourly run: prints revise | replace | fill | none."""
import datetime as dt
import json
import os
import re
from pathlib import Path

POSTS = Path(os.environ.get("AGENT_ROOT", Path(__file__).resolve().parent.parent)) / "posts"
TZ = dt.timezone(dt.timedelta(hours=3))
HORIZON = 1          # only tomorrow's post (daily rhythm)
DAILY_FROM_HOUR = 10  # Baghdad time

for f in POSTS.glob("*/status.json"):
    try:
        if json.loads(f.read_text(encoding="utf-8")).get("state") == "revision_requested":
            print("revise")
            raise SystemExit
    except ValueError:
        pass
now = dt.datetime.now(TZ)
today = now.date()
# a post the owner rejected (❌) whose day has not passed yet needs a replacement
for f in POSTS.glob("*/status.json"):
    try:
        status = json.loads(f.read_text(encoding="utf-8"))
        m = re.search(r"^publish_at:\s*['\"]?(\d{4}-\d{2}-\d{2})", (f.parent / "post.yaml").read_text(encoding="utf-8"), re.M)
    except (ValueError, OSError):
        continue
    reel = re.search(r"^reel_of:", (f.parent / "post.yaml").read_text(encoding="utf-8"), re.M)
    if (status.get("state") == "rejected" and not status.get("error") and not reel
            and m and dt.date.fromisoformat(m[1]) >= today):
        print("replace")
        raise SystemExit
for i in (range(1, HORIZON + 1) if now.hour >= DAILY_FROM_HOUR else []):
    d = today + dt.timedelta(days=i)
    if not any(POSTS.glob(f"{d:%Y-%m-%d}-*/post.yaml")):
        print("fill")
        raise SystemExit
print("none")
