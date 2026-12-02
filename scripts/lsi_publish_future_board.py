#!/usr/bin/env python3
"""Publish a compact rolling future market board for LJDP.

Rules:
- Player props/odds from started or completed events are never published as actionable.
- Default actionable horizon is now through +7 days.
- NFL inventory may stage the next Tuesday-Monday week beginning Monday noon PT, but the
  public NFL per-game QC page is hard-gated to the current Tuesday-Monday publication week.
- Only fully evaluated props carry LJPC. Market baselines remain evidence and never masquerade as LJPC.
- Exact participant/market/threshold/side variants are preserved so provider ladders remain distinct.
"""
from __future__ import annotations
import csv, json, math
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT=Path(__file__).resolve().parents[1]
DATA=ROOT/"data"
SRC=DATA/"qc_prop_board.json"
OUT=DATA/"future_market_board.json"
OUTJS=DATA/"future_market_board.js"
OVERRIDES=DATA/"verified_market_overrides.json"
SYNTHETIC=DATA/"legz_synthetic_book.json"
PT=ZoneInfo("America/Los_Angeles")
NOW=datetime.now(timezone.utc)

def parse(v):
    if not v:return None
    try:return datetime.fromisoformat(str(v).replace("Z","+00:00")).astimezone(timezone.utc)
    except ValueError:return None

def number(v):
    try:return float(v)
    except (TypeError,ValueError):return None

def implied(price):
    """Normalize Kalshi probability-dollars and sportsbook American odds."""
    try:x=float(price)
    except (TypeError,ValueError):return None
    if x==0:return None
    if 0 < x <= 1:
        return x*100.0
    if x <= -100:
        return (-x)/((-x)+100)*100
    if x >= 100:
        return 100/(x+100)*100
    return None

def lj_baseline(p):
    try:cons=float(p.get("consensus_confidence_pct"))
    except (TypeError,ValueError):cons=math.nan
    imp=implied(p.get("best_price"))
    sources=max(1,min(5,int(p.get("market_source_count") or 1)))
    base=cons if math.isfinite(cons) and cons>0 else (imp if imp is not None else 55.0)
    blended=base*.72+imp*.28 if imp is not None else base
    return round(max(50.0,min(85.0,blended+(sources-1)*.35)),1)

def horizon_for(league):
    end=NOW+timedelta(days=7)
    if league=="NFL":
        local=NOW.astimezone(PT)
        if local.weekday()==0 and local.hour>=12:
            # Include the full next Monday through 23:59 PT for Tuesday-Monday weekly staging.
            next_mon=(local+timedelta(days=7)).date()
            special=datetime(next_mon.year,next_mon.month,next_mon.day,23,59,59,tzinfo=PT).astimezone(timezone.utc)
            if special>end:end=special
    return end

def annotate_market_freshness(payload, snapshots=None):
    """Date exact selected quotes from immutable source rows, never model time."""
    props=[p for e in payload.get("events",[]) for p in e.get("props",[]) if not (p.get("synthetic") or p.get("model_generated"))]
    if snapshots is None:
        wanted={sid for p in props for sid in (p.get("source_snapshot_ids") or [])}
        snapshots={}
        for path in [DATA/"market_history.csv",*sorted(DATA.glob("market_history_delta*.csv"))]:
            if not path.exists():continue
            with path.open(newline="",encoding="utf-8-sig") as fh:
                for row in csv.DictReader(fh):
                    if row.get("snapshot_id") in wanted:snapshots[row["snapshot_id"]]=row
    def name(v):return "".join(c for c in str(v or "").lower() if c.isalnum())
    def quote_book(value):
        # Kalshi's immutable history uses a provider ID while the offer uses
        # its display book name. Keep other source names exact after unwrapping
        # provider prefixes such as PROPLINE:DraftKings.
        book=name(str(value or "").rsplit(":",1)[-1])
        return "kalshi" if book=="kalshipublic" else book

    for p in props:
        book=quote_book(p.get("best_book") or p.get("book"))
        price=number(p.get("best_price") if p.get("best_price") is not None else p.get("price"))
        matches=[]
        for sid in p.get("source_snapshot_ids") or []:
            row=snapshots.get(sid) or {};observed=parse(row.get("collected_at_pt"))
            if observed is None:continue
            if not book or quote_book(row.get("source"))!=book:continue
            if number(row.get("price"))!=price:continue
            if name(row.get("participant"))!=name(p.get("participant")):continue
            if number(row.get("threshold"))!=number(p.get("threshold")):continue
            if name(row.get("side"))!=name(p.get("side")):continue
            if name(row.get("market")) not in {name(p.get("market")),name(p.get("market_key"))}:continue
            matches.append((observed,sid,row))
        if not matches:
            p["market_freshness"]="STALE_RECHECK_REQUIRED"
            p["market_verification_reason"]="Selected exact book/price has no matching immutable quote timestamp"
            continue
        observed,sid,row=max(matches,key=lambda x:x[0])
        age=(NOW-observed).total_seconds()/3600
        p["retrieved_at"]=observed.isoformat()
        p["stale_market_age_hours"]=round(age,4)
        p["market_freshness"]="FRESH" if -1/60<=age<=6 else "STALE_RECHECK_REQUIRED"
        p["market_live"]=str(row.get("status") or "OPEN").upper() in {"OPEN","ACTIVE",""}
        p["market_suspended"]=not p["market_live"]
        p["market_quote_snapshot_id"]=sid
    return payload


def exact_market_verified(p):
    """Only exact, currently acquired POM thresholds may become actionable."""
    snaps=[str(x).strip() for x in (p.get("source_snapshot_ids") or []) if str(x).strip()]
    source=str(p.get("best_book") or p.get("book") or p.get("source") or "").strip()
    threshold=p.get("threshold")
    side=str(p.get("side") or "").strip()
    participant=str(p.get("participant") or "").strip()
    market=str(p.get("market_key") or p.get("market") or "").strip()
    freshness=str(p.get("market_freshness") or "").upper()
    synthetic=bool(p.get("synthetic") or p.get("model_generated") or p.get("model_target"))
    return bool(participant and market and side and threshold not in (None,"") and snaps and source and not synthetic and freshness!="STALE_RECHECK_REQUIRED")

def public_projection(p):
    """Keep inspectable forecast essentials, not a second complete feature graph."""
    raw=p.get("player_projection") or ((p.get("spectrum") or {}).get("player_projection")) or {}
    if not isinstance(raw,dict):return None
    keys=("l5_average","l10_average","l20_average","projected_output",
          "line_profile_class","distance_sigma","identity_match",
          "sample_size","l5_hit_rate","l10_hit_rate","l20_hit_rate")
    compact={k:raw[k] for k in keys if k in raw}
    return compact or None

def public_feature(p):
    context=(p.get("feature_state") or {}).get("context") or {}
    review=context.get("analyst_review") or {}
    if not isinstance(review,dict):review={}
    summary={k:review[k] for k in ("spy_context_pending","research_expected",
             "fresh_context_available") if k in review}
    return {"context":{"analyst_review":summary}} if summary else None

def bounded_event_props(rows,maximum=24):
    """Safely distribute public evaluations across participants in a game.

    The full exact-market variant inventory remains on qc_prop_board and in
    permanent history. Public QC receives the best 24 evaluated opportunities
    per fixture, capped at 3 lines per participant before other players.
    """
    chosen=[];deferred=[];counts={}
    for p in rows:
        name=str(p.get("participant") or "").lower()
        n=counts.get(name,0)
        if n<3:
            chosen.append(p);counts[name]=n+1
        else:
            deferred.append(p)
        if len(chosen)>=maximum:break
    if len(chosen)<maximum:chosen.extend(deferred[:maximum-len(chosen)])
    return chosen

def canonical_prop(p):
    evaluated=str(p.get("evaluation_status") or "").upper()=="LJ_EVALUATED"
    verified=exact_market_verified(p)
    synthetic=bool(p.get("synthetic") or p.get("model_generated") or p.get("model_target"))
    try:
        explicit=float(p.get("ljpc")) if evaluated and p.get("ljpc") not in (None,"") else None
    except (TypeError,ValueError):
        explicit=None
    # Synthetic/model-target thresholds are internal research only. Public LJDP
    # POMs must correspond to an externally observed exact market expression.
    publishable=bool(verified and explicit is not None)
    return {
      "market_class":"PLAYER_PROP",
      "participant":p.get("participant"),
      "retrieved_at":p.get("retrieved_at") or p.get("market_observed_at_pt"),
      "market_live":p.get("market_live"),
      "market_suspended":p.get("market_suspended"),
      "market_key":p.get("market_key") or p.get("market"),
      "market":p.get("market"),
      "threshold":p.get("threshold"),
      "display_threshold":p.get("display_threshold"),
      "threshold_operator":p.get("threshold_operator"),
      "side":p.get("side"),
      "price":p.get("best_price"),
      "price_format":p.get("price_format"),
      "book":p.get("best_book"),
      "draftkings_available":bool(p.get("draftkings_available")),
      "prizepicks_available":bool(p.get("prizepicks_available")),
      "underdog_available":bool(p.get("underdog_available")),
      "retail_books":p.get("retail_books") or [],
      "provider_offers":[],  # Raw offer ladders remain in canonical QC state.
      "provider_projection_type":p.get("provider_projection_type"),
      "promo_variant":bool(p.get("promo_variant")),
      "sports_game_odds":None,  # De-duplicate deep sportsbook context.
      "sgo_fair_probability":p.get("sgo_fair_probability"),
      "sgo_consensus_probability":p.get("sgo_consensus_probability"),
      "sgo_consensus_line":p.get("sgo_consensus_line"),
      "sgo_line_delta":p.get("sgo_line_delta"),
      "sgo_book_line_stddev":p.get("sgo_book_line_stddev"),
      "sgo_market_source_count":p.get("sgo_market_source_count"),
      "sgo_exact_books":p.get("sgo_exact_books") or [],
      "market_verified":verified,
      "synthetic":synthetic,
      "model_generated":synthetic,
      "market_verification":"EXACT_MARKET_MATCH" if verified else ("LEGZ_SYNTHETIC_NOT_EXTERNAL_OFFER" if synthetic else "NOT_ACTIONABLE"),
      "market_source_count":int(p.get("market_source_count") or 1),
      "pom_type":p.get("pom_type") or p.get("pomType"),
      "evaluation_status":"LJ_EVALUATED" if publishable else ("INTERNAL_SYNTHETIC_ONLY" if synthetic else ("UNVERIFIED_MARKET" if explicit is not None else "AWAITING_LJ_EVALUATION")),
      "ljpc":round(max(0.0,min(100.0,explicit)),1) if publishable else None,
      "lj_confidence":round(max(0.0,min(100.0,explicit)),1) if publishable else None,
      "legz_baseline":p.get("legz_baseline"),
      "jinx_input":p.get("jinx_input"),
      "legz_value":p.get("legz_value"),
      "economic_value":p.get("economic_value"),
      "pom_value":p.get("pom_value"),
      "market_baseline_probability":p.get("market_baseline_probability"),
      "market_freshness":p.get("market_freshness"),
      "stale_market_age_hours":p.get("stale_market_age_hours"),
      "evaluation_key":p.get("evaluation_key"),
      "evaluation_id":p.get("evaluation_id"),
      "evaluation_material_hash":p.get("evaluation_material_hash"),
      "evaluation_version":p.get("evaluation_version"),
      "evaluated_at_utc":p.get("evaluated_at_utc"),
      "player_projection":public_projection(p),
      "feature_state":public_feature(p),
      "spectrum":None,  # Canonical statistical evidence is indexed by material hash.
      "evaluation_reason":None,  # Long standard explanation lives in model documentation.
      "model":"LEGZ STATISTICAL SPECTRUM" if publishable else ("INTERNAL SYNTHETIC TARGET — NOT A POM" if synthetic else ("UNVERIFIED MARKET — NONACTIONABLE" if explicit is not None else "AWAITING L&J EVALUATION")),
      "source_snapshot_ids":p.get("source_snapshot_ids") or [],
      "evidence_summary":None,  # Source snapshot IDs remain available.
      "evaluation_reason":p.get("evaluation_reason"),
    }


def load_game_markets():
    """Return best current GAME_ML evidence from durable history plus the fast current-game board."""
    latest={}
    def consider(row):
        if str(row.get("market_class") or "").upper()!="GAME_ML": return
        if str(row.get("status") or "OPEN").upper() not in {"OPEN","ACTIVE",""}: return
        eid=str(row.get("event_id") or "").strip()
        participant=str(row.get("participant") or row.get("selection") or "").strip()
        if not eid or not participant: return
        observed=parse(row.get("collected_at_pt"))
        if observed is None or observed>NOW+timedelta(minutes=1) or NOW-observed>timedelta(hours=6): return
        key=(eid,participant.lower(),str(row.get("source") or ""))
        stamp=str(row.get("collected_at_pt") or "")
        if key not in latest or stamp>=str(latest[key].get("collected_at_pt") or ""):
            latest[key]=row

    path=DATA/"market_history.csv"
    if path.exists():
        with path.open(newline="",encoding="utf-8-sig") as fh:
            for row in csv.DictReader(fh): consider(row)

    live=DATA/"current_game_moneylines.json"
    if live.exists():
        try:
            payload=json.loads(live.read_text(encoding="utf-8"))
            for row in payload.get("rows") or []: consider(row)
        except (json.JSONDecodeError,OSError) as exc:
            print(f"WARN current game moneyline board unreadable: {exc}")

    grouped={}
    for row in latest.values():
        eid=str(row.get("event_id") or "").strip()
        participant=str(row.get("participant") or row.get("selection") or "").strip()
        try: price=float(row.get("price"))
        except (TypeError,ValueError): continue
        if price==0: continue
        grouped.setdefault((eid,participant),[]).append((price,str(row.get("source") or "MARKET"),row))
    out={}
    for (eid,participant),rows in grouped.items():
        probs=[implied(price) for price,_,_ in rows]
        probs=[p for p in probs if p is not None]
        if not probs: continue
        base=sum(probs)/len(probs)
        count=max(1,min(5,len(rows)))
        confidence=round(max(50.0,min(85.0,base+(count-1)*0.35)),1)
        best=max(rows,key=lambda x:x[0])
        out.setdefault(eid,[]).append({
          "event_id":eid,
          "market_class":"GAME_ML",
          "market":"game_winner",
          "side":"Yes",
          "retrieved_at":best[2].get("collected_at_pt"),
          "source_snapshot_ids":[best[2]["snapshot_id"]] if best[2].get("snapshot_id") else [],
          "market_live":True,
          "market_suspended":False,
          "market_verified":bool(best[2].get("snapshot_id")),
          "market_verification":"EXACT_MARKET_MATCH" if best[2].get("snapshot_id") else "UNVERIFIED",
          "league":str(best[2].get("league") or ""),
          "event_start_pt":str(best[2].get("event_start_pt") or ""),
          "participant":participant,
          "selection":participant,
          "price":int(best[0]) if float(best[0]).is_integer() else best[0],
          "book":best[1],
          "market_source_count":len(rows),
          "market_probability":confidence,
          "market_consensus":confidence,
          "ljpc":None,
          "lj_confidence":None,
          "evaluation_status":"MARKET_EVIDENCE_ONLY",
          "model":"MARKET CONSENSUS EVIDENCE",
        })
    for eid in out:
        # GAME_ML rows may be market evidence only, so LJPC is legitimately null.
        # Sort on LJPC when present, otherwise use market probability.
        out[eid].sort(key=lambda x:(-float(x.get("lj_confidence") if x.get("lj_confidence") is not None else x.get("market_probability") or 0),str(x.get("participant") or "")))
    return out

def norm_team(value):
    return " ".join(str(value or "").lower().replace("&"," and ").replace("-"," ").replace("."," ").split())

def game_eval_key(event,row):
    prob=number(row.get("market_probability"))
    price=number(row.get("price"))
    return (
        str(event.get("league") or ""),
        norm_team(event.get("away")),
        norm_team(event.get("home")),
        str(event.get("commence_time") or ""),
        norm_team(row.get("participant") or row.get("selection")),
        None if price is None else round(price,4),
        str(row.get("book") or ""),
        None if prob is None else round(prob,4),
    )

GAME_EVAL_FIELDS=(
    "provisional_probability","performance_probability","legz_baseline","jinx_input",
    "ljpc","lj_confidence","legz_value","pom_value","evaluation_status","evaluation_id",
    "evaluation_material_hash","evaluation_version","evaluated_at_utc","feature_state","model","evaluation_reason"
)

def load_previous_game_evaluations():
    if not OUT.exists() or not OUT.stat().st_size:
        return {}
    try:
        prior=json.loads(OUT.read_text(encoding="utf-8"))
    except (json.JSONDecodeError,OSError):
        return {}
    saved={}
    for event in prior.get("events") or []:
        for row in event.get("game_markets") or []:
            if str(row.get("evaluation_status") or "").upper()!="LJ_EVALUATED":
                continue
            if row.get("ljpc") is None or not row.get("evaluation_id") or not row.get("evaluation_material_hash"):
                continue
            saved[game_eval_key(event,row)]={k:row.get(k) for k in GAME_EVAL_FIELDS}
    return saved

def carry_forward_game_evaluations(event,rows,previous):
    carried=0
    for row in rows:
        state=previous.get(game_eval_key(event,row))
        if not state:
            continue
        row.update(state)
        carried+=1
    return carried

def represented_game_ml_ids(events):
    """Return every GAME_ML source ID actually represented in the public board.

    A market row can be attached to a canonical event shell through team/time
    reconciliation even when its provider event ID differs from source_event_id.
    The loss guard must therefore count both the shell ID and each attached
    GAME_ML row's own event_id.
    """
    represented=set()
    for event in events:
        if event.get("game_markets"):
            shell_id=str(event.get("source_event_id") or "").strip()
            if shell_id:
                represented.add(shell_id)
        for row in event.get("game_markets") or []:
            row_id=str(row.get("event_id") or "").strip()
            if row_id:
                represented.add(row_id)
    return represented


def game_markets_for_event(event, by_event):
    """Resolve GAME_ML evidence even when source adapters use different event IDs."""
    event_id=str(event.get("source_event_id") or "").strip()
    exact=by_event.get(event_id) or []
    if exact:
        return exact
    league=str(event.get("league") or "")
    start=parse(event.get("commence_time"))
    aliases=set()
    for value in [event.get("away"),event.get("home"),*(event.get("away_aliases") or []),*(event.get("home_aliases") or [])]:
        v=norm_team(value)
        if v: aliases.add(v)
    best=[]
    best_score=(-1,float("-inf"))
    for rows in by_event.values():
        if not rows: continue
        sample=rows[0]
        if league and str(sample.get("league") or "") not in {"",league}: continue
        mstart=parse(sample.get("event_start_pt"))
        if start and mstart and abs((mstart-start).total_seconds())>45*60: continue
        participants={norm_team(x.get("participant")) for x in rows if x.get("participant")}
        overlap=len(aliases & participants)
        if aliases and overlap==0: continue
        delta=-abs((mstart-start).total_seconds()) if start and mstart else 0
        score=(overlap,delta)
        if score>best_score:
            best_score=score; best=rows
    return best

def main():
    previous_game_evaluations=load_previous_game_evaluations()
    src=json.loads(SRC.read_text(encoding="utf-8")) if SRC.exists() else {"events":[]}
    annotate_market_freshness(src)
    source_events=list(src.get("events") or [])

    # GAME_ML publication must not depend on the player-prop sweep.  The fast
    # moneyline acquisition writes its own event catalog; merge those shells
    # into the future board even when qc_prop_board is stale, empty, or late.
    live=DATA/"current_game_moneylines.json"
    if live.exists():
        try:
            live_payload=json.loads(live.read_text(encoding="utf-8"))
            live_events=live_payload.get("events") or []
            seen={
                (
                    str(e.get("league") or ""),
                    str(e.get("source_event_id") or ""),
                    norm_team(e.get("away")),
                    norm_team(e.get("home")),
                    str(e.get("commence_time") or "")
                )
                for e in source_events
            }
            for e in live_events:
                key=(
                    str(e.get("league") or ""),
                    str(e.get("source_event_id") or ""),
                    norm_team(e.get("away")),
                    norm_team(e.get("home")),
                    str(e.get("commence_time") or "")
                )
                if key in seen: continue
                shell=dict(e)
                shell.setdefault("props",[])
                shell.setdefault("sweep_status","GAME_ML_ONLY_FAST_BOARD")
                source_events.append(shell)
                seen.add(key)
        except (json.JSONDecodeError,OSError) as exc:
            print(f"WARN current game moneyline event catalog unreadable: {exc}")

    # Merge short-lived, independently verified external markets when an automated
    # adapter misses an event. These overrides expire at event start and only
    # LJ_EVALUATED directional POMs are eligible for QC publication.
    if OVERRIDES.exists():
        try:
            override_payload=json.loads(OVERRIDES.read_text(encoding="utf-8"))
            for oe in override_payload.get("events") or []:
                expiry=parse(oe.get("expires_at") or oe.get("commence_time"))
                start=parse(oe.get("commence_time"))
                if not start or start<=NOW or (expiry and expiry<=NOW):
                    continue
                match=None
                for e in source_events:
                    if str(e.get("league") or "")!=str(oe.get("league") or ""):
                        continue
                    estart=parse(e.get("commence_time"))
                    if estart and abs((estart-start).total_seconds())>45*60:
                        continue
                    ealiases={norm_team(x) for x in [e.get("away"),e.get("home"),*(e.get("away_aliases") or []),*(e.get("home_aliases") or [])] if x}
                    oaliases={norm_team(x) for x in [oe.get("away"),oe.get("home"),*(oe.get("away_aliases") or []),*(oe.get("home_aliases") or [])] if x}
                    if ealiases & oaliases:
                        match=e
                        break
                evaluated_props=[p for p in (oe.get("props") or []) if str(p.get("evaluation_status") or "").upper()=="LJ_EVALUATED" and p.get("evaluation_id") and p.get("evaluation_material_hash") and p.get("feature_state")]
                if match is not None:
                    match.setdefault("props",[]).extend(evaluated_props)
                    match["source"]="MULTI_SOURCE_WITH_VERIFIED_OVERRIDE"
                    match["sweep_status"]="VERIFIED_OVERRIDE_WITH_LJ_EVALUATIONS"
                    match["verified_market_sources"]=oe.get("available_market_sources") or []
                else:
                    shell=dict(oe)
                    shell["props"]=evaluated_props
                    source_events.append(shell)
        except (json.JSONDecodeError,OSError) as exc:
            print(f"WARN verified market override unreadable: {exc}")

    # Durable evaluated LEGZ shadow-book fallback. External exact-market POMs
    # always win; synthetic rows are merged only when an event has no publishable
    # verified external PLAYER_PROP evaluation.
    # LEGZ Synthetic Book is intentionally NOT merged into the public future
    # market board. It remains an internal research/shadow layer only. Public
    # Hot Top, 20 Piece, QCs and Quickie must originate from externally offered POMs.

    game_markets=load_game_markets()
    events=[]
    for e in source_events:
        start=parse(e.get("commence_time"))
        if not start or start<=NOW or start>horizon_for(e.get("league")):continue
        best={}
        pending_prop_count=0
        for raw in e.get("props") or []:
            if not raw.get("participant") or not raw.get("market"):continue
            p=canonical_prop(raw)
            # Public PLAYER_PROP inventory is formal L&J output only. Fresh market
            # evidence without a completed forecast remains internal in qc_prop_board
            # and coverage telemetry; it may not appear as an actionable future POM.
            if p.get("evaluation_status")!="LJ_EVALUATED" or p.get("ljpc") is None:
                pending_prop_count+=1
                continue
            if p.get("market_verified") is not True or str(p.get("market_verification") or "").upper()!="EXACT_MARKET_MATCH":
                continue
            if not p.get("evaluation_id") or not p.get("source_snapshot_ids"):
                continue
            # Preserve exact threshold + side variants. Goblin/Normal/Demon
            # ladders must not collapse into one player+market row before ranking.
            key=(
                str(p["participant"]).strip().lower(),
                str(p["market_key"]).strip().lower(),
                str(p.get("threshold") if p.get("threshold") is not None else ""),
                str(p.get("side") or "").strip().lower(),
            )
            prior=best.get(key)
            if prior is None or float(p.get("ljpc") or 0)>float(prior.get("ljpc") or 0):
                best[key]=p
        props=bounded_event_props(sorted(best.values(),key=lambda x:(-float(x.get("pom_value") or 0),-float(x.get("ljpc") or 0),str(x["participant"]),str(x["market"]))))
        event_game_markets=game_markets_for_event(e,game_markets)
        carried_game_evals=carry_forward_game_evaluations(e,event_game_markets,previous_game_evaluations)
        events.append({
          "league":e.get("league"),"sport_key":e.get("sport_key"),
          "source_event_id":e.get("source_event_id"),"propline_event_id":e.get("propline_event_id"),
          "commence_time":e.get("commence_time"),"away":e.get("away"),"home":e.get("home"),
          "away_aliases":e.get("away_aliases") or [],"home_aliases":e.get("home_aliases") or [],
          "source":e.get("source"),"sweep_status":e.get("sweep_status"),
          "unique_players":len({str(x["participant"]).lower() for x in props}),
          "pending_prop_count":pending_prop_count,
          "props":props,
          "game_markets":event_game_markets,
          "carried_game_winner_evaluations":carried_game_evals
        })
    # Re-check the event clock immediately before publication. The pipeline can
    # spend several minutes evaluating props/Game Winners after the initial NOW
    # snapshot; an event that crossed its start time during that work must never
    # remain on the actionable future board.
    publish_now=datetime.now(timezone.utc)
    before_guard=len(events)
    events=[
        e for e in events
        if (parse(e.get("commence_time") or e.get("event_start_pt")) is not None)
        and parse(e.get("commence_time") or e.get("event_start_pt"))>publish_now
    ]
    started_events_pruned=before_guard-len(events)
    events.sort(key=lambda x:(x.get("commence_time") or "",x.get("league") or "",x.get("away") or ""))
    payload={
      "schema_version":"LJ-FUTURE-MARKET-1",
      "generated_at_utc":publish_now.isoformat(),
      "publication_guard":{
        "cutoff_utc":publish_now.isoformat(),
        "started_events_pruned":started_events_pruned,
        "policy":"An event must still be strictly pre-start at final artifact write time; initial collection eligibility is not sufficient."
      },
      "default_horizon_days":7,
      "nfl_rollover_policy":"Tuesday-Monday publication week. Next-week inventory may stage Monday after 12:00 PT, but public NFL per-game QCs do not roll until Tuesday 00:00 PT.",
      "actionable_policy":"Only not-yet-started events may expose props or odds. Public PLAYER_PROP rows require exact-market verification plus completed L&J evaluation and LJPC. Pending market evidence remains internal. GAME_ML market probability remains secondary evidence until independently evaluated.",
      "events":events,
    }
    live_rows=[]
    if live.exists():
        try:
            live_check=json.loads(live.read_text(encoding="utf-8"))
            live_rows=[
                row for row in (live_check.get("rows") or [])
                if row.get("market_class")=="GAME_ML"
                and parse(row.get("event_start_pt"))
                and parse(row.get("event_start_pt"))>publish_now
                # The future board intentionally publishes only its league-specific
                # horizon. A valid moneyline beyond that horizon is not "lost"; it
                # simply is not yet eligible for this rolling board.
                and parse(row.get("event_start_pt"))<=horizon_for(str(row.get("league") or ""))
                and row.get("price") not in (None,"")
            ]
        except (json.JSONDecodeError,OSError):
            live_rows=[]
    ml_count=sum(len(e.get("game_markets") or []) for e in events)
    if live_rows:
        eligible_ids={str(r.get("event_id")) for r in live_rows if r.get("event_id")}
        published_ids=represented_game_ml_ids(events)
        missing=sorted(eligible_ids-published_ids)
        if missing:
            raise SystemExit(
                f"Future-board candidate lost {len(missing)} eligible upcoming GAME_ML event(s): {missing[:12]}; "
                "last-known-good future board preserved."
            )
        if ml_count==0:
            raise SystemExit(
                f"Future-board candidate lost GAME_ML coverage despite {len(live_rows)} usable current moneyline row(s); "
                "last-known-good future board preserved."
            )
    if source_events and not events:
        raise SystemExit("Future-board candidate unexpectedly contains zero upcoming events; last-known-good future board preserved.")

    # This artifact is committed to GitHub; indentation can push a valid board
    # beyond GitHub's 100 MiB per-file limit without adding useful data.
    compact=json.dumps(payload,ensure_ascii=False,separators=(",",":"))
    json_text=compact+"\n"
    js_text=(
        "/* Generated rolling future market board; canonical JSON mirror is future_market_board.json. */\n"
        "window.LJ_FUTURE_MARKET_BOARD="+compact+";\n"
    )
    max_bytes=95*1024*1024
    if max(len(json_text.encode("utf-8")),len(js_text.encode("utf-8")))>=max_bytes:
        raise SystemExit("Future-board artifact exceeds 95 MiB safety limit; last-known-good artifacts preserved.")
    tmp_json=OUT.with_suffix(".json.tmp")
    tmp_js=OUTJS.with_suffix(".js.tmp")
    tmp_json.write_text(json_text,encoding="utf-8")
    tmp_js.write_text(js_text,encoding="utf-8")
    check=json.loads(tmp_json.read_text(encoding="utf-8"))
    if check.get("schema_version")!="LJ-FUTURE-MARKET-1" or not tmp_js.stat().st_size:
        raise SystemExit("Future-board candidate validation failed; last-known-good artifacts preserved.")
    tmp_json.replace(OUT)
    tmp_js.replace(OUTJS)
    from lsi_publish_dp_payloads import main as publish_dp_payloads
    publish_dp_payloads()
    carried_total=sum(int(e.get("carried_game_winner_evaluations") or 0) for e in events)
    print(f"Future market board: {len(events)} upcoming event(s), {sum(len(e['props']) for e in events)} L&J-evaluated props, {ml_count} GAME_ML side(s), carried_forward_game_evals={carried_total}, started_events_pruned={started_events_pruned}.")

if __name__=="__main__":main()
