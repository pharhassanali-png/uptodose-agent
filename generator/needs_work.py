#!/usr/bin/env python3
"""Cheap check (stdlib only) for the hourly run: prints revise | fill | none."""
import datetime as dt
import json
from pathlib import Path

POSTS = Path(__file__).resolve().parent.parent / "posts"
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
for i in (range(1, HORIZON + 1) if now.hour >= DAILY_FROM_HOUR else []):
    d = today + dt.timedelta(days=i)
    if not any(POSTS.glob(f"{d:%Y-%m-%d}-*/post.yaml")):
        print("fill")
        raise SystemExit
print("none")
