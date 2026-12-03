#!/usr/bin/env python3
"""Cheap check (stdlib only) for the hourly run: prints revise | fill | none."""
import datetime as dt
import json
from pathlib import Path

POSTS = Path(__file__).resolve().parent.parent / "posts"
TZ = dt.timezone(dt.timedelta(hours=3))
HORIZON = 9

for f in POSTS.glob("*/status.json"):
    try:
        if json.loads(f.read_text(encoding="utf-8")).get("state") == "revision_requested":
            print("revise")
            raise SystemExit
    except ValueError:
        pass
today = dt.datetime.now(TZ).date()
for i in range(2, HORIZON + 1):
    d = today + dt.timedelta(days=i)
    if not any(POSTS.glob(f"{d:%Y-%m-%d}-*/post.yaml")):
        print("fill")
        raise SystemExit
print("none")
