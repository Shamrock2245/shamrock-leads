from __future__ import annotations
"""Stats Router — FastAPI port of api/stats.py (13 endpoints)"""
import asyncio
import logging
import re as re_mod
import time
from datetime import datetime, timezone, timedelta

from fastapi import APIRouter, Query, Depends
from fastapi.responses import StreamingResponse

from dashboard.deps import get_collection
from dashboard.extensions import (
    ACTIVE_STATE_CODES,
    REGISTERED_COUNTIES,
    county_label,
    index_scraper_status_docs,
    merge_county_list_for_ui,
    parse_registered_county,
    resolve_scraper_status,
    scraper_source_state,
)
from dashboard.routers.helpers import serialize_doc, async_csv_streamer, attach_write_eligible
from dashboard.models.leads import LeadsQueryModel
from dashboard.services.intel_population import (
    SAFE_BOND,
    arrest_state_breakdown,
    canonical_state,
    county_clause,
    fetch_population,
    resolve_preset,
    state_clause,
    time_clause,
)

logger = logging.getLogger("shamrock.stats")

router = APIRouter(prefix="/api", tags=["stats"])

# Short in-process caches — distinct(county) and hourly activity are expensive
# relative to the paginated lead page itself.
_COUNTIES_CACHE: dict = {"ts": 0.0, "value": None}
_COUNTIES_TTL_SEC = 60.0
_ACTIVITY_CACHE: dict = {"ts": 0.0, "value": None}
_ACTIVITY_TTL_SEC = 30.0


def _build_leads_query(query: LeadsQueryModel):
    from dashboard.extensions import parse_registered_county

    q: dict = {}
    if query.status:
        q["lead_status"] = query.status

    def _state_cond(st: str):
        st_clean = st.strip().upper()
        if st_clean == "FL":
            return {"$or": [
                {"state": {"$in": ["FL", "fl", "Florida", "FLORIDA"]}},
                {"state": None},
                {"state": ""},
                {"state": {"$exists": False}},
            ]}
        else:
            return {"state": {"$in": [st_clean, st_clean.lower(), st_clean.title()]}}

    state_conds = []
    if getattr(query, "state", None) and query.state.strip():
        states = [s.strip().upper() for s in query.state.split(",") if s.strip()]
        if len(states) == 1:
            state_conds.append(_state_cond(states[0]))
        elif states:
            state_conds.append({"$or": [_state_cond(s) for s in states]})

    if query.county:
        cs = [c.strip() for c in query.county.split(",") if c.strip()]
        county_clauses = []
        for c in cs:
            name, st = parse_registered_county(c)
            escaped_name = re_mod.escape(name)
            c_regex = {"$regex": f"^{escaped_name}(?:\\s+County)?$", "$options": "i"}
            if st:
                s_cond = _state_cond(st)
                if "$or" in s_cond:
                    clause = {"$and": [{"county": c_regex}, {"$or": s_cond["$or"]}]}
                else:
                    clause = {"county": c_regex, **s_cond}
                county_clauses.append(clause)
            else:
                county_clauses.append({"county": c_regex})

        if len(county_clauses) == 1:
            county_clauses_item = county_clauses[0]
            if "$and" in county_clauses_item:
                if "$and" in q:
                    q["$and"].extend(county_clauses_item["$and"])
                else:
                    q["$and"] = county_clauses_item["$and"]
            else:
                for k, v in county_clauses_item.items():
                    q[k] = v
        elif county_clauses:
            if "$or" in q:
                q["$and"] = [{"$or": q.pop("$or")}, {"$or": county_clauses}]
            else:
                q["$or"] = county_clauses

    if state_conds:
        s_item = state_conds[0]
        if "$or" in s_item:
            if "$or" in q:
                q["$and"] = [{"$or": q.pop("$or")}, {"$or": s_item["$or"]}]
            elif "$and" in q:
                q["$and"].append({"$or": s_item["$or"]})
            else:
                q["$or"] = s_item["$or"]
        else:
            for k, v in s_item.items():
                q[k] = v

    if query.custody == "true":
        q["status"] = {"$regex": "custody|confined|held", "$options": "i"}
    elif query.custody == "released":
        q["status"] = {"$regex": "released|bonded|rts", "$options": "i"}
    if query.days:
        cut = datetime.now(timezone.utc) - timedelta(days=query.days)
        q["scraped_at"] = {"$gte": cut.strftime("%Y-%m-%dT%H:%M:%S")}
    if query.min_bond is not None:
        q["bond_amount"] = {"$gte": query.min_bond}
    if getattr(query, "min_score", None) is not None:
        q["lead_score"] = {"$gte": query.min_score}
    if getattr(query, "needs_bond", False):
        zero_bond_or = [
            {"bond_amount": {"$lte": 0}},
            {"bond_amount": None},
            {"bond_amount": ""},
            {"bond_amount": "0"},
            {"bond_amount": {"$exists": False}},
        ]
        if "$or" in q:
            existing = q.pop("$or")
            if "$and" in q:
                q["$and"].extend([{"$or": existing}, {"$or": zero_bond_or}])
            else:
                q["$and"] = [{"$or": existing}, {"$or": zero_bond_or}]
        elif "$and" in q:
            q["$and"].append({"$or": zero_bond_or})
        else:
            q["$or"] = zero_bond_or
    if query.search:
        escaped = re_mod.escape(query.search)
        sor = [
            {"full_name": {"$regex": escaped, "$options": "i"}},
            {"first_name": {"$regex": escaped, "$options": "i"}},
            {"last_name": {"$regex": escaped, "$options": "i"}},
            {"charges": {"$regex": escaped, "$options": "i"}},
            {"booking_number": {"$regex": escaped, "$options": "i"}},
            {"case_number": {"$regex": escaped, "$options": "i"}},
            {"address": {"$regex": escaped, "$options": "i"}},
            {"county": {"$regex": escaped, "$options": "i"}},
            {"state": {"$regex": escaped, "$options": "i"}},
        ]
        if "$or" in q:
            existing = q.pop("$or")
            if "$and" in q:
                q["$and"].append({"$or": existing})
                q["$and"].append({"$or": sor})
            else:
                q["$and"] = [{"$or": existing}, {"$or": sor}]
        else:
            q["$or"] = sor
    from dashboard.services.source_state_filter import fail_closed_exclusion

    named = [c.strip() for c in (query.county or "").split(",") if c.strip()]
    hide = fail_closed_exclusion(
        named, include_fail_closed=bool(getattr(query, "include_fail_closed", False)),
    )
    nor_clauses: list[dict] = []
    if hide and hide.get("$nor"):
        nor_clauses.extend(hide["$nor"])
    if getattr(query, "exclude_junk", False):
        from core.record_hygiene import junk_arrest_mongo_nor_clauses
        nor_clauses.extend(junk_arrest_mongo_nor_clauses())
    if nor_clauses:
        q["$nor"] = nor_clauses
    return q


@router.get("/status")
async def api_status():
    scraper_status_col = get_collection("scraper_status")
    arrests = get_collection("arrests")
    try:
        status_docs = []
        async for doc in scraper_status_col.find({}, {"_id": 0}):
            status_docs.append(doc)
        status_index = index_scraper_status_docs(status_docs)

        # Arrest counts keyed by County (ST) so Lee FL ≠ Lee GA
        arrest_by_label: dict[str, dict] = {}
        async for r in arrests.aggregate([
            {"$group": {
                "_id": {
                    "county": "$county",
                    "state": {"$toUpper": {"$ifNull": ["$state", "FL"]}},
                },
                "records": {"$sum": 1},
                "latest": {"$max": {"$ifNull": ["$updated_at", "$created_at"]}},
                "hot": {"$sum": {"$cond": [{"$gte": ["$lead_score", 70]}, 1, 0]}},
                "warm": {"$sum": {"$cond": [
                    {"$and": [{"$gte": ["$lead_score", 40]}, {"$lt": ["$lead_score", 70]}]},
                    1, 0,
                ]}},
            }},
        ]):
            grp = r.get("_id") or {}
            bare_raw = (grp.get("county") or "").strip()
            if not bare_raw:
                continue
            bare, st_from_label = parse_registered_county(bare_raw)
            st = (grp.get("state") or st_from_label or "FL").upper()
            label = county_label(bare, st)
            arrest_by_label[label] = r

        scrapers: dict[str, dict] = {}
        for label in REGISTERED_COUNTIES:
            bare, st = parse_registered_county(label)
            live = resolve_scraper_status(status_index, bare, st)
            arrest = arrest_by_label.get(label, {})
            if live:
                lr = live.get("last_run")
                live_status = (live.get("status") or "ok").lower()
                live_recs = int(live.get("records") or 0)
                # Normalize legacy ok+0 → empty for accurate fleet counts
                if live_status in ("ok", "healthy", "success") and live_recs <= 0:
                    live_status = "empty"
                if live_status == "auto_disabled" and live.get("auto_disabled") is False:
                    live_status = "error"  # manually re-enabled, awaiting next run
                scrapers[label] = {
                    "last_run": lr.isoformat() if isinstance(lr, datetime) else str(lr or ""),
                    "records": live_recs,
                    "hot_leads": live.get("hot_leads", 0),
                    "warm_leads": live.get("warm_leads", 0),
                    "cold_leads": live.get("cold_leads", 0),
                    "disqualified": live.get("disqualified", 0),
                    "duration_seconds": live.get("duration_seconds", 0),
                    "status": live_status,
                    "error": live.get("error"),
                    "run_count": live.get("run_count", 1),
                    # Inventory (all-time in arrests) vs last-run count
                    "total_records": arrest.get("records", 0) or live_recs,
                    "last_run_records": live_recs,
                    "source": "live",
                    "state": st or "FL",
                }
            elif arrest:
                lt = arrest.get("latest")
                scrapers[label] = {
                    "last_run": "",
                    "records": 0,
                    "hot_leads": arrest.get("hot", 0),
                    "warm_leads": arrest.get("warm", 0),
                    "cold_leads": 0,
                    "disqualified": 0,
                    "duration_seconds": 0,
                    # Historical inventory only — not a live productive run
                    "status": "never_run",
                    "error": None,
                    "run_count": 0,
                    "total_records": arrest["records"],
                    "last_run_records": 0,
                    "source": "arrests_aggregate",
                    "state": st or "FL",
                }
            else:
                scrapers[label] = {
                    "last_run": None, "records": 0, "hot_leads": 0, "warm_leads": 0,
                    "cold_leads": 0, "disqualified": 0, "duration_seconds": 0,
                    "status": "never_run", "error": None, "run_count": 0,
                    "total_records": 0, "source": "registered",
                    "state": st or "FL",
                }

        # Unregistered DB counties (if any) still surface once, labeled
        for label, arrest in arrest_by_label.items():
            if label in scrapers:
                continue
            lt = arrest.get("latest")
            scrapers[label] = {
                "last_run": lt.isoformat() if isinstance(lt, datetime) else str(lt or ""),
                "records": arrest["records"],
                "hot_leads": arrest.get("hot", 0),
                "warm_leads": arrest.get("warm", 0),
                "cold_leads": 0, "disqualified": 0, "duration_seconds": 0,
                "status": "ok", "error": None, "run_count": 1,
                "total_records": arrest["records"], "source": "arrests_aggregate",
                "state": parse_registered_county(label)[1] or "FL",
            }

        return {
            "started_at": datetime.now(timezone.utc).isoformat(),
            "scrapers": scrapers,
            "total_scraped": sum(s["total_records"] for s in scrapers.values()),
            "total_registered": len(REGISTERED_COUNTIES),
            "active_count": sum(1 for s in scrapers.values() if s["status"] == "ok"),
            "error_count": sum(1 for s in scrapers.values() if s["status"] == "error"),
            "auto_disabled_count": sum(1 for s in scrapers.values() if s["status"] == "auto_disabled"),
            "never_run_count": sum(1 for s in scrapers.values() if s["status"] == "never_run"),
            "total_hot_leads": sum(s["hot_leads"] for s in scrapers.values()),
            "total_warm_leads": sum(s["warm_leads"] for s in scrapers.values()),
            "cycle_count": 0,
        }
    except Exception as e:
        return {"error": str(e)}


@router.get("/mongo-stats")
async def api_mongo_stats():
    arrests = get_collection("arrests")
    try:
        total = await arrests.count_documents({})
        # Seed with labeled registry keys only — never mix bare + labeled.
        by_county = {c: 0 for c in REGISTERED_COUNTIES}
        async for doc in arrests.aggregate([
            {"$group": {
                "_id": {
                    "county": "$county",
                    "state": {"$toUpper": {"$ifNull": ["$state", "FL"]}},
                },
                "count": {"$sum": 1},
            }},
            {"$sort": {"count": -1}},
        ]):
            grp = doc.get("_id") or {}
            bare_raw = (grp.get("county") or "").strip()
            if not bare_raw:
                continue
            bare, st_from_label = parse_registered_county(bare_raw)
            st = (grp.get("state") or st_from_label or "FL").upper()
            label = county_label(bare, st)
            by_county[label] = by_county.get(label, 0) + doc["count"]
        hot = await arrests.count_documents({"lead_score": {"$gte": 70}})
        warm = await arrests.count_documents({"lead_score": {"$gte": 40, "$lt": 70}})
        cold = await arrests.count_documents({"lead_score": {"$gte": 20, "$lt": 40}})
        disq = await arrests.count_documents({"lead_score": {"$lt": 20}})
        cutoff = datetime.now(timezone.utc) - timedelta(hours=24)
        recent_hot = []
        async for doc in arrests.find(
            {"lead_score": {"$gte": 70}, "scraped_at": {"$gte": cutoff.isoformat()}},
            {"_id": 0, "full_name": 1, "county": 1, "charges": 1,
             "bond_amount": 1, "lead_score": 1, "bond_type": 1},
        ).sort("lead_score", -1).limit(20):
            recent_hot.append(doc)
        return {
            "total_records": total, "by_county": by_county,
            "scores": {"hot": hot, "warm": warm, "cold": cold, "disqualified": disq},
            "recent_hot_leads": recent_hot,
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }
    except Exception as e:
        return {"error": str(e)}


@router.get("/command")
async def api_command_center():
    arrests = get_collection("arrests")
    try:
        ready = await fetch_population(
            arrests, resolve_preset("bond_ready"), page=1, limit=25,
        )
        bond_ready = [attach_write_eligible(row) for row in ready["defendants"]]
        pipeline_total = ready["pipeline_total"]
        premium_est = ready["premium_estimate"]
        recent = []
        async for doc in arrests.find(
            {}, {"_id": 0, "full_name": 1, "county": 1, "state": 1, "bond_amount": 1,
                 "lead_score": 1, "lead_status": 1, "scraped_at": 1,
                 "status": 1, "charges": 1, "booking_number": 1},
        ).sort("scraped_at", -1).limit(10):
            recent.append(serialize_doc(doc))
        custody_merged: dict = {}
        async for d in arrests.aggregate([
            {"$addFields": {
                "_safe_bond": SAFE_BOND,
                "_custody_str": {"$ifNull": ["$status", {"$ifNull": ["$custody_status", ""]}]},
            }},
            {"$match": {"_custody_str": {"$regex": "custody|confined|held|booked", "$options": "i"}}},
            {"$group": {"_id": {"county": "$county", "state": "$state"},
                        "count": {"$sum": 1},
                        "total_bond": {"$sum": "$_safe_bond"}}},
        ]):
            grp = d.get("_id") or {}
            county_name = grp.get("county")
            if not county_name:
                continue
            code = canonical_state(grp.get("state")) or "FL"
            key = (str(county_name).casefold(), code)
            bucket = custody_merged.setdefault(key, {
                "county": county_name, "state": code, "count": 0, "total_bond": 0.0,
            })
            bucket["count"] += int(d.get("count") or 0)
            bucket["total_bond"] = round(bucket["total_bond"] + float(d.get("total_bond") or 0), 2)
        custody_by_county = sorted(
            custody_merged.values(), key=lambda row: row["total_bond"], reverse=True,
        )
        state_breakdown = await arrest_state_breakdown(arrests)
        return {
            "bond_ready": bond_ready, "pipeline_total": pipeline_total,
            "premium_estimate": premium_est, "bond_ready_count": ready["total"],
            "bond_ready_page": ready["page"], "bond_ready_pages": ready["pages"],
            "recent_activity": recent, "custody_by_county": custody_by_county,
            "state_breakdown": state_breakdown,
            "state_order": list(ACTIVE_STATE_CODES),
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }
    except Exception as exc:
        logger.error("[command] error: %s", type(exc).__name__, exc_info=True)
        return {"error": "Internal server error"}


async def _cached_counties_list(arrests) -> list:
    now = time.monotonic()
    if _COUNTIES_CACHE["value"] is not None and (now - _COUNTIES_CACHE["ts"]) < _COUNTIES_TTL_SEC:
        return _COUNTIES_CACHE["value"]
    db_counties = await arrests.distinct("county")
    counties_list = merge_county_list_for_ui(db_counties)
    _COUNTIES_CACHE["ts"] = now
    _COUNTIES_CACHE["value"] = counties_list
    return counties_list


async def _cached_scraped_last_hour(arrests) -> int:
    now = time.monotonic()
    if _ACTIVITY_CACHE["value"] is not None and (now - _ACTIVITY_CACHE["ts"]) < _ACTIVITY_TTL_SEC:
        return _ACTIVITY_CACHE["value"]
    hour_ago = datetime.now(timezone.utc) - timedelta(hours=1)
    # Prefer datetime compare (indexed); fall back to ISO string for mixed storage.
    scraped_last_hour = await arrests.count_documents({
        "$or": [
            {"scraped_at": {"$gte": hour_ago}},
            {"scraped_at": {"$gte": hour_ago.isoformat()}},
        ]
    })
    _ACTIVITY_CACHE["ts"] = now
    _ACTIVITY_CACHE["value"] = scraped_last_hour
    return scraped_last_hour


@router.get("/leads")
async def api_leads(
    query: LeadsQueryModel = Depends(),
):
    """Filterable, sortable leads list.

    Frontend (sl-data.js) defaults sort to ``scraped_at`` and expects an
    ``activity.scraped_last_hour`` field for the results meta line.
    """
    arrests = get_collection("arrests")
    try:
        mongo_query = _build_leads_query(query)
        if getattr(query, "has_indemnitor", False):
            from dashboard.services.defendant_enrichment import get_booking_numbers_with_indemnitor
            indem_bookings = await get_booking_numbers_with_indemnitor()
            if not indem_bookings:
                from config.write_counties import WRITE_ELIGIBLE_COUNTIES
                from dashboard.services.source_state_filter import (
                    default_write_book_counties,
                    fail_closed_labels,
                )
                counties_list, scraped_last_hour = await asyncio.gather(
                    _cached_counties_list(arrests),
                    _cached_scraped_last_hour(arrests),
                )
                return {
                    "leads": [], "total": 0, "page": query.page, "limit": query.limit,
                    "pages": 1, "counties": counties_list,
                    "write_counties": default_write_book_counties(WRITE_ELIGIBLE_COUNTIES),
                    "fail_closed_counties": list(fail_closed_labels()),
                    "include_fail_closed": bool(query.include_fail_closed),
                    "activity": {"scraped_last_hour": scraped_last_hour},
                    "desk_summary": {
                        "page_bond_total": 0.0, "page_premium_est": 0.0,
                        "hot_count": 0, "outreach_ready_count": 0,
                        "has_indemnitor_count": 0, "paperwork_ready_count": 0,
                    },
                    "query": {
                        "status": query.status, "county": query.county,
                        "state": getattr(query, "state", "") or "",
                        "search": query.search, "sort": query.sort or "scraped_at",
                        "order": query.order,
                    },
                }
            if "$and" in mongo_query:
                mongo_query["$and"].append({"booking_number": {"$in": sorted(indem_bookings)}})
            else:
                mongo_query["booking_number"] = {"$in": sorted(indem_bookings)}

        # Align with frontend default (scraped_at) and LeadsQueryModel default.
        sort_map = {
            "scraped_at": "scraped_at",
            "lead_score": "lead_score",
            "bond_amount": "bond_amount",
            "booking_date": "booking_date",
            "full_name": "full_name",
            "county": "county",
            "arrest_date": "arrest_date",
            "created_at": "created_at",
            "state": "state",
            "lead_status": "lead_status",
        }
        mongo_sort = sort_map.get(query.sort or "scraped_at", "scraped_at")
        sort_order = -1 if query.order == "desc" else 1
        skip = (query.page - 1) * query.limit
        projection = {
            "_id": 0, "full_name": 1, "first_name": 1, "last_name": 1,
            "booking_number": 1, "county": 1, "state": 1, "charges": 1, "bond_amount": 1,
            "bond_type": 1, "lead_score": 1, "lead_status": 1, "status": 1,
            "custody_status": 1, "arrest_date": 1, "booking_date": 1, "booking_time": 1,
            "court_date": 1, "court_time": 1, "court_location": 1, "case_number": 1,
            "dob": 1, "sex": 1, "race": 1, "address": 1, "detail_url": 1, "facility": 1,
            "mugshot_url": 1, "scraped_at": 1, "created_at": 1, "charge_details": 1,
            "poa_number": 1, "fta_risk_score": 1, "fta_risk_level": 1,
            "fta_risk_confidence": 1, "extra_data": 1,
        }

        async def _fetch_page():
            leads_list = []
            # When sorting by lead_score or bond_amount, break ties by scraped_at desc
            sort_spec = [(mongo_sort, sort_order)]
            if mongo_sort in ("lead_score", "bond_amount"):
                sort_spec.append(("scraped_at", -1))
            sort_spec.append(("booking_number", -1))
            cursor = (
                arrests.find(mongo_query, projection)
                .sort(sort_spec)
                .skip(skip)
                .limit(query.limit)
            )
            async for doc in cursor:
                leads_list.append(serialize_doc(doc))
            return leads_list

        async def _fetch_past():
            search = (query.search or "").strip()
            if len(search) < 2:
                return []
            # History is search-only and belongs on page 1. Custody filters
            # are jail-roster states that past bonds do not have.
            if query.page and query.page > 1:
                return []
            if query.custody:
                return []
            from dashboard.services.past_bond_search import search_past_bonds
            counties = [c.strip() for c in (query.county or "").split(",") if c.strip()]
            county = counties[0] if len(counties) == 1 else ""
            past = await search_past_bonds(search, county=county, limit=query.limit)
            if query.min_bond:
                past = [p for p in past if float(p.get("bond_amount") or 0) >= query.min_bond]
            return past

        # Parallelize independent Mongo work so county filters feel snappy
        total, leads_list, counties_list, scraped_last_hour, past_bonds = await asyncio.gather(
            arrests.count_documents(mongo_query),
            _fetch_page(),
            _cached_counties_list(arrests),
            _cached_scraped_last_hour(arrests),
            _fetch_past(),
        )
        if past_bonds:
            from dashboard.services.past_bond_search import (
                merge_leads_with_past_bonds,
                unique_past_count,
            )
            added = unique_past_count(leads_list, past_bonds)
            leads_list = merge_leads_with_past_bonds(leads_list, past_bonds, limit=query.limit)
            total = total + added

        desk_summary = None
        if getattr(query, "enrich", False):
            from dashboard.services.defendant_enrichment import enrich_leads_for_desk
            desk_summary = await enrich_leads_for_desk(leads_list)

        from config.write_counties import WRITE_ELIGIBLE_COUNTIES
        from dashboard.services.source_state_filter import (
            default_write_book_counties,
            fail_closed_labels,
        )
        payload = {
            "leads": leads_list, "total": total, "page": query.page, "limit": query.limit,
            "pages": max(1, (total + query.limit - 1) // query.limit),
            "counties": counties_list,
            "write_counties": default_write_book_counties(WRITE_ELIGIBLE_COUNTIES),
            "fail_closed_counties": list(fail_closed_labels()),
            "include_fail_closed": bool(query.include_fail_closed),
            "activity": {
                "scraped_last_hour": scraped_last_hour,
            },
            "query": {
                "status": query.status,
                "county": query.county,
                "state": getattr(query, "state", "") or "",
                "search": query.search,
                "sort": query.sort or "scraped_at",
                "order": query.order,
            },
        }
        if desk_summary is not None:
            payload["desk_summary"] = desk_summary
        return payload
    except Exception as e:
        return {"error": str(e)}


@router.get("/leads/export")
async def api_leads_export(
    query: LeadsQueryModel = Depends(),
):
    arrests = get_collection("arrests")
    try:
        mongo_query = _build_leads_query(query)
        sort_map = {
            "scraped_at": "scraped_at",
            "lead_score": "lead_score",
            "bond_amount": "bond_amount",
            "booking_date": "booking_date",
            "full_name": "full_name",
            "county": "county",
            "arrest_date": "arrest_date",
            "created_at": "created_at",
            "state": "state",
            "lead_status": "lead_status",
        }
        mongo_sort = sort_map.get(query.sort or "scraped_at", "scraped_at")
        sort_order = -1 if query.order == "desc" else 1
        columns = [
            "full_name", "county", "state", "charges", "bond_amount", "bond_type",
            "lead_score", "lead_status", "status", "booking_number",
            "arrest_date", "booking_date", "court_date", "court_location",
            "case_number", "dob", "sex", "race", "address", "facility", "detail_url",
            "scraped_at",
        ]

        cursor = arrests.find(mongo_query, {"_id": 0}).sort(mongo_sort, sort_order).limit(5000)
        ts = datetime.now().strftime("%Y%m%d_%H%M")

        return StreamingResponse(
            async_csv_streamer(cursor, fieldnames=columns),
            media_type="text/csv",
            headers={"Content-Disposition": f"attachment; filename=shamrock_leads_{ts}.csv"},
        )
    except Exception as e:
        return {"error": str(e)}


@router.get("/leads/fail-closed-counties")
async def api_leads_fail_closed_counties():
    """Labels the lead presets must drop (no proven source booking key).

    The SWFL / Florida / Write Book presets load this before seeding the
    county filter, so a preset never names a fail_closed county (a named
    county is an opt-in on ``/api/leads``).
    """
    from dashboard.services.source_state_filter import fail_closed_labels

    return {"fail_closed_counties": list(fail_closed_labels())}


@router.get("/leads/{booking_number}")
async def api_lead_detail(booking_number: str):
    arrests = get_collection("arrests")
    try:
        doc = await arrests.find_one({"booking_number": booking_number}, {"_id": 0})
        if not doc:
            try:
                doc = await arrests.find_one({"booking_number": int(booking_number)}, {"_id": 0})
            except (ValueError, TypeError):
                pass
        if not doc:
            return {"error": "Not found"}
        return serialize_doc(doc)
    except Exception as e:
        return {"error": str(e)}


@router.get("/stats")
async def api_overview_stats():
    arrests = get_collection("arrests")
    total = await arrests.count_documents({})
    counties = await arrests.distinct("county")
    today_start = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    today_str_iso = today_start.strftime("%Y-%m-%d")
    today_str_us = today_start.strftime("%m/%d/%Y")
    today_count = await arrests.count_documents({
        "$or": [
            {"first_seen_at": {"$gte": today_start}},
            {"booking_date": {"$in": [today_str_iso, today_str_us]}},
            {"arrest_date": {"$in": [today_str_iso, today_str_us]}},
        ]
    })
    bond_stats = []
    async for r in arrests.aggregate([
        {"$match": {"bond_amount": {"$gt": 0}}},
        {"$group": {"_id": None, "avg_bond": {"$avg": "$bond_amount"},
                    "max_bond": {"$max": "$bond_amount"}, "total_bond": {"$sum": "$bond_amount"}}},
    ]):
        bond_stats.append(r)
    bond = bond_stats[0] if bond_stats else {"avg_bond": 0, "max_bond": 0, "total_bond": 0}
    high_value = await arrests.count_documents({"bond_amount": {"$gte": 2500}})
    return {
        "total_arrests": total, "counties_active": len(counties), "today_new": today_count,
        "avg_bond": round(bond.get("avg_bond", 0), 2),
        "max_bond": round(bond.get("max_bond", 0), 2),
        "total_bond_value": round(bond.get("total_bond", 0), 2),
        "high_value_leads": high_value,
    }


@router.get("/arrests")
async def api_arrests_list(
    county: str = "", search: str = "", min_bond: str = "",
    page: int = Query(1, ge=1), limit: int = Query(50, ge=1, le=200),
    sort: str = "booking_date", dir: int = -1,
):
    arrests = get_collection("arrests")
    query: dict = {}
    if county:
        query["county"] = county
    if search:
        query["$or"] = [
            {"full_name": {"$regex": search, "$options": "i"}},
            {"first_name": {"$regex": search, "$options": "i"}},
            {"last_name": {"$regex": search, "$options": "i"}},
            {"charges": {"$regex": search, "$options": "i"}},
            {"booking_number": {"$regex": search, "$options": "i"}},
            {"case_number": {"$regex": search, "$options": "i"}},
            {"address": {"$regex": search, "$options": "i"}},
        ]
    if min_bond:
        query["bond_amount"] = {"$gte": float(min_bond)}
    total = await arrests.count_documents(query)
    results = []
    async for doc in arrests.find(query, {"_id": 0, "extra": 0}).sort(sort, dir).skip((page - 1) * limit).limit(limit):
        results.append(serialize_doc(doc))
    return {"arrests": results, "total": total, "page": page,
            "pages": max(1, (total + limit - 1) // limit)}


@router.get("/bond-distribution")
async def api_bond_distribution():
    arrests = get_collection("arrests")
    results = []
    async for r in arrests.aggregate([
        {"$match": {"bond_amount": {"$gt": 0}}},
        {"$bucket": {
            "groupBy": "$bond_amount",
            "boundaries": [0, 500, 1000, 2500, 5000, 10000, 25000, 50000, 100000, 500000, 1000001],
            "default": "1000001+",
            "output": {"count": {"$sum": 1}},
        }},
    ]):
        results.append(r)
    labels = ["$0-500", "$500-1K", "$1K-2.5K", "$2.5K-5K", "$5K-10K",
              "$10K-25K", "$25K-50K", "$50K-100K", "$100K-500K", "$500K+"]
    counts = [0] * len(labels)
    idx_map = {0: 0, 500: 1, 1000: 2, 2500: 3, 5000: 4, 10000: 5, 25000: 6, 50000: 7, 100000: 8, 500000: 9}
    for r in results:
        counts[idx_map.get(r["_id"], 9)] = r["count"]
    return {"labels": labels, "counts": counts}


@router.get("/top-charges")
async def api_top_charges():
    arrests = get_collection("arrests")
    results = []
    async for r in arrests.aggregate([
        {"$match": {"charges": {"$exists": True, "$ne": ""}}},
        {"$project": {"words": {"$split": [{"$toUpper": "$charges"}, " | "]}}},
        {"$unwind": "$words"},
        {"$group": {"_id": "$words", "count": {"$sum": 1}}},
        {"$sort": {"count": -1}}, {"$limit": 15},
    ]):
        results.append({"charge": r["_id"], "count": r["count"]})
    return results


@router.get("/bounty-board")
async def api_bounty_board(
    county: str = "", sort: str = "bond_amount", dir: int = -1,
    page: int = Query(1, ge=1), limit: int = Query(50, ge=1, le=200),
):
    arrests = get_collection("arrests")
    query = {"bond_amount": {"$gte": 2500}, "bond_paid": {"$nin": ["YES", "POSTED", "BONDED"]}}
    if county:
        query["county"] = county
    total = await arrests.count_documents(query)
    results = []
    async for doc in arrests.find(query, {"_id": 0}).sort(sort, dir).skip((page - 1) * limit).limit(limit):
        results.append(serialize_doc(doc))
    return {"targets": results, "total": total, "page": page,
            "pages": max(1, (total + limit - 1) // limit)}


@router.get("/timeline")
async def api_timeline():
    arrests = get_collection("arrests")
    results = []
    async for r in arrests.aggregate([
        {"$addFields": {"date_str": {
            "$cond": {
                "if": {"$ne": [{"$type": "$created_at"}, "missing"]},
                "then": {"$dateToString": {"format": "%Y-%m-%d", "date": "$created_at"}},
                "else": "$booking_date",
            }
        }}},
        {"$group": {"_id": {"date": "$date_str", "county": "$county"}, "count": {"$sum": 1}}},
        {"$sort": {"_id.date": 1}},
    ]):
        results.append(r)
    dates = sorted(set(r["_id"]["date"] for r in results if r["_id"]["date"]))
    counties = sorted(set(r["_id"]["county"] for r in results if r["_id"]["county"]))
    series = {c: {d: 0 for d in dates} for c in counties}
    for r in results:
        d, c = r["_id"].get("date"), r["_id"].get("county")
        if d and c and c in series:
            series[c][d] = r["count"]
    return {"dates": dates, "series": {c: list(series[c].values()) for c in counties}}


def _health_status_for_row(
    *,
    enabled: bool,
    live: dict,
    last_run: datetime | None,
    latest: datetime | None,
    now: datetime,
) -> tuple[str, float]:
    """Return (status, hours_since_update) for a scraper-health row.

    Accuracy rules (dashboard KPIs):
      - healthy / ok  → last run succeeded **with records** and is recent
      - empty         → last run finished with 0 records (soft-fail / empty roster / stub)
      - error         → last run raised
      - auto_disabled → 5 consecutive failures; skipped until canary/manual re-enable
      - never_run     → no live scraper_status run (historical arrest data alone ≠ healthy)
    """
    if not enabled:
        hours = (now - last_run).total_seconds() / 3600 if last_run else 999.0
        return "disabled", hours

    raw = (live.get("status") or "").lower().strip()
    last_records = int(live.get("records") or 0)

    # Auto-disabled after N consecutive failures (BaseScraper resilience).
    # Never ok/empty. If an operator already cleared the flag, the last real
    # outcome was still a failure → error until the next run lands.
    if raw == "auto_disabled":
        hours = (now - last_run).total_seconds() / 3600 if last_run else 999.0
        if live.get("auto_disabled") is False:
            return "error", hours
        return "auto_disabled", hours

    if raw in ("error", "failed", "fail"):
        hours = (now - last_run).total_seconds() / 3600 if last_run else 999.0
        return "error", hours

    # Source-contract guard run — not an empty roster; Health Source Guards KPI
    # keys off source_state, but status must not map into Empty.
    if raw in ("fail_closed", "source_guard", "guarded"):
        hours = (now - last_run).total_seconds() / 3600 if last_run else 999.0
        return "fail_closed", hours

    # Explicit empty / blocked soft-fail — never count as Active
    if raw in ("empty", "no_data", "blocked", "unavailable"):
        hours = (now - last_run).total_seconds() / 3600 if last_run else 999.0
        return "empty", hours

    if last_run:
        hours = (now - last_run).total_seconds() / 3600
        # Legacy "ok" with 0 records (pre-fix writers) → empty
        if raw in ("ok", "healthy", "success") and last_records <= 0:
            return "empty", hours
        # Productive run — recency tiers
        if raw in ("ok", "healthy", "success") or last_records > 0:
            if hours < 3:
                return "healthy", hours
            if hours < 6:
                return "stale", hours
            if hours < 24:
                return "warning", hours
            return "offline", hours
        return "empty", hours

    # Arrests in Mongo without a live run: show inventory, not "healthy"
    if latest:
        hours = (now - latest).total_seconds() / 3600
        return "never_run", hours

    return "never_run", 999.0


def _iso_or_none(value):
    if isinstance(value, datetime):
        return value.isoformat()
    return value or None


@router.get("/scraper-health")
async def api_scraper_health():
    """Per-county scraper health — one row per registered ``County (ST)`` label.

    Arrests and scraper_status historically used bare county names. This
    endpoint is registry-first so Lee (FL) never collides with Lee (GA) and
    the UI never shows both bare ``Lee`` and labeled ``Lee (FL)``.
    """
    try:
        scraper_status_col = get_collection("scraper_status")
        scraper_config_col = get_collection("scraper_config")
        arrests = get_collection("arrests")
        now = datetime.now(timezone.utc)
        h24_ago = now - timedelta(hours=24)

        # Arrest stats keyed by County (ST)
        results_map: dict[str, dict] = {}
        async for r in arrests.aggregate([
            {"$group": {
                "_id": {
                    "county": "$county",
                    "state": {"$toUpper": {"$ifNull": ["$state", "FL"]}},
                },
                "total_records": {"$sum": 1},
                # Prefer live scrape time; fall back to created_at for legacy docs
                "latest_record": {"$max": {"$ifNull": ["$scraped_at", "$created_at"]}},
                "latest_scrape": {"$max": {"$ifNull": ["$scraped_at", "$scrape_timestamp"]}},
                "avg_bond": {"$avg": {"$cond": [{"$gt": ["$bond_amount", 0]}, "$bond_amount", None]}},
                "max_bond": {"$max": "$bond_amount"},
                "total_bond": {"$sum": "$bond_amount"},
                "in_custody": {"$sum": {"$cond": [
                    {"$in": [
                        {"$toLower": {"$ifNull": ["$custody_status", {"$ifNull": ["$status", ""]}]}},
                        ["in custody", "in-custody", "incustody", "confined", "held", "booked"],
                    ]},
                    1, 0,
                ]}},
                "hot_leads": {"$sum": {"$cond": [{"$gte": ["$lead_score", 70]}, 1, 0]}},
                "warm_leads": {"$sum": {"$cond": [
                    {"$and": [{"$gte": ["$lead_score", 40]}, {"$lt": ["$lead_score", 70]}]},
                    1, 0,
                ]}},
            }},
        ]):
            grp = r.get("_id") or {}
            bare_raw = (grp.get("county") or "").strip()
            if not bare_raw:
                continue
            bare, st_from_label = parse_registered_county(bare_raw)
            st = (grp.get("state") or st_from_label or "FL").upper()
            results_map[county_label(bare, st)] = r

        counts_24h: dict[str, int] = {}
        h24_iso = h24_ago.isoformat()
        async for r in arrests.aggregate([
            {"$match": {"$or": [
                {"scraped_at": {"$gte": h24_ago}},
                {"scraped_at": {"$gte": h24_iso}},
                {"created_at": {"$gte": h24_ago}},
                {"created_at": {"$gte": h24_iso}},
            ]}},
            {"$group": {
                "_id": {
                    "county": "$county",
                    "state": {"$toUpper": {"$ifNull": ["$state", "FL"]}},
                },
                "count_24h": {"$sum": 1},
            }},
        ]):
            grp = r.get("_id") or {}
            bare_raw = (grp.get("county") or "").strip()
            if not bare_raw:
                continue
            bare, st_from_label = parse_registered_county(bare_raw)
            st = (grp.get("state") or st_from_label or "FL").upper()
            counts_24h[county_label(bare, st)] = r["count_24h"]

        status_docs = []
        async for doc in scraper_status_col.find({}, {"_id": 0}):
            status_docs.append(doc)
        status_index = index_scraper_status_docs(status_docs)

        config_map: dict[str, dict] = {}
        async for doc in scraper_config_col.find({}, {"_id": 0}):
            county = doc.get("county")
            if county:
                config_map[county] = doc
                if doc.get("county_label"):
                    config_map[doc["county_label"]] = doc

        out = []
        seen_labels: set[str] = set()

        for label in sorted(REGISTERED_COUNTIES):
            bare, st = parse_registered_county(label)
            st = st or "FL"
            seen_labels.add(label)

            r = results_map.get(label, {})
            live = resolve_scraper_status(status_index, bare, st)
            cfg = (
                config_map.get(label)
                or config_map.get(bare)
                or config_map.get(county_label(bare, st))
                or {}
            )

            latest = r.get("latest_record") or r.get("latest_scrape")
            if isinstance(latest, datetime) and latest.tzinfo is None:
                latest = latest.replace(tzinfo=timezone.utc)

            last_run = live.get("last_run")
            if isinstance(last_run, datetime) and last_run.tzinfo is None:
                last_run = last_run.replace(tzinfo=timezone.utc)
            if not isinstance(last_run, datetime):
                last_run = None
            if not isinstance(latest, datetime):
                latest = None

            enabled = cfg.get("enabled", True) is not False
            base_status, ui_hours = _health_status_for_row(
                enabled=enabled,
                live=live or {},
                last_run=last_run,
                latest=latest,
                now=now,
            )

            last_run_records = int((live or {}).get("records") or 0)
            out.append({
                "county": bare,
                "county_label": label,
                "state": st,
                "source_state": scraper_source_state(label),
                "total_records": r.get("total_records", 0),
                "last_run_records": last_run_records,
                "in_custody": r.get("in_custody", 0),
                "records_24h": counts_24h.get(label, 0),
                "latest_record": latest.isoformat() if latest else "",
                "last_run": last_run.isoformat() if last_run else "",
                "hours_since_update": round(ui_hours, 1),
                "status": base_status,
                "raw_status": (live or {}).get("status") or "",
                "avg_bond": round(r.get("avg_bond") or 0, 2),
                "max_bond": round(r.get("max_bond") or 0, 2),
                "total_bond": round(r.get("total_bond") or 0, 2),
                "hot_leads": r.get("hot_leads", 0),
                "warm_leads": r.get("warm_leads", 0),
                "duration_seconds": (live or {}).get("duration_seconds", 0),
                "run_count": (live or {}).get("run_count", 0),
                "error": (live or {}).get("error"),
                "enabled": enabled,
                "error_class": (live or {}).get("last_error_class"),
                "consecutive_failures": int((live or {}).get("consecutive_failures") or 0),
                "auto_disabled": bool((live or {}).get("auto_disabled")),
                "auto_disabled_at": _iso_or_none((live or {}).get("auto_disabled_at")),
            })

        # Surface unregistered arrest counties once (labeled), no bare dupes
        for label, r in sorted(
            results_map.items(),
            key=lambda x: -x[1].get("total_records", 0),
        ):
            if label in seen_labels:
                continue
            bare, st = parse_registered_county(label)
            st = st or "FL"
            live = resolve_scraper_status(status_index, bare, st)
            latest = r.get("latest_record") or r.get("latest_scrape")
            if isinstance(latest, datetime) and latest.tzinfo is None:
                latest = latest.replace(tzinfo=timezone.utc)
            last_run = (live or {}).get("last_run")
            if isinstance(last_run, datetime) and last_run.tzinfo is None:
                last_run = last_run.replace(tzinfo=timezone.utc)
            if not isinstance(last_run, datetime):
                last_run = None
            if not isinstance(latest, datetime):
                latest = None
            base_status, ui_hours = _health_status_for_row(
                enabled=True,
                live=live or {},
                last_run=last_run,
                latest=latest,
                now=now,
            )
            out.append({
                "county": bare,
                "county_label": label,
                "state": st,
                "source_state": "unregistered_history",
                "total_records": r.get("total_records", 0),
                "in_custody": r.get("in_custody", 0),
                "records_24h": counts_24h.get(label, 0),
                "latest_record": latest.isoformat() if latest else "",
                "last_run": last_run.isoformat() if last_run else "",
                "hours_since_update": round(ui_hours, 1),
                "status": base_status,
                "avg_bond": round(r.get("avg_bond") or 0, 2),
                "max_bond": round(r.get("max_bond") or 0, 2),
                "total_bond": round(r.get("total_bond") or 0, 2),
                "hot_leads": r.get("hot_leads", 0),
                "warm_leads": r.get("warm_leads", 0),
                "duration_seconds": (live or {}).get("duration_seconds", 0),
                "run_count": (live or {}).get("run_count", 0),
                "error": (live or {}).get("error"),
                "enabled": True,
            })

        return out
    except Exception as exc:
        # PII-safe: full traceback may contain query params with names/booking numbers
        logger.error("[stats] api_scraper_health error: %s", type(exc).__name__, exc_info=True)
        return {"error": "Internal server error"}


@router.get("/counties")
async def api_counties_stats():
    arrests = get_collection("arrests")
    results = []
    async for r in arrests.aggregate([
        {"$group": {
            "_id": "$county", "total": {"$sum": 1},
            "in_custody": {"$sum": {"$cond": [
                {"$regexMatch": {"input": {"$ifNull": ["$status", ""]}, "regex": "custody|confined|held", "options": "i"}},
                1, 0,
            ]}},
            "avg_bond": {"$avg": {"$cond": [{"$gt": ["$bond_amount", 0]}, "$bond_amount", None]}},
            "max_bond": {"$max": "$bond_amount"}, "total_bond": {"$sum": "$bond_amount"},
            "latest_scrape": {"$max": "$scrape_timestamp"},
        }},
        {"$sort": {"total": -1}},
    ]):
        results.append({
            "county": r["_id"], "total": r["total"], "in_custody": r["in_custody"],
            "avg_bond": round(r["avg_bond"] or 0, 2), "max_bond": round(r["max_bond"] or 0, 2),
            "total_bond": round(r["total_bond"] or 0, 2), "latest_scrape": r["latest_scrape"],
        })
    return results


# ══════════════════════════════════════════════════════════════════════════════
#  BOND INTELLIGENCE — Multi-State Bond Analytics
# ══════════════════════════════════════════════════════════════════════════════

@router.get("/bond-intelligence")
async def api_bond_intelligence(
    state: str = Query("", description="Filter by state code: FL, GA, SC, NC"),
    county: str = Query("", description="Filter by county name"),
    days: int = Query(30, ge=1, le=365, description="Lookback window in days"),
):
    """Comprehensive bond intelligence — totals, averages, distributions, top charges, trends."""
    arrests = get_collection("arrests")
    now = datetime.now(timezone.utc)
    cutoff = now - timedelta(days=days)
    match_clauses = [time_clause(cutoff)]
    if state:
        match_clauses.append(state_clause(state))
    if county:
        match_clauses.append(county_clause(county))
    match_stage: dict = match_clauses[0] if len(match_clauses) == 1 else {"$and": match_clauses}

    safe_bond_fields = {
        "$addFields": {
            "_safe_bond": SAFE_BOND,
            "_custody_str": {
                "$ifNull": ["$status", {"$ifNull": ["$custody_status", ""]}]
            },
        }
    }

    try:
        summary_result = {}
        async for doc in arrests.aggregate([
            {"$match": match_stage},
            safe_bond_fields,
            {"$group": {
                "_id": None,
                "total_arrests": {"$sum": 1},
                "total_bond_value": {"$sum": "$_safe_bond"},
                "avg_bond": {"$avg": {"$cond": [{"$gt": ["$_safe_bond", 0]}, "$_safe_bond", None]}},
                "max_bond": {"$max": "$_safe_bond"},
                "with_bond": {"$sum": {"$cond": [{"$gt": ["$_safe_bond", 0]}, 1, 0]}},
                "no_bond": {"$sum": {"$cond": [{"$lte": ["$_safe_bond", 0]}, 1, 0]}},
                "in_custody": {"$sum": {"$cond": [
                    {"$regexMatch": {"input": "$_custody_str", "regex": "custody|confined|held|booked", "options": "i"}},
                    1, 0,
                ]}},
                "writable": {"$sum": {"$cond": [
                    {"$and": [
                        {"$gt": ["$_safe_bond", 0]},
                        {"$regexMatch": {"input": "$_custody_str", "regex": "custody|confined|held|booked", "options": "i"}},
                    ]},
                    1, 0,
                ]}},
                "hot_leads": {"$sum": {"$cond": [
                    {"$gte": [{"$ifNull": ["$lead_score", 0]}, 70]},
                    1, 0,
                ]}},
                "est_premium": {"$sum": {"$cond": [
                    {"$gt": ["$_safe_bond", 0]},
                    {"$max": [100.0, {"$multiply": ["$_safe_bond", 0.10]}]},
                    0.0,
                ]}},
            }},
        ], allowDiskUse=True):
            summary_result = doc

        by_state = []
        async for doc in arrests.aggregate([
            {"$match": match_stage},
            safe_bond_fields,
            {"$group": {
                "_id": "$state",
                "total_arrests": {"$sum": 1},
                "total_bond": {"$sum": "$_safe_bond"},
                "avg_bond": {"$avg": {"$cond": [{"$gt": ["$_safe_bond", 0]}, "$_safe_bond", None]}},
                "max_bond": {"$max": "$_safe_bond"},
                "with_bond": {"$sum": {"$cond": [{"$gt": ["$_safe_bond", 0]}, 1, 0]}},
                "est_premium": {"$sum": {"$cond": [
                    {"$gt": ["$_safe_bond", 0]},
                    {"$max": [100.0, {"$multiply": ["$_safe_bond", 0.10]}]},
                    0.0,
                ]}},
            }},
            {"$sort": {"est_premium": -1}},
        ], allowDiskUse=True):
            by_state.append({
                "state": doc["_id"] or "Unknown",
                "total_arrests": doc["total_arrests"],
                "total_bond": round(doc["total_bond"] or 0, 2),
                "avg_bond": round(doc["avg_bond"] or 0, 2),
                "max_bond": round(doc["max_bond"] or 0, 2),
                "with_bond": doc["with_bond"],
                "est_premium": round(doc.get("est_premium") or 0, 2),
            })

        by_county = []
        async for doc in arrests.aggregate([
            {"$match": match_stage},
            safe_bond_fields,
            {"$group": {
                "_id": {"county": "$county", "state": "$state"},
                "total_arrests": {"$sum": 1},
                "total_bond": {"$sum": "$_safe_bond"},
                "avg_bond": {"$avg": {"$cond": [{"$gt": ["$_safe_bond", 0]}, "$_safe_bond", None]}},
                "max_bond": {"$max": "$_safe_bond"},
                "with_bond": {"$sum": {"$cond": [{"$gt": ["$_safe_bond", 0]}, 1, 0]}},
                "writable": {"$sum": {"$cond": [
                    {"$and": [
                        {"$gt": ["$_safe_bond", 0]},
                        {"$regexMatch": {"input": "$_custody_str", "regex": "custody|confined|held|booked", "options": "i"}},
                    ]},
                    1, 0,
                ]}},
                "hot_leads": {"$sum": {"$cond": [
                    {"$gte": [{"$ifNull": ["$lead_score", 0]}, 70]},
                    1, 0,
                ]}},
                "est_premium": {"$sum": {"$cond": [
                    {"$gt": ["$_safe_bond", 0]},
                    {"$max": [100.0, {"$multiply": ["$_safe_bond", 0.10]}]},
                    0.0,
                ]}},
            }},
            {"$sort": {"est_premium": -1}},
            {"$limit": 25},
        ], allowDiskUse=True):
            by_county.append({
                "county": doc["_id"]["county"] or "Unknown",
                "state": doc["_id"]["state"] or "Unknown",
                "total_arrests": doc["total_arrests"],
                "total_bond": round(doc["total_bond"] or 0, 2),
                "avg_bond": round(doc["avg_bond"] or 0, 2),
                "max_bond": round(doc["max_bond"] or 0, 2),
                "with_bond": doc["with_bond"],
                "writable": doc.get("writable", 0),
                "hot_leads": doc.get("hot_leads", 0),
                "est_premium": round(doc.get("est_premium") or 0, 2),
            })

        distribution = []
        bucket_labels = {1: "$1\u2013$499", 500: "$500\u2013$999", 1000: "$1K\u2013$2.4K", 2500: "$2.5K\u2013$4.9K",
                         5000: "$5K\u2013$9.9K", 10000: "$10K\u2013$24.9K", 25000: "$25K\u2013$49.9K",
                         50000: "$50K\u2013$99.9K", 100000: "$100K\u2013$499.9K", 500000: "$500K+"}
        try:
            async for doc in arrests.aggregate([
                {"$match": match_stage},
                safe_bond_fields,
                {"$match": {"_safe_bond": {"$gt": 0}}},
                {"$bucket": {
                    "groupBy": "$_safe_bond",
                    "boundaries": [1, 500, 1000, 2500, 5000, 10000, 25000, 50000, 100000, 500000, 9999999],
                    "default": "Other",
                    "output": {"count": {"$sum": 1}, "total": {"$sum": "$_safe_bond"}},
                }},
            ]):
                distribution.append({
                    "range": bucket_labels.get(doc["_id"], str(doc["_id"])),
                    "count": doc["count"],
                    "total": round(doc["total"] or 0, 2),
                })
        except Exception as dist_err:
            logger.warning("[stats] bond-intelligence distribution aggregation failed: %s", dist_err)

        top_charges = []
        try:
            async for doc in arrests.aggregate([
                {"$match": match_stage},
                safe_bond_fields,
                {"$match": {"_safe_bond": {"$gt": 0}}},
                {"$unwind": {"path": "$charges", "preserveNullAndEmptyArrays": False}},
                {"$group": {"_id": "$charges", "count": {"$sum": 1},
                            "total_bond": {"$sum": "$_safe_bond"}, "avg_bond": {"$avg": "$_safe_bond"}}},
                {"$sort": {"total_bond": -1}},
                {"$limit": 20},
            ]):
                if doc["_id"] and len(str(doc["_id"])) > 2:
                    top_charges.append({
                        "charge": str(doc["_id"])[:80], "count": doc["count"],
                        "total_bond": round(doc["total_bond"] or 0, 2),
                        "avg_bond": round(doc["avg_bond"] or 0, 2),
                    })
        except Exception as charges_err:
            logger.warning("[stats] bond-intelligence top_charges aggregation failed: %s", charges_err)

        trend = []
        try:
            async for doc in arrests.aggregate([
                {"$match": match_stage},
                safe_bond_fields,
                {"$addFields": {"_parsed_date": {
                    "$cond": [
                        {"$eq": [{"$type": "$scraped_at"}, "date"]},
                        "$scraped_at",
                        {"$convert": {
                            "input": {"$ifNull": ["$scraped_at", "$created_at"]},
                            "to": "date",
                            "onError": None,
                            "onNull": None,
                        }},
                    ]
                }}},
                {"$match": {"_parsed_date": {"$ne": None}}},
                {"$addFields": {"date_str": {"$dateToString": {"format": "%Y-%m-%d", "date": "$_parsed_date"}}}},
                {"$group": {"_id": "$date_str", "arrests": {"$sum": 1},
                            "bond_total": {"$sum": "$_safe_bond"},
                            "avg_bond": {"$avg": {"$cond": [{"$gt": ["$_safe_bond", 0]}, "$_safe_bond", None]}}}},
                {"$sort": {"_id": 1}},
                {"$limit": 30},
            ]):
                trend.append({"date": doc["_id"], "arrests": doc["arrests"],
                              "bond_total": round(doc["bond_total"] or 0, 2),
                              "avg_bond": round(doc["avg_bond"] or 0, 2)})
        except Exception as trend_err:
            logger.warning("[stats] bond-intelligence trend aggregation failed: %s", trend_err)

        return {
            "summary": {
                "total_arrests": summary_result.get("total_arrests", 0),
                "total_bond_value": round(summary_result.get("total_bond_value", 0), 2),
                "avg_bond": round(summary_result.get("avg_bond") or 0, 2),
                "max_bond": round(summary_result.get("max_bond") or 0, 2),
                "with_bond": summary_result.get("with_bond", 0),
                "no_bond": summary_result.get("no_bond", 0),
                "in_custody": summary_result.get("in_custody", 0),
                "writable": summary_result.get("writable", 0),
                "hot_leads": summary_result.get("hot_leads", 0),
                "est_premium": round(summary_result.get("est_premium") or 0, 2),
                "bond_capture_rate": round(
                    (summary_result.get("with_bond", 0) / max(summary_result.get("total_arrests", 1), 1)) * 100, 1),
            },
            "by_state": by_state, "by_county": by_county,
            "distribution": distribution, "top_charges": top_charges, "trend": trend,
            "filters": {"state": state, "county": county, "days": days},
        }
    except Exception as exc:
        # PII-safe: full traceback may contain query params with names/booking numbers
        logger.error("[stats] api_arrests_multistate_stats error: %s", type(exc).__name__, exc_info=True)
        return {"error": "Internal server error"}


@router.get("/arrests/recent")
async def api_arrests_recent(
    limit: int = Query(50, ge=1, le=200),
    state: str = Query("", description="Filter by state: FL, GA, SC, NC"),
    county: str = Query("", description="Filter by county"),
    min_bond: float = Query(0, ge=0),
    min_score: int = Query(0, ge=0, le=100),
    in_custody: bool = Query(False),
    hours: int = Query(24, ge=1, le=168),
):
    """Live recent arrests feed — newest first, multi-state aware."""
    arrests = get_collection("arrests")
    now = datetime.now(timezone.utc)
    cutoff = now - timedelta(hours=hours)
    time_or = [
        {"scraped_at": {"$gte": cutoff.isoformat()}},
        {"scraped_at": {"$gte": cutoff}},
        {"created_at": {"$gte": cutoff.isoformat()}},
    ]
    and_clauses: list[dict] = [{"$or": time_or}]
    if state:
        and_clauses.append({"state": state.upper()})
    if county:
        and_clauses.append({"county": {"$regex": county, "$options": "i"}})
    if min_bond > 0:
        and_clauses.append({"bond_amount": {"$gte": min_bond}})
    if min_score > 0:
        and_clauses.append({"lead_score": {"$gte": min_score}})
    if in_custody:
        and_clauses.append({"$or": [
            {"status": {"$regex": "custody|confined|held|booked", "$options": "i"}},
            {"custody_status": {"$regex": "custody|confined|held|booked", "$options": "i"}},
        ]})
    query: dict = {"$and": and_clauses} if len(and_clauses) > 1 else and_clauses[0]
    total = await arrests.count_documents(query)
    results = []
    async for doc in arrests.find(query, {"_id": 0}).sort("scraped_at", -1).limit(limit):
        results.append(serialize_doc(doc))
    return {"arrests": results, "total": total, "hours": hours,
            "filters": {"state": state, "county": county, "min_bond": min_bond}}


@router.get("/arrests/stats/multi-state")
async def api_arrests_multistate_stats():
    """High-level arrest stats by state — for Command Center KPI cards."""
    arrests = get_collection("arrests")
    now = datetime.now(timezone.utc)
    h24 = now - timedelta(hours=24)
    h168 = now - timedelta(hours=168)
    # Valid USPS state codes — drops garbage like "32", "EE", "GE" from bad scrapes
    _US_STATES = frozenset({
        "AL", "AK", "AZ", "AR", "CA", "CO", "CT", "DE", "FL", "GA", "HI", "ID", "IL", "IN",
        "IA", "KS", "KY", "LA", "ME", "MD", "MA", "MI", "MN", "MS", "MO", "MT", "NE", "NV",
        "NH", "NJ", "NM", "NY", "NC", "ND", "OH", "OK", "OR", "PA", "RI", "SC", "SD", "TN",
        "TX", "UT", "VT", "VA", "WA", "WV", "WI", "WY", "DC",
    })

    def _norm_state(raw) -> str | None:
        if raw is None:
            return None
        s = str(raw).strip().upper()
        if s in _US_STATES:
            return s
        return None

    try:
        states: dict = {}
        async for doc in arrests.aggregate([{"$group": {"_id": "$state", "total": {"$sum": 1}}}]):
            s = _norm_state(doc["_id"])
            if not s:
                continue
            states.setdefault(s, {})["total"] = doc["total"]
        async for doc in arrests.aggregate([
            {"$match": {"$or": [{"scraped_at": {"$gte": h24.isoformat()}}, {"scraped_at": {"$gte": h24}}]}},
            {"$group": {"_id": "$state", "count": {"$sum": 1}}},
        ]):
            s = _norm_state(doc["_id"])
            if not s:
                continue
            states.setdefault(s, {})["last_24h"] = doc["count"]
        async for doc in arrests.aggregate([
            {"$match": {"$or": [{"scraped_at": {"$gte": h168.isoformat()}}, {"scraped_at": {"$gte": h168}}]}},
            {"$group": {"_id": "$state", "count": {"$sum": 1}}},
        ]):
            s = _norm_state(doc["_id"])
            if not s:
                continue
            states.setdefault(s, {})["last_7d"] = doc["count"]
        async for doc in arrests.aggregate([
            {"$match": {"bond_amount": {"$gt": 0}}},
            {"$group": {"_id": "$state", "total_bond": {"$sum": "$bond_amount"},
                        "avg_bond": {"$avg": "$bond_amount"}, "max_bond": {"$max": "$bond_amount"}}},
        ]):
            s = _norm_state(doc["_id"])
            if not s:
                continue
            states.setdefault(s, {}).update({
                "total_bond": round(doc["total_bond"] or 0, 2),
                "avg_bond": round(doc["avg_bond"] or 0, 2),
                "max_bond": round(doc["max_bond"] or 0, 2),
            })
        async for doc in arrests.aggregate([
            {"$match": {"lead_score": {"$gte": 70}}},
            {"$group": {"_id": "$state", "hot": {"$sum": 1}}},
        ]):
            s = _norm_state(doc["_id"])
            if not s:
                continue
            states.setdefault(s, {})["hot_leads"] = doc["hot"]

        out = [{"state": s, "total": d.get("total", 0), "last_24h": d.get("last_24h", 0),
                "last_7d": d.get("last_7d", 0), "total_bond": d.get("total_bond", 0),
                "avg_bond": d.get("avg_bond", 0), "max_bond": d.get("max_bond", 0),
                "hot_leads": d.get("hot_leads", 0)} for s, d in sorted(states.items())]

        return {
            "by_state": out,
            "totals": {
                "all_time": sum(s["total"] for s in out),
                "last_24h": sum(s["last_24h"] for s in out),
                "total_bond_value": round(sum(s["total_bond"] for s in out), 2),
                "states_active": len(out),
            },
        }
    except Exception as exc:
        # PII-safe: full traceback may contain query params with names/booking numbers
        logger.error("[stats] error: %s", type(exc).__name__, exc_info=True)
        return {"error": "Internal server error"}
