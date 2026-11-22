import types
from datetime import datetime, timezone, timedelta
from typing import Optional, Dict, List, Any
from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.responses import RedirectResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.models.ipo import IPOStatus, IPOType, RecommendationType
from app.schemas.ipo import (
    IPOCreate,
    IPOUpdate,
    IPOResponse,
    IPODetailResponse,
    IPOListResponse,
    SubscriptionCreate,
    SubscriptionResponse,
    GMPCreate,
    GMPResponse,
    ScoreResponse,
    IPOAskRequest,
    IPOAskResponse,
)
from app.services.ipo_assistant_service import groq_answer_ipo_query
from app.services.ipo_service import IPOService
from app.services.scoring_service import ScoringService
from app.services.consensus_gmp import ConsensusGmpService
from app.auth import require_auth
from app.core.ipo_timeline import derive_ipo_status, compute_day_label, get_ist_today

router = APIRouter(prefix="/ipos", tags=["IPOs & Suggestions"])


def _check_apply_eligibility(ipo) -> tuple[bool, bool]:
    """
    Returns (can_apply, is_pre_apply).
    - can_apply: True ONLY when IPO is LIVE or in Pre-Apply window.
    - is_pre_apply: True if UPCOMING and within 2 days of open_date.
    - LISTED or CLOSED IPOs are strictly NEVER biddable.
    """
    is_tba = getattr(ipo, "dates_tba", False)
    derived_status = derive_ipo_status(ipo.open_date, ipo.close_date, ipo.listing_date, dates_tba=is_tba)

    if derived_status in [IPOStatus.LISTED, IPOStatus.CLOSED]:
        return False, False

    if derived_status == IPOStatus.LIVE:
        return True, False

    if derived_status == IPOStatus.UPCOMING:
        today = get_ist_today()
        if ipo.open_date:
            days_to_open = (ipo.open_date - today).days
            if 0 <= days_to_open <= 2:
                return True, True
        return False, False

    return False, False


def _format_ipo_response(ipo) -> IPOResponse:
    resp = IPOResponse.model_validate(ipo)
    is_tba = getattr(ipo, "dates_tba", False)
    derived_status = derive_ipo_status(ipo.open_date, ipo.close_date, ipo.listing_date, dates_tba=is_tba)
    resp.status = derived_status
    day_lbl = compute_day_label(ipo.open_date, ipo.close_date, ipo.listing_date, dates_tba=is_tba)
    resp.day_label = day_lbl
    if day_lbl in ["Dates unavailable", "Dates to be announced"] and not is_tba:
        resp.is_dates_unavailable = True
        resp.data_incomplete = True

    if ipo.gmp_records and len(ipo.gmp_records) > 0:
        resp.latest_gmp = GMPResponse.model_validate(ipo.gmp_records[0])
        resp.consensus_gmp = ConsensusGmpService.calculate_consensus_from_readings(ipo.gmp_records)
    else:
        resp.consensus_gmp = {
            "gmp_amount": None,
            "gmp_percentage": None,
            "sources_count": 0,
            "status": "missing",
            "single_source": False,
            "sources_disagree": False,
            "sources": []
        }
    if ipo.subscriptions and len(ipo.subscriptions) > 0:
        resp.latest_subscription = SubscriptionResponse.model_validate(ipo.subscriptions[0])
    if ipo.score:
        resp.score = ScoreResponse.model_validate(ipo.score)

    can_apply, is_pre_apply = _check_apply_eligibility(ipo)
    resp.can_apply = can_apply
    resp.is_pre_apply = is_pre_apply
    resp.angelone_apply_url = f"/api/v1/ipos/{ipo.id}/apply/angelone" if can_apply else None

    if ipo.data_quality and ipo.data_quality.get("status") == "incomplete":
        resp.data_incomplete = True
    elif ipo.score and ipo.score.rationale and isinstance(ipo.score.rationale, dict) and ipo.score.rationale.get("data_incomplete"):
        resp.data_incomplete = True

    return resp


def _format_ipo_detail_response(ipo) -> IPODetailResponse:
    detail = IPODetailResponse.model_validate(ipo)
    is_tba = getattr(ipo, "dates_tba", False)
    derived_status = derive_ipo_status(ipo.open_date, ipo.close_date, ipo.listing_date, dates_tba=is_tba)
    detail.status = derived_status
    day_lbl = compute_day_label(ipo.open_date, ipo.close_date, ipo.listing_date, dates_tba=is_tba)
    detail.day_label = day_lbl
    if day_lbl in ["Dates unavailable", "Dates to be announced"] and not is_tba:
        detail.is_dates_unavailable = True
        detail.data_incomplete = True

    consensus = ConsensusGmpService.calculate_consensus_from_readings(ipo.gmp_records or [])
    detail.consensus_gmp = consensus

    if ipo.gmp_records and len(ipo.gmp_records) > 0:
        detail.latest_gmp = GMPResponse.model_validate(ipo.gmp_records[0])

    gmp_obj = None
    if consensus and consensus.get("status") == "fresh" and consensus.get("gmp_amount") is not None:
        gmp_obj = types.SimpleNamespace(
            gmp_amount=consensus.get("gmp_amount"),
            gmp_percentage=consensus.get("gmp_percentage"),
            subject_to_sauda=None,
            recorded_at=datetime.now(timezone.utc),
            source="consensus"
        )

    latest_sub = ipo.subscriptions[0] if ipo.subscriptions else None
    if ipo.subscriptions and len(ipo.subscriptions) > 0:
        detail.latest_subscription = SubscriptionResponse.model_validate(ipo.subscriptions[0])

    fresh_score_eval = ScoringService.calculate_score(ipo, latest_sub, gmp_obj)
    if ipo.score:
        detail.score = ScoreResponse.model_validate(ipo.score)
        detail.score.rationale = fresh_score_eval["rationale"]
        detail.score.composite_score = fresh_score_eval["composite_score"]
        rec = fresh_score_eval["recommendation"]
        detail.score.recommendation = rec.value if hasattr(rec, "value") else str(rec)
    else:
        rec = fresh_score_eval["recommendation"]
        detail.score = ScoreResponse(
            composite_score=fresh_score_eval["composite_score"],
            recommendation=rec.value if hasattr(rec, "value") else str(rec),
            gmp_score=fresh_score_eval["gmp_score"],
            subscription_score=fresh_score_eval["subscription_score"],
            valuation_score=fresh_score_eval["valuation_score"],
            structure_score=fresh_score_eval["structure_score"],
            rationale=fresh_score_eval["rationale"],
            calculated_at=datetime.now(timezone.utc)
        )

    can_apply, is_pre_apply = _check_apply_eligibility(ipo)
    detail.can_apply = can_apply
    detail.is_pre_apply = is_pre_apply
    detail.angelone_apply_url = f"/api/v1/ipos/{ipo.id}/apply/angelone" if can_apply else None

    if ipo.data_quality and ipo.data_quality.get("status") == "incomplete":
        detail.data_incomplete = True
    elif detail.score and detail.score.rationale and isinstance(detail.score.rationale, dict) and detail.score.rationale.get("data_incomplete"):
        detail.data_incomplete = True

    return detail


@router.get("", response_model=IPOListResponse, summary="List all IPOs with filtering and recommendations")
async def list_ipos(
    status: Optional[IPOStatus] = Query(None, description="Filter by status: UPCOMING, LIVE, CLOSED, LISTED"),
    ipo_type: Optional[IPOType] = Query(None, description="Filter by type: MAINBOARD or SME"),
    recommendation: Optional[RecommendationType] = Query(None, description="Filter by suggestion: STRONG APPLY, APPLY, NEUTRAL, AVOID"),
    min_score: Optional[float] = Query(None, ge=0, le=100, description="Filter by minimum composite score"),
    search: Optional[str] = Query(None, description="Search across symbol or company name"),
    skip: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=100),
    include_seed: bool = Query(False, description="Include internal seed rows"),
    db: AsyncSession = Depends(get_db)
):
    items, total = await IPOService.list_ipos(
        session=db,
        status=status,
        ipo_type=ipo_type,
        recommendation=recommendation,
        min_score=min_score,
        search=search,
        skip=skip,
        limit=limit,
        include_seed=include_seed
    )
    formatted_items = [_format_ipo_response(ipo) for ipo in items]
    return IPOListResponse(total=total, items=formatted_items)


@router.get("/symbol/{symbol}", response_model=IPODetailResponse, summary="Get IPO details by ticker symbol")
async def get_ipo_by_symbol(symbol: str, db: AsyncSession = Depends(get_db)):
    ipo = await IPOService.get_ipo_by_symbol(db, symbol)
    if not ipo:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"IPO with symbol '{symbol}' not found"
        )
    return _format_ipo_detail_response(ipo)


@router.get("/{id}", response_model=IPODetailResponse, summary="Get IPO complete details with history and score")
async def get_ipo(id: int, db: AsyncSession = Depends(get_db)):
    ipo = await IPOService.get_ipo_by_id(db, id)
    if not ipo:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"IPO with id {id} not found"
        )
    return _format_ipo_detail_response(ipo)


@router.post("", response_model=IPOResponse, status_code=status.HTTP_201_CREATED, summary="Create an IPO master record", dependencies=[Depends(require_auth)])
async def create_ipo(data: IPOCreate, db: AsyncSession = Depends(get_db)):
    existing = await IPOService.get_ipo_by_symbol(db, data.symbol)
    if existing:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"IPO with symbol '{data.symbol}' already exists"
        )
    ipo = await IPOService.create_ipo(db, data)
    return _format_ipo_response(ipo)


@router.put("/{id}", response_model=IPOResponse, summary="Update an existing IPO record", dependencies=[Depends(require_auth)])
async def update_ipo(id: int, data: IPOUpdate, db: AsyncSession = Depends(get_db)):
    ipo = await IPOService.get_ipo_by_id(db, id)
    if not ipo:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"IPO with id {id} not found"
        )
    updated = await IPOService.update_ipo(db, ipo, data)
    return _format_ipo_response(updated)


@router.delete("/{id}", status_code=status.HTTP_204_NO_CONTENT, summary="Delete an IPO record", dependencies=[Depends(require_auth)])
async def delete_ipo(id: int, db: AsyncSession = Depends(get_db)):
    ipo = await IPOService.get_ipo_by_id(db, id)
    if not ipo:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"IPO with id {id} not found"
        )
    await IPOService.delete_ipo(db, ipo)
    return None


@router.post("/{id}/subscriptions", response_model=SubscriptionResponse, status_code=status.HTTP_201_CREATED, summary="Record a new subscription snapshot", dependencies=[Depends(require_auth)])
async def add_subscription(id: int, data: SubscriptionCreate, db: AsyncSession = Depends(get_db)):
    try:
        sub = await IPOService.add_subscription(db, id, data)
        return sub
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))


@router.post("/{id}/gmp", response_model=GMPResponse, status_code=status.HTTP_201_CREATED, summary="Record a new GMP update", dependencies=[Depends(require_auth)])
async def add_gmp(id: int, data: GMPCreate, db: AsyncSession = Depends(get_db)):
    try:
        gmp = await IPOService.add_gmp(db, id, data)
        return gmp
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))


@router.get("/{id}/score", response_model=ScoreResponse, summary="Get latest recommendation and composite score")
async def get_score(id: int, db: AsyncSession = Depends(get_db)):
    ipo = await IPOService.get_ipo_by_id(db, id)
    if not ipo:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"IPO with id {id} not found")
    if not ipo.score:
        score = await IPOService.recalculate_score(db, id)
        return score
    return ipo.score


@router.post("/{id}/score/recalculate", response_model=ScoreResponse, summary="Recalculate composite score on-demand", dependencies=[Depends(require_auth)])
async def recalculate_score(id: int, db: AsyncSession = Depends(get_db)):
    try:
        score = await IPOService.recalculate_score(db, id)
        return score
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))


@router.get("/{id}/score/breakdown", summary="Get detailed pillar-by-pillar score breakdown and reasons")
async def get_score_breakdown(id: int, db: AsyncSession = Depends(get_db)):
    ipo = await IPOService.get_ipo_by_id(db, id)
    if not ipo:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"IPO with id {id} not found")

    consensus = ConsensusGmpService.calculate_consensus_from_readings(ipo.gmp_records or [])
    gmp_obj = None
    if consensus and consensus.get("status") == "fresh" and consensus.get("gmp_amount") is not None:
        gmp_obj = types.SimpleNamespace(
            gmp_amount=consensus.get("gmp_amount"),
            gmp_percentage=consensus.get("gmp_percentage"),
            subject_to_sauda=None,
            recorded_at=datetime.now(timezone.utc),
            source="consensus"
        )

    latest_sub = ipo.subscriptions[0] if ipo.subscriptions else None
    score_result = ScoringService.calculate_score(ipo, latest_sub, gmp_obj)

    rec_val = score_result["recommendation"]
    if hasattr(rec_val, "value"):
        rec_val = rec_val.value

    return {
        "ipo_id": ipo.id,
        "symbol": ipo.symbol,
        "company_name": ipo.company_name,
        "composite_score": score_result["composite_score"],
        "recommendation": rec_val,
        "pillars": score_result["rationale"]["pillars"],
        "positive_factors": score_result["rationale"]["positive_factors"],
        "risk_factors": score_result["rationale"]["risk_factors"]
    }


@router.get("/{id}/gmp/trend", summary="Get multi-source and consensus GMP trend history")
async def get_gmp_trend(id: int, db: AsyncSession = Depends(get_db)):
    ipo = await IPOService.get_ipo_by_id(db, id)
    if not ipo:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"IPO with id {id} not found")

    records = list(ipo.gmp_records or [])
    records.sort(key=lambda r: r.recorded_at if r.recorded_at else datetime.min.replace(tzinfo=timezone.utc))

    ist_tz = timezone(timedelta(hours=5, minutes=30))
    sources_data: Dict[str, List[Dict[str, Any]]] = {}

    for r in records:
        if not r.recorded_at:
            continue
        src = r.source or "unknown"
        if src not in sources_data:
            sources_data[src] = []
        r_dt = r.recorded_at if r.recorded_at.tzinfo else r.recorded_at.replace(tzinfo=timezone.utc)
        ist_dt = r_dt.astimezone(ist_tz)
        sources_data[src].append({
            "recorded_at": ist_dt.isoformat(),
            "gmp_amount": r.gmp_amount,
            "gmp_percentage": r.gmp_percentage
        })

    unique_timestamps = sorted({
        (r.recorded_at if r.recorded_at.tzinfo else r.recorded_at.replace(tzinfo=timezone.utc))
        for r in records if r.recorded_at
    })

    consensus_line: List[Dict[str, Any]] = []
    for ts in unique_timestamps:
        active_at_ts = [
            r for r in records
            if r.recorded_at and (
                (r.recorded_at if r.recorded_at.tzinfo else r.recorded_at.replace(tzinfo=timezone.utc)) <= ts and
                (ts - (r.recorded_at if r.recorded_at.tzinfo else r.recorded_at.replace(tzinfo=timezone.utc))).total_seconds() <= 86400
            )
        ]
        cons = ConsensusGmpService.calculate_consensus_from_readings(active_at_ts, now=ts)
        amt = cons.get("gmp_amount")
        pct = cons.get("gmp_percentage")
        if amt is None and pct is None and cons.get("last_known"):
            amt = cons["last_known"]["gmp_amount"]
            pct = cons["last_known"]["gmp_percentage"]

        if amt is not None or pct is not None:
            consensus_line.append({
                "recorded_at": ts.astimezone(ist_tz).isoformat(),
                "gmp_amount": amt,
                "gmp_percentage": pct,
                "sources_count": cons.get("sources_count", 0)
            })

    return {
        "ipo_id": ipo.id,
        "symbol": ipo.symbol,
        "sources": sources_data,
        "consensus": consensus_line,
        "total_readings": len(records)
    }


import re


def _get_angelone_target_url(company_name: str) -> str:
    """
    Returns the canonical Angel One live IPO application portal URL:
    https://www.angelone.in/ipo-app/
    This takes authenticated users directly to their active bidding and application dashboard.
    """
    return "https://www.angelone.in/ipo-app/"




@router.get("/{id}/apply/angelone", summary="Redirect to live Angel One IPO application portal")
async def redirect_angelone_apply(id: int, db: AsyncSession = Depends(get_db)):
    """
    Redirects the user directly to the Angel One IPO portal to apply for this issue.
    Only permitted for LIVE or Pre-Apply open issues.
    """
    ipo = await IPOService.get_ipo_by_id(db, id)
    if not ipo:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"IPO with id {id} not found")
    
    can_apply, _ = _check_apply_eligibility(ipo)
    if not can_apply:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Bidding unavailable for {ipo.symbol}. The issue is {ipo.status.value.lower()} and no longer accepting bids."
        )

    target_url = _get_angelone_target_url(ipo.company_name)
    return RedirectResponse(url=target_url, status_code=status.HTTP_307_TEMPORARY_REDIRECT)


@router.get("/symbol/{symbol}/apply/angelone", summary="Redirect to live Angel One IPO application portal by ticker symbol")
async def redirect_angelone_apply_by_symbol(symbol: str, db: AsyncSession = Depends(get_db)):
    """
    Redirects to the Angel One IPO portal matching ticker symbol.
    Only permitted for LIVE or Pre-Apply open issues.
    """
    ipo = await IPOService.get_ipo_by_symbol(db, symbol)
    if not ipo:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"IPO with symbol '{symbol}' not found")
    
    can_apply, _ = _check_apply_eligibility(ipo)
    if not can_apply:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Bidding unavailable for {ipo.symbol}. The issue is {ipo.status.value.lower()} and no longer accepting bids."
        )

    target_url = _get_angelone_target_url(ipo.company_name)
    return RedirectResponse(url=target_url, status_code=status.HTTP_307_TEMPORARY_REDIRECT)


@router.post("/ask", response_model=IPOAskResponse, summary="Ask IPO AI Assistant (Gemini / Groq)")
async def ask_ipo_assistant(
    request: IPOAskRequest,
    db: AsyncSession = Depends(get_db)
):
    """
    IPO-only AI assistant with smart failover across Gemini and Groq.
    Answers queries about IPO dates, GMP trends, subscription, scoring, and analysis.
    """
    if not request.query or not request.query.strip():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Query cannot be empty"
        )
    reply, provider = await groq_answer_ipo_query(request.query.strip(), db=db)
    return IPOAskResponse(reply=reply, provider=provider)



