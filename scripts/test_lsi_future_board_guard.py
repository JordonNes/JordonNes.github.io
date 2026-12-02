#!/usr/bin/env python3
from datetime import timedelta

from lsi_publish_future_board import NOW, annotate_market_freshness, canonical_prop, represented_game_ml_ids

events=[
    {
        "source_event_id":"ESPN-401",
        "game_markets":[
            {"event_id":"PL-245842","participant":"Away"},
            {"event_id":"PL-245842","participant":"Home"},
        ],
    },
    {
        "source_event_id":"PL-123",
        "game_markets":[{"event_id":"PL-123","participant":"Away"}],
    },
]
ids=represented_game_ml_ids(events)
assert "ESPN-401" in ids
assert "PL-245842" in ids
assert "PL-123" in ids
print("Future-board cross-provider GAME_ML guard test passed.")

fresh=(NOW-timedelta(minutes=20)).isoformat()
quote={"source":"KALSHI_PUBLIC","participant":"Example Player","market":"points",
       "threshold":"19.5","side":"Yes","price":"0.57","collected_at_pt":fresh,"status":"OPEN"}
prop={"best_book":"Kalshi","participant":"Example Player","market":"points",
      "threshold":19.5,"side":"Yes","best_price":0.57,"source_snapshot_ids":["snapshot"],
      "evaluation_status":"LJ_EVALUATED","evaluation_id":"evaluation","ljpc":64.5}

def check(offer, snapshot):
    annotated=dict(offer)
    annotate_market_freshness({"events":[{"props":[annotated]}]}, {"snapshot":snapshot})
    return annotated,canonical_prop(annotated)

annotated,published=check(prop,quote)
assert annotated["market_quote_snapshot_id"]=="snapshot"
assert annotated["retrieved_at"]==fresh
assert published["market_verification"]=="EXACT_MARKET_MATCH"
assert published["evaluation_status"]=="LJ_EVALUATED" and published["ljpc"]==64.5

_,pending=check({**prop,"evaluation_status":"AWAITING_LJ_EVALUATION"},quote)
assert pending["ljpc"] is None

for mismatched_quote in (
    {**quote,"source":"PROPLINE:DraftKings"},
    {**quote,"price":"0.56"},
    {**quote,"threshold":"20.5"},
    {**quote,"side":"No"},
    {**quote,"market":"rebounds"},
    {**quote,"participant":"Different Player"},
    {**quote,"collected_at_pt":(NOW-timedelta(hours=7)).isoformat()},
):
    annotated,published=check(prop,mismatched_quote)
    assert annotated["market_freshness"]=="STALE_RECHECK_REQUIRED"
    assert published["market_verified"] is False and published["ljpc"] is None
print("Exact Kalshi quote, evaluation, and freshness tests passed.")
