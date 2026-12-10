
"""
ShamrockLeads — Notification Center API
Centralized alert aggregation from all subsystems.

Representative tenant-scoped route. Reads and writes go through
``get_collection("notifications")``. With SAAS_MULTI_TENANT off that is the
raw Motor collection (Shamrock, unchanged). With the flag on, the chokepoint
in dashboard/extensions.py pins every query to the request tenant.

Endpoints:
  GET  /notifications             — Get recent notifications (paginated)
  POST /notifications             — Create a notification
  POST /notifications/<id>/read   — Mark as read
  POST /notifications/read-all    — Mark all as read
  GET  /notifications/unread-count — Quick badge count
  DELETE /notifications/<id>      — Dismiss a notification
"""

from fastapi import APIRouter, Query, Request
from fastapi.responses import JSONResponse
from datetime import datetime, timezone, timedelta
import logging
import time
import uuid

logger = logging.getLogger(__name__)

from core.booking_identity import redact_internal_keys
from dashboard.extensions import get_collection

notifications_bp = APIRouter(prefix="/api", tags=["notifications"])
# Notification categories with priority levels
NOTIFICATION_TYPES = {
    "hot_lead": {"icon": "🔥", "priority": "high", "color": "#ef4444"},
    "payment_due": {"icon": "💳", "priority": "high", "color": "#f59e0b"},
    "payment_received": {"icon": "💰", "priority": "medium", "color": "#10b981"},
    "court_reminder": {"icon": "⚖️", "priority": "critical", "color": "#8b5cf6"},
    "delinquent": {"icon": "🚨", "priority": "critical", "color": "#dc2626"},
    "signing_complete": {"icon": "✍️", "priority": "medium", "color": "#3b82f6"},
    "signing_expired": {"icon": "⏰", "priority": "high", "color": "#f97316"},
    "intake_received": {"icon": "📥", "priority": "medium", "color": "#06b6d4"},
    "match_found": {"icon": "🤝", "priority": "high", "color": "#8b5cf6"},
    "scraper_error": {"icon": "🛠️", "priority": "low", "color": "#6b7280"},
    "rearrest": {"icon": "🔄", "priority": "high", "color": "#ef4444"},
    "system": {"icon": "☘️", "priority": "low", "color": "#22c55e"},
    "discharge": {"icon": "✅", "priority": "medium", "color": "#10b981"},
    "forfeiture": {"icon": "⚠️", "priority": "critical", "color": "#dc2626"},
    "bb_message": {"icon": "💬", "priority": "medium", "color": "#3b82f6"},
    "federal_bond_risk": {"icon": "⚖️", "priority": "critical", "color": "#dc2626"},
}

PRIORITY_ORDER = {"critical": 0, "high": 1, "medium": 2, "low": 3}


async def create_notification(
    notification_type: str,
    title: str,
    message: str,
    entity_id: str = "",
    entity_type: str = "",
    metadata: dict = None,
):
    """Programmatically create a notification from any subsystem."""
    notif_col = get_collection("notifications")
    type_config = NOTIFICATION_TYPES.get(notification_type, NOTIFICATION_TYPES["system"])

    doc = {
        "notification_id": str(uuid.uuid4())[:12],
        "type": notification_type,
        "icon": type_config["icon"],
        "priority": type_config["priority"],
        "color": type_config["color"],
        # Notification text never prints a Miami-Dade internal key.
        "title": redact_internal_keys(title),
        "message": redact_internal_keys(message),
        "entity_id": entity_id,
        "entity_type": entity_type,
        "metadata": metadata or {},
        "read": False,
        "dismissed": False,
        "created_at": datetime.now(timezone.utc).isoformat(),
    }

    await notif_col.insert_one(doc)
    doc["_id"] = str(doc.get("_id", ""))
    return doc


@notifications_bp.get("/notifications")
async def get_notifications(limit: int = Query(default=50), unread: str = Query(default=''), type_: str = Query(default='')):
    """Get recent notifications, sorted by priority then time."""
    notif_col = get_collection("notifications")
    limit = min(100, int(limit))
    unread_only = unread.lower() == 'true'
    ntype = type_.strip()

    query = {"dismissed": {"$ne": True}}
    if unread_only:
        query["read"] = False
    if ntype:
        query["type"] = ntype

    cursor = notif_col.find(query).sort("created_at", -1).limit(limit)
    results = []
    async for doc in cursor:
        doc["_id"] = str(doc["_id"])
        doc["priority_order"] = PRIORITY_ORDER.get(doc.get("priority", "low"), 3)
        results.append(doc)

    # Sort by priority first, then by time
    results.sort(key=lambda x: (x["priority_order"], x.get("created_at", "")))

    return {"notifications": results, "total": len(results)}


@notifications_bp.post("/notifications")
async def post_notification(request: Request):
    """Manually create a notification."""
    data = await request.json()
    if not data or 'title' not in data:
        return JSONResponse({"error": "Missing title"}, status_code=400)

    doc = await create_notification(
        notification_type=data.get("type", "system"),
        title=data["title"],
        message=data.get("message", ""),
        entity_id=data.get("entity_id", ""),
        entity_type=data.get("entity_type", ""),
        metadata=data.get("metadata"),
    )
    return JSONResponse(status_code=201, content={"success": True, "notification": doc})


@notifications_bp.post("/notifications/{notification_id}/read")
async def mark_read(notification_id):
    """Mark a single notification as read."""
    notif_col = get_collection("notifications")
    result = await notif_col.update_one(
        {"notification_id": notification_id},
        {"$set": {"read": True, "read_at": datetime.now(timezone.utc).isoformat()}}
    )
    return {"success": result.modified_count > 0}


@notifications_bp.post("/notifications/read-all")
async def mark_all_read():
    """Mark all unread notifications as read."""
    notif_col = get_collection("notifications")
    result = await notif_col.update_many(
        {"read": False},
        {"$set": {"read": True, "read_at": datetime.now(timezone.utc).isoformat()}}
    )
    return {"success": True, "marked": result.modified_count}


@notifications_bp.get("/notifications/unread-count")
async def unread_count():
    """Quick unread count for badge display."""
    notif_col = get_collection("notifications")
    count = await notif_col.count_documents({"read": False, "dismissed": {"$ne": True}})
    return {"unread": count}


@notifications_bp.delete("/notifications/{notification_id}")
async def dismiss_notification(notification_id):
    """Dismiss (soft-delete) a notification."""
    notif_col = get_collection("notifications")
    result = await notif_col.update_one(
        {"notification_id": notification_id},
        {"$set": {"dismissed": True, "dismissed_at": datetime.now(timezone.utc).isoformat()}}
    )
    return {"success": result.modified_count > 0}


_LEAD_TEST_COOLDOWN_SECS = 45.0
_LEAD_TEST_LAST: dict[str, float] = {}


def _lead_test_claim(actor: str) -> bool:
    """True when this actor may send another test. Claims the slot immediately."""
    now = time.monotonic()
    prev = _LEAD_TEST_LAST.get(actor, 0.0)
    if now - prev < _LEAD_TEST_COOLDOWN_SECS:
        return False
    _LEAD_TEST_LAST[actor] = now
    return True


def reset_lead_test_cooldown() -> None:
    _LEAD_TEST_LAST.clear()


@notifications_bp.get("/notifications/staff-alert-phones")
async def get_staff_alert_phones(request: Request):
    """List current staff lead-alert phone numbers. God-Admin only."""
    from dashboard.auth.pin_middleware import session_is_god_admin
    from dashboard.services.staff_lead_alerts import get_staff_lead_alert_phones

    if not session_is_god_admin(request):
        return JSONResponse({"error": "God-Admin access required"}, status_code=403)
    phones = await get_staff_lead_alert_phones()
    return {"success": True, "phones": phones}


@notifications_bp.post("/notifications/staff-alert-phones")
async def update_staff_alert_phones(request: Request):
    """Update staff lead-alert phone numbers. God-Admin only."""
    from dashboard.auth.pin_middleware import get_session_from_request, session_is_god_admin
    from dashboard.services.staff_lead_alerts import set_staff_lead_alert_phones

    if not session_is_god_admin(request):
        return JSONResponse({"error": "God-Admin access required"}, status_code=403)
    try:
        data = await request.json() or {}
    except Exception:
        return JSONResponse({"error": "invalid_json"}, status_code=400)
    if not isinstance(data, dict):
        return JSONResponse({"error": "invalid_json"}, status_code=400)
    phones = data.get("phones")
    if not isinstance(phones, list):
        return JSONResponse({"error": "phones must be a list"}, status_code=400)
    result = await set_staff_lead_alert_phones(phones)
    if not result.get("success"):
        return JSONResponse(result, status_code=400)
    sess = get_session_from_request(request) or {}
    actor = str(sess.get("email") or "admin")[:80]
    try:
        await get_collection("audit_events").insert_one(
            {
                "source": "staff_lead_alerts",
                "event_type": "staff_alert_phones_updated",
                "actor": actor,
                "phone_count": len(result.get("phones") or []),
                "phone_last4": [str(p)[-4:] for p in result.get("phones") or []],
                "timestamp": datetime.now(timezone.utc).isoformat(),
            }
        )
    except Exception as exc:
        logger.warning("[staff_lead_alerts] phone-list audit failed: %s", type(exc).__name__)
    return result


@notifications_bp.post("/notifications/staff-alert-test")
async def test_staff_alert(request: Request):
    """Text the configured staff phones only. God-Admin only. Ignores any body phone."""
    from dashboard.auth.pin_middleware import get_session_from_request, session_is_god_admin
    from dashboard.services.staff_lead_alerts import get_staff_lead_alert_phones, send_staff_lead_alert

    if not session_is_god_admin(request):
        return JSONResponse({"error": "God-Admin access required"}, status_code=403)
    # Body is intentionally unread. A caller cannot choose the destination.
    sess = get_session_from_request(request) or {}
    actor = str(sess.get("email") or sess.get("agent_name") or "admin")[:80]
    if not _lead_test_claim(actor):
        return JSONResponse(
            {"success": False, "error": "test_cooldown", "message": "A test alert was just sent. Wait before trying again."},
            status_code=429,
        )
    phones = await get_staff_lead_alert_phones()
    if not phones:
        return JSONResponse({"success": False, "error": "no_staff_alert_phones", "unconfigured": True}, status_code=400)
    try:
        await get_collection("audit_events").insert_one(
            {
                "source": "staff_lead_alerts",
                "event_type": "staff_alert_test",
                "actor": actor,
                "phone_count": len(phones),
                "phone_last4": [str(p)[-4:] for p in phones],
                "timestamp": datetime.now(timezone.utc).isoformat(),
            }
        )
    except Exception:
        return JSONResponse({"success": False, "error": "audit_unavailable"}, status_code=503)
    msg = (
        "☘️ Shamrock Lead Alerts Test\n"
        "BlueBubbles/SMS staff notifications are active for all referral sources.\n"
        "CRM: https://leads.shamrockbailbonds.biz/#intake"
    )
    # phones_override is never passed. Destinations are the configured staff list only.
    return await send_staff_lead_alert(msg)
