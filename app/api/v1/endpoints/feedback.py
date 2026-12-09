from datetime import datetime, timedelta
from io import BytesIO
import secrets
from typing import Any, List, Optional

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from sqlalchemy import update as sa_update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select
from sqlalchemy.orm import selectinload

from app.api import deps
from app.core.responses import APIResponse, success_response
from app.models.client_feedback import ClientFeedbackLink, ClientFeedbackSubmission
from app.models.user import User
from app.schemas.client_feedback import (
    AREA_RATING_KEYS,
    FeedbackLinkCreate,
    FeedbackLinkOut,
    FeedbackSubmissionIn,
    FeedbackSubmissionOut,
    SOLUTION_KEYS,
)

router = APIRouter()

LINK_TTL_HOURS = 48

AREA_LABELS = {
    "transaction_success_rate": "Transaction success rate",
    "settlement_speed": "Settlement speed",
    "ease_of_integration": "Ease of integration",
    "support_responsiveness": "Support responsiveness",
    "dashboard_reports": "Dashboard & reports",
    "value_for_money": "Value for money",
}

SOLUTION_LABELS = {
    "upi_pay_in": "UPI pay-in",
    "payment_gateway": "Payment gateway",
    "payment_links": "Payment links",
    "dynamic_static_qr": "Dynamic & static QR",
    "virtual_accounts": "Virtual accounts",
    "upi_autopay_enach": "UPI AutoPay & eNACH",
    "payouts": "Payouts",
    "bulk_payouts": "Bulk payouts",
    "account_upi_verification": "Account & UPI ID verification",
    "payment_orchestration": "Payment orchestration",
    "smart_routing": "Smart routing",
    "reconciliation_reports": "Reconciliation & reports",
}

SOLUTION_CHOICE_LABELS = {
    "using_now": "Using now",
    "interested": "Interested",
    "not_needed": "Not needed",
}


def _role(user: User) -> str:
    role = getattr(user, "role", "") or ""
    return str(role.value if hasattr(role, "value") else role).lower()


async def ceo_only(current_user: User = Depends(deps.get_current_user)) -> User:
    if _role(current_user) != "ceo":
        raise HTTPException(
            status_code=403,
            detail="Only the CEO can access Client Feedback.",
        )
    return current_user


def _compute_status(link: ClientFeedbackLink, now: datetime) -> str:
    if link.is_revoked:
        return "revoked"
    if link.used_at is not None:
        return "submitted"
    if now > link.expires_at:
        return "expired"
    return "active"


def _serialize_submission(sub: Optional[ClientFeedbackSubmission]) -> Optional[dict]:
    if not sub:
        return None
    return FeedbackSubmissionOut(
        id=sub.id,
        name=sub.name,
        designation=sub.designation,
        company=sub.company,
        industry=sub.industry,
        email=sub.email,
        phone=sub.phone,
        tenure=sub.tenure,
        pain_points=sub.pain_points or [],
        biggest_pain_point=sub.biggest_pain_point,
        overall_rating=sub.overall_rating,
        area_ratings=sub.area_ratings or {},
        liked_most=sub.liked_most,
        improve_first=sub.improve_first,
        desired_features=sub.desired_features or [],
        other_feature_request=sub.other_feature_request,
        nps_score=sub.nps_score,
        nps_reason=sub.nps_reason,
        referral_contact_name=sub.referral_contact_name,
        referral_contact_info=sub.referral_contact_info,
        testimonial=sub.testimonial,
        testimonial_consent=bool(sub.testimonial_consent),
        solutions_feedback=sub.solutions_feedback or {},
        other_solution_request=sub.other_solution_request,
        arrange_demo=bool(sub.arrange_demo),
        submitted_at=sub.submitted_at,
    ).model_dump(mode="json")


def _serialize_link(link: ClientFeedbackLink, now: datetime) -> dict:
    return FeedbackLinkOut(
        id=link.id,
        token=link.token,
        client_name=link.client_name,
        client_email=link.client_email,
        status=_compute_status(link, now),
        created_at=link.created_at,
        expires_at=link.expires_at,
        used_at=link.used_at,
        is_revoked=bool(link.is_revoked),
        submission=_serialize_submission(link.submission),
    ).model_dump(mode="json")


# ----------------------------------------------------------------- CEO admin routes


@router.post("/links", response_model=APIResponse)
async def create_feedback_link(
    payload: FeedbackLinkCreate,
    db: AsyncSession = Depends(deps.get_db),
    current_user: User = Depends(ceo_only),
) -> Any:
    """Generate a 48-hour single-use private feedback link."""
    now = datetime.utcnow()
    link = ClientFeedbackLink(
        token=secrets.token_urlsafe(32),
        client_name=payload.client_name,
        client_email=payload.client_email,
        created_by_id=current_user.id,
        created_at=now,
        expires_at=now + timedelta(hours=LINK_TTL_HOURS),
        is_revoked=False,
    )
    db.add(link)
    await db.commit()
    await db.refresh(link)
    link.submission = None
    return success_response(
        data=_serialize_link(link, now),
        message="48-hour feedback link generated",
    )


@router.get("/links", response_model=APIResponse)
async def list_feedback_links(
    db: AsyncSession = Depends(deps.get_db),
    current_user: User = Depends(ceo_only),
) -> Any:
    """List all generated feedback links and their submitted responses."""
    now = datetime.utcnow()
    res = await db.execute(
        select(ClientFeedbackLink)
        .filter(ClientFeedbackLink.is_deleted == False)
        .options(selectinload(ClientFeedbackLink.submission))
        .order_by(ClientFeedbackLink.created_at.desc(), ClientFeedbackLink.id.desc())
    )
    links = res.scalars().all()
    return success_response(
        data=[_serialize_link(link, now) for link in links],
        message="Feedback links fetched",
    )


@router.post("/links/{link_id}/revoke", response_model=APIResponse)
async def revoke_feedback_link(
    link_id: int,
    db: AsyncSession = Depends(deps.get_db),
    current_user: User = Depends(ceo_only),
) -> Any:
    """Revoke an active link so it can no longer be used."""
    res = await db.execute(
        select(ClientFeedbackLink)
        .filter(ClientFeedbackLink.id == link_id, ClientFeedbackLink.is_deleted == False)
        .options(selectinload(ClientFeedbackLink.submission))
    )
    link = res.scalars().first()
    if not link:
        raise HTTPException(status_code=404, detail="Feedback link not found")
    link.is_revoked = True
    await db.commit()
    await db.refresh(link)
    return success_response(
        data=_serialize_link(link, datetime.utcnow()),
        message="Feedback link revoked",
    )


@router.delete("/links/{link_id}", response_model=APIResponse)
async def delete_feedback_link(
    link_id: int,
    db: AsyncSession = Depends(deps.get_db),
    current_user: User = Depends(ceo_only),
) -> Any:
    """Soft-delete a feedback link (and hide it from the CEO list)."""
    res = await db.execute(
        select(ClientFeedbackLink).filter(
            ClientFeedbackLink.id == link_id, ClientFeedbackLink.is_deleted == False
        )
    )
    link = res.scalars().first()
    if not link:
        raise HTTPException(status_code=404, detail="Feedback link not found")
    link.is_deleted = True
    link.is_revoked = True
    await db.commit()
    return success_response(data={"id": link_id}, message="Feedback link deleted")


@router.get("/export.xlsx")
async def export_feedback_excel(
    db: AsyncSession = Depends(deps.get_db),
    current_user: User = Depends(ceo_only),
) -> Any:
    """Export all submitted client feedback responses as an Excel (.xlsx) workbook."""
    res = await db.execute(
        select(ClientFeedbackSubmission)
        .join(ClientFeedbackLink, ClientFeedbackSubmission.link_id == ClientFeedbackLink.id)
        .filter(ClientFeedbackLink.is_deleted == False)
        .options(selectinload(ClientFeedbackSubmission.link))
        .order_by(ClientFeedbackSubmission.submitted_at.desc())
    )
    submissions: List[ClientFeedbackSubmission] = res.scalars().all()

    wb = Workbook()
    ws = wb.active
    ws.title = "Client Feedback"

    headers = [
        "Submission ID",
        "Submitted At (UTC)",
        "Invite Client Name",
        "Invite Client Email",
        "Your Name",
        "Designation",
        "Company",
        "Industry",
        "Email",
        "Phone / WhatsApp",
        "How Long With Us",
        "Legacy Pain Point Tags",
        "Business Pain Point",
        "Overall Rating (1-5)",
        *[f"Area: {AREA_LABELS[k]} (1-5)" for k in AREA_RATING_KEYS],
        "Liked Most",
        "Improve First",
        "Desired Features",
        "Other Feature Request",
        "NPS Score (0-10)",
        "NPS Reason",
        "Referral Contact Name & Company",
        "Referral Email or Phone",
        "Testimonial",
        "Testimonial Publish Consent",
        *[f"Solution: {SOLUTION_LABELS[k]}" for k in SOLUTION_KEYS],
        "Other Solution Request",
        "Arrange Demo Requested",
    ]
    ws.append(headers)

    header_fill = PatternFill(start_color="1F2937", end_color="1F2937", fill_type="solid")
    header_font = Font(bold=True, color="FFFFFF")
    for col_idx in range(1, len(headers) + 1):
        cell = ws.cell(row=1, column=col_idx)
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(horizontal="left", vertical="center", wrap_text=True)

    for sub in submissions:
        area_ratings = sub.area_ratings or {}
        sols = sub.solutions_feedback or {}
        row = [
            sub.id,
            sub.submitted_at.strftime("%Y-%m-%d %H:%M:%S") if sub.submitted_at else "",
            sub.link.client_name if sub.link else "",
            sub.link.client_email if sub.link else "",
            sub.name,
            sub.designation or "",
            sub.company,
            sub.industry or "",
            sub.email,
            sub.phone or "",
            sub.tenure or "",
            ", ".join(sub.pain_points or []),
            sub.biggest_pain_point or "",
            sub.overall_rating,
            *[area_ratings.get(k, "") for k in AREA_RATING_KEYS],
            sub.liked_most or "",
            sub.improve_first or "",
            ", ".join(sub.desired_features or []),
            sub.other_feature_request or "",
            sub.nps_score,
            sub.nps_reason or "",
            sub.referral_contact_name or "",
            sub.referral_contact_info or "",
            sub.testimonial or "",
            "Yes" if sub.testimonial_consent else "No",
            *[SOLUTION_CHOICE_LABELS.get(sols.get(k, ""), "") for k in SOLUTION_KEYS],
            sub.other_solution_request or "",
            "Yes" if sub.arrange_demo else "No",
        ]
        ws.append(row)

    ws.freeze_panes = "A2"
    for col_idx, header in enumerate(headers, start=1):
        max_len = len(str(header))
        for r_idx in range(2, len(submissions) + 2):
            val = str(ws.cell(row=r_idx, column=col_idx).value or "")
            if len(val) > max_len:
                max_len = len(val)
        ws.column_dimensions[get_column_letter(col_idx)].width = min(max(max_len + 3, 14), 48)

    buf = BytesIO()
    wb.save(buf)
    buf.seek(0)

    filename = f"nurofin_client_feedback_{datetime.utcnow().strftime('%Y%m%d_%H%M')}.xlsx"
    return StreamingResponse(
        buf,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


# ----------------------------------------------------------------- Public token routes


def _raise_for_inactive_link(link: Optional[ClientFeedbackLink], now: datetime) -> None:
    if not link or link.is_deleted:
        raise HTTPException(
            status_code=404,
            detail={"code": "invalid", "message": "This feedback link is invalid."},
        )
    if link.is_revoked:
        raise HTTPException(
            status_code=410,
            detail={"code": "revoked", "message": "This feedback link has been deactivated."},
        )
    if link.used_at is not None:
        raise HTTPException(
            status_code=410,
            detail={"code": "used", "message": "This feedback link has already been used."},
        )
    if now > link.expires_at:
        raise HTTPException(
            status_code=410,
            detail={"code": "expired", "message": "This link has expired."},
        )


@router.get("/public/{token}", response_model=APIResponse)
async def get_public_feedback_link(
    token: str,
    db: AsyncSession = Depends(deps.get_db),
) -> Any:
    """Validate a 48-hour private feedback token without requiring login."""
    now = datetime.utcnow()
    res = await db.execute(
        select(ClientFeedbackLink).filter(ClientFeedbackLink.token == token)
    )
    link = res.scalars().first()
    _raise_for_inactive_link(link, now)

    remaining = max(0, int((link.expires_at - now).total_seconds()))
    return success_response(
        data={
            "client_name": link.client_name,
            "client_email": link.client_email,
            "expires_at": link.expires_at.isoformat() + "Z",
            "remaining_seconds": remaining,
        },
        message="Feedback link is active",
    )


@router.post("/public/{token}", response_model=APIResponse)
async def submit_public_feedback(
    token: str,
    payload: FeedbackSubmissionIn,
    db: AsyncSession = Depends(deps.get_db),
) -> Any:
    """Atomically validate token, lock it single-use, and store client feedback."""
    now = datetime.utcnow()
    res = await db.execute(
        select(ClientFeedbackLink).filter(ClientFeedbackLink.token == token)
    )
    link = res.scalars().first()
    _raise_for_inactive_link(link, now)

    lock_stmt = (
        sa_update(ClientFeedbackLink)
        .where(
            ClientFeedbackLink.id == link.id,
            ClientFeedbackLink.used_at.is_(None),
            ClientFeedbackLink.is_revoked == False,
            ClientFeedbackLink.is_deleted == False,
            ClientFeedbackLink.expires_at >= now,
        )
        .values(used_at=now)
    )
    lock_res = await db.execute(lock_stmt)
    if lock_res.rowcount != 1:
        await db.rollback()
        raise HTTPException(
            status_code=410,
            detail={"code": "expired", "message": "This link has expired or has already been used."},
        )

    submission = ClientFeedbackSubmission(
        link_id=link.id,
        name=payload.name,
        designation=payload.designation,
        company=payload.company,
        industry=payload.industry,
        email=payload.email,
        phone=payload.phone,
        tenure=payload.tenure,
        pain_points=payload.pain_points,
        biggest_pain_point=payload.biggest_pain_point,
        overall_rating=payload.overall_rating,
        area_ratings=payload.area_ratings,
        liked_most=payload.liked_most,
        improve_first=payload.improve_first,
        desired_features=payload.desired_features,
        other_feature_request=payload.other_feature_request,
        nps_score=payload.nps_score,
        nps_reason=payload.nps_reason,
        referral_contact_name=payload.referral_contact_name,
        referral_contact_info=payload.referral_contact_info,
        testimonial=payload.testimonial,
        testimonial_consent=payload.testimonial_consent,
        solutions_feedback=payload.solutions_feedback,
        other_solution_request=payload.other_solution_request,
        arrange_demo=payload.arrange_demo,
        submitted_at=now,
    )
    db.add(submission)
    await db.commit()
    await db.refresh(submission)

    return success_response(
        data={"submission_id": submission.id, "submitted_at": submission.submitted_at.isoformat() + "Z"},
        message="Thank you! Your feedback has been submitted.",
    )
