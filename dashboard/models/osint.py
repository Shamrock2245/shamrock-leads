"""
Pydantic Models — OSINT Intelligence Module v2
Admin-only. All access is audited. PII must not appear in logs.

Engines: Maigret · Sherlock · Blackbird · SpiderFoot · Ignorant · Holehe · Toutatis
"""
from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field


# ── Enums ─────────────────────────────────────────────────────────────────────

class SubjectType(str, Enum):
    defendant = "defendant"
    indemnitor = "indemnitor"


class EngineType(str, Enum):
    maigret = "maigret"
    whatsmyname = "whatsmyname"
    tookie = "tookie"
    sherlock = "sherlock"
    blackbird = "blackbird"
    spiderfoot = "spiderfoot"
    snoop = "snoop"  # legacy enum only — never installed, not a runnable engine
    ignorant = "ignorant"
    holehe = "holehe"
    hibf = "hibf"
    toutatis = "toutatis"
    instaloader = "instaloader"
    exiftool = "exiftool"
    phone_intel = "phone_intel"
    ghunt = "ghunt"
    h8mail = "h8mail"


class ScanStatus(str, Enum):
    queued = "queued"
    running = "running"
    completed = "completed"
    partial = "partial"
    failed = "failed"
    degraded = "degraded"


class EngineStatus(str, Enum):
    pending = "pending"
    running = "running"
    completed = "completed"
    failed = "failed"
    skipped = "skipped"


class Confidence(str, Enum):
    found = "found"
    likely = "likely"
    uncertain = "uncertain"


class Relevance(str, Enum):
    relevant = "relevant"
    irrelevant = "irrelevant"
    unreviewed = "unreviewed"


class EntityType(str, Enum):
    email = "email"
    phone = "phone"
    address = "address"
    name = "name"
    domain = "domain"
    ip = "ip"
    social_profile = "social_profile"
    organization = "organization"
    other = "other"
    breach = "breach"
    location = "location"


# ── Request Models ────────────────────────────────────────────────────────────

class OSINTCliOptions(BaseModel):
    """Typed, safe CLI flags exposed as visual buttons/toggles in the OSINT Workstation."""

    maigret_site_timeout: Optional[int] = Field(
        None, ge=5, le=30, description="Maigret per-site timeout in seconds (--timeout)"
    )
    maigret_all_sites: bool = Field(
        False, description="Run Maigret across all supported sites (--all-sites)"
    )
    tookie_webscrape: Optional[bool] = Field(
        None, description="Enable Tookie-OSINT deep web-scraping (-W)"
    )
    tookie_threads: Optional[int] = Field(
        None, ge=4, le=30, description="Tookie-OSINT concurrency threads (-t)"
    )
    sherlock_timeout: Optional[int] = Field(
        None, ge=5, le=30, description="Sherlock per-site timeout in seconds (--timeout)"
    )
    sherlock_nsfw: bool = Field(
        False, description="Include NSFW sites in Sherlock scan (--nsfw)"
    )
    blackbird_nsfw: bool = Field(
        False, description="Include NSFW sites in Blackbird scan (omits --no-nsfw)"
    )
    holehe_all_modules: Optional[bool] = Field(
        None, description="Run Holehe with password-recovery modules. Quick mode skips those modules."
    )
    spiderfoot_profile: Optional[str] = Field(
        None, description="SpiderFoot scan depth: 'passive' or 'deep'"
    )
    ignorant_platforms: Optional[List[str]] = Field(
        None, description="Specific Ignorant platforms to check (instagram, snapchat, amazon)"
    )
    phone_intel_options: Optional[Dict[str, Any]] = Field(
        None, description="Per-source checkboxes for the unified phone_intel suite"
    )


class PhoneReconItem(BaseModel):
    phone: str = Field(..., min_length=5, max_length=40)
    label: Optional[str] = Field(None, max_length=120)
    subject_id: Optional[str] = Field(None, max_length=120)
    subject_type: Optional[str] = Field(None, pattern="^(defendant|indemnitor)$")
    role: Optional[str] = Field(None, pattern="^(defendant|indemnitor)$")
    county: Optional[str] = Field(None, max_length=80)
    status: Optional[str] = Field(None, max_length=40)


class PhoneReconRequest(BaseModel):
    """Run unified passive phone intelligence on 1 to 25 numbers."""
    items: List[PhoneReconItem] = Field(..., min_length=1, max_length=25)
    run_phone_intel: bool = True
    run_ignorant: bool = True
    ignorant_platforms: Optional[List[str]] = None
    run_spiderfoot: bool = False
    spiderfoot_deep: bool = False
    phone_intel_options: Optional[Dict[str, Any]] = None


class OSINTScanRequest(BaseModel):
    """Initiate a multi-engine OSINT scan for a subject."""

    subject_type: SubjectType = Field(
        SubjectType.defendant, description="Type of subject: 'defendant' or 'indemnitor'"
    )
    subject_id: Optional[str] = Field(None, description="MongoDB ObjectId or ad-hoc identifier for subject")

    # Identifiers to search — at least one required
    full_name: Optional[str] = Field(None, description="Subject's full legal name")
    usernames: Optional[List[str]] = Field(
        default_factory=list,
        description=(
            "Known usernames or handles (Maigret, Sherlock, Blackbird, Toutatis)"
        ),
    )
    email: Optional[str] = Field(
        None, description="Known email address (for Holehe, h8mail, GHunt, Blackbird, SpiderFoot)"
    )
    phone: Optional[str] = Field(
        None,
        description="Known phone number (for Ignorant phone registration + SpiderFoot)",
    )
    license_plate: Optional[str] = Field(
        None,
        description="Vehicle plate for Have I Been Flocked (public Flock LE search audit logs)",
    )
    image_url: Optional[str] = Field(
        None,
        description="Evidence photo URL for ExifTool GPS & camera metadata extraction",
    )
    image_b64: Optional[str] = Field(
        None,
        description="Base64-encoded uploaded evidence image for ExifTool (transient; never stored in MongoDB)",
    )
    image_filename: Optional[str] = Field(
        None,
        description="Original filename for an uploaded evidence image (sanitized basename)",
    )
    dob: Optional[str] = Field(None, description="Date of birth (YYYY-MM-DD)")

    # Engine selection — list of engines to run
    engines: List[EngineType] = Field(
        default_factory=lambda: [EngineType.maigret, EngineType.tookie, EngineType.sherlock],
        description=(
            "Engines to run. Default: [maigret, tookie, sherlock]. "
            "Options: maigret, tookie, sherlock, blackbird, spiderfoot, ignorant, holehe, hibf, toutatis, instaloader, exiftool, ghunt, h8mail"
        ),
    )

    # Scan options / CLI flags
    deep_scan: bool = Field(
        False,
        description="Expand coverage (more sites for Maigret/Sherlock, more modules for SpiderFoot)",
    )
    second_opinion: bool = Field(
        False,
        description="Force all username-based engines for cross-validation",
    )
    top_sites: Optional[int] = Field(
        None,
        ge=20,
        le=1500,
        description="Override Maigret --top-sites limit (e.g. 80, 250, 500, 800)",
    )
    derive_usernames: bool = Field(
        True,
        description="Auto-derive candidate handles from Full Legal Name when usernames are omitted",
    )
    cli_options: Optional[OSINTCliOptions] = Field(
        None,
        description="Optional per-engine CLI flag overrides exposed as visual UI controls",
    )
    notes: Optional[str] = Field(None, description="Admin notes for this scan request")


class FindingRelevanceUpdate(BaseModel):
    """Mark specific findings as relevant or irrelevant."""

    account_indices: Optional[List[int]] = Field(
        default_factory=list,
        description="Indices of accounts to update",
    )
    entity_indices: Optional[List[int]] = Field(
        default_factory=list,
        description="Indices of entities to update",
    )
    relevance: Relevance = Field(..., description="New relevance status")


class TrapeSessionRequest(BaseModel):
    """Generate a Trape-style tracking payload for skip-trace operations."""

    subject_type: SubjectType
    subject_id: str = Field(..., description="MongoDB ObjectId of the subject record")
    lure_url: str = Field(
        ..., description="The URL to clone as a lure (e.g. a local court notice page)"
    )
    notes: Optional[str] = Field(None, description="Operational notes for this tracking session")


# ── Response / Storage Models ─────────────────────────────────────────────────

class SocialAccount(BaseModel):
    """A discovered social media or web account."""

    platform: str
    url: str
    username: Optional[str] = None
    profile_data: Optional[Dict[str, Any]] = Field(default_factory=dict)
    source: EngineType = Field(..., description="Engine that found this account")
    confidence: Confidence = Field(Confidence.found)
    category: str = Field("other", description="social, forum, dating, professional, other")
    relevance: Relevance = Field(Relevance.unreviewed)


class GeoPoint(BaseModel):
    """A geo-coordinate or location finding (EXIF / bio / profile location)."""

    latitude: float
    longitude: float
    source: str = Field("osint", description="Source tool or site")
    label: Optional[str] = Field(None, description="Location name or site title")
    context: Optional[str] = Field(None, description="Context snippet (e.g. bio, post)")


class OSINTEntity(BaseModel):
    """A discovered entity from SpiderFoot or other enrichment engines."""

    type: EntityType
    value: str
    source: EngineType = Field(EngineType.spiderfoot)
    module: Optional[str] = Field(None, description="SpiderFoot module that found this")
    confidence: str = Field("medium", description="high, medium, low")
    context: Optional[str] = Field(None, description="Additional context about the finding")
    relevance: Relevance = Field(Relevance.unreviewed)


class OSINTRiskSignal(BaseModel):
    """A risk signal derived from OSINT findings."""

    signal_type: str = Field(
        ...,
        description=(
            "Category: 'out_of_state', 'multiple_identities', 'criminal_record_mention', "
            "'employment_inconsistency', 'address_mismatch', 'social_inactivity', "
            "'high_account_count', 'osint_scan_failed', 'osint_degraded', 'osint_partial'"
        ),
    )
    severity: str = Field(..., description="'low', 'medium', 'high', 'critical'")
    detail: str
    source: str


class EngineProgress(BaseModel):
    """Progress tracking for a single engine within a scan."""

    status: EngineStatus = Field(EngineStatus.pending)
    started_at: Optional[datetime] = None
    completed_at: Optional[datetime] = None
    accounts_found: int = 0
    entities_found: int = 0
    error: Optional[str] = None
    warning: Optional[str] = None


class OSINTScanResult(BaseModel):
    """The full OSINT scan result document (stored in Mongo)."""

    subject_type: SubjectType
    subject_id: str
    full_name: Optional[str] = None
    scan_requested_by: str = Field("admin")

    # What was requested
    engines_requested: List[EngineType] = Field(default_factory=list)
    scan_params: Dict[str, Any] = Field(default_factory=dict)

    # Status
    status: ScanStatus = Field(ScanStatus.queued)
    progress: Dict[str, EngineProgress] = Field(default_factory=dict)

    # Results
    accounts: List[SocialAccount] = Field(default_factory=list)
    entities: List[OSINTEntity] = Field(default_factory=list)
    geo_points: List[GeoPoint] = Field(default_factory=list)
    total_accounts: int = 0
    total_entities: int = 0
    platforms_found: List[str] = Field(default_factory=list)

    # Risk
    risk_signals: List[OSINTRiskSignal] = Field(default_factory=list)
    osint_risk_score: int = Field(0, ge=0, le=100)
    risk_is_advisory: bool = True

    # AI
    ai_summary: Optional[str] = None

    # Raw outputs (stored but not returned in default view)
    raw_outputs: Dict[str, Any] = Field(default_factory=dict)
    tool_results: Dict[str, Any] = Field(default_factory=dict)

    # Meta
    warnings: List[str] = Field(default_factory=list)
    error: Optional[str] = None
    notes: Optional[str] = None
    created_at: Optional[datetime] = None
    started_at: Optional[datetime] = None
    completed_at: Optional[datetime] = None


class TrapeSession(BaseModel):
    """A Trape-based location/session tracking session."""

    subject_type: SubjectType
    subject_id: str
    session_id: str
    lure_url: str
    tracking_url: Optional[str] = None
    created_at: Optional[datetime] = None
    status: str = Field("active", description="'active', 'triggered', 'expired'")
    ip_address: Optional[str] = None
    geolocation: Optional[Dict[str, Any]] = None
    device_info: Optional[Dict[str, Any]] = None
    session_tokens: Optional[List[str]] = Field(default_factory=list)
    notes: Optional[str] = None
