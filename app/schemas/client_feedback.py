from datetime import datetime
from typing import Dict, List, Literal, Optional
from pydantic import BaseModel, Field, field_validator


SolutionChoice = Literal["using_now", "interested", "not_needed"]

PAIN_POINT_OPTIONS = [
    "Failed / declined transactions",
    "Settlement delays",
    "High MDR / transaction costs",
    "Manual reconciliation",
    "Managing multiple PG integrations",
    "Bank or PG downtime",
    "Refund handling",
    "Slow support / escalations",
    "KYC & compliance effort",
    "Lack of reports & visibility",
]

AREA_RATING_KEYS = [
    "transaction_success_rate",
    "settlement_speed",
    "ease_of_integration",
    "support_responsiveness",
    "dashboard_reports",
    "value_for_money",
]

FEATURE_OPTIONS = [
    "Smart routing across PGs",
    "Real-time reconciliation dashboard",
    "Bulk payouts via Excel upload",
    "Payment links & QR",
    "UPI AutoPay / recurring mandates",
    "Virtual accounts",
    "Instant failure alerts (WhatsApp/SMS)",
    "Better API docs & sandbox",
    "Success-rate analytics",
    "International payments",
    "Mobile app for approvals",
]

SOLUTION_KEYS = [
    "upi_pay_in",
    "payment_gateway",
    "payment_links",
    "dynamic_static_qr",
    "virtual_accounts",
    "upi_autopay_enach",
    "payouts",
    "bulk_payouts",
    "account_upi_verification",
    "payment_orchestration",
    "smart_routing",
    "reconciliation_reports",
]


class FeedbackLinkCreate(BaseModel):
    client_name: Optional[str] = Field(default=None, max_length=255)
    client_email: Optional[str] = Field(default=None, max_length=255)

    @field_validator("client_name", "client_email", mode="before")
    @classmethod
    def _strip_empty(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        s = v.strip()
        return s or None


class FeedbackSubmissionIn(BaseModel):
    # Section 1: About you
    name: str = Field(..., min_length=1, max_length=255)
    designation: Optional[str] = Field(default=None, max_length=255)
    company: str = Field(..., min_length=1, max_length=255)
    industry: Optional[str] = Field(default=None, max_length=255)
    email: str = Field(..., min_length=3, max_length=255)
    phone: Optional[str] = Field(default=None, max_length=100)
    tenure: Optional[str] = Field(default=None, max_length=100)

    # Section 2: Your pain points
    pain_points: List[str] = Field(default_factory=list)
    biggest_pain_point: Optional[str] = Field(default=None, max_length=5000)

    # Section 3: How are we doing?
    overall_rating: int = Field(..., ge=1, le=5)
    area_ratings: Dict[str, int] = Field(default_factory=dict)
    liked_most: Optional[str] = Field(default=None, max_length=5000)
    improve_first: Optional[str] = Field(default=None, max_length=5000)

    # Section 4: Features you'd like
    desired_features: List[str] = Field(default_factory=list)
    other_feature_request: Optional[str] = Field(default=None, max_length=5000)

    # Section 5: Would you recommend us?
    nps_score: int = Field(..., ge=0, le=10)
    nps_reason: Optional[str] = Field(default=None, max_length=5000)
    referral_contact_name: Optional[str] = Field(default=None, max_length=255)
    referral_contact_info: Optional[str] = Field(default=None, max_length=255)

    # Section 6: A few words for our website
    testimonial: Optional[str] = Field(default=None, max_length=5000)
    testimonial_consent: bool = False

    # Section 7: Our solutions
    solutions_feedback: Dict[str, SolutionChoice] = Field(default_factory=dict)
    other_solution_request: Optional[str] = Field(default=None, max_length=5000)
    arrange_demo: bool = False

    @field_validator("name", "company", "email")
    @classmethod
    def _non_blank(cls, v: str) -> str:
        s = v.strip()
        if not s:
            raise ValueError("This field is required")
        return s

    @field_validator("email")
    @classmethod
    def _basic_email(cls, v: str) -> str:
        if "@" not in v or "." not in v.split("@", 1)[-1]:
            raise ValueError("Please enter a valid email address")
        return v

    @field_validator("area_ratings")
    @classmethod
    def _validate_area_ratings(cls, v: Dict[str, int]) -> Dict[str, int]:
        cleaned: Dict[str, int] = {}
        for k, val in v.items():
            if k in AREA_RATING_KEYS:
                if not (1 <= int(val) <= 5):
                    raise ValueError(f"Area rating for {k} must be between 1 and 5")
                cleaned[k] = int(val)
        return cleaned

    @field_validator("solutions_feedback")
    @classmethod
    def _validate_solutions(cls, v: Dict[str, SolutionChoice]) -> Dict[str, SolutionChoice]:
        return {k: val for k, val in v.items() if k in SOLUTION_KEYS}


class FeedbackSubmissionOut(BaseModel):
    id: int
    name: str
    designation: Optional[str] = None
    company: str
    industry: Optional[str] = None
    email: str
    phone: Optional[str] = None
    tenure: Optional[str] = None
    pain_points: List[str] = Field(default_factory=list)
    biggest_pain_point: Optional[str] = None
    overall_rating: int
    area_ratings: Dict[str, int] = Field(default_factory=dict)
    liked_most: Optional[str] = None
    improve_first: Optional[str] = None
    desired_features: List[str] = Field(default_factory=list)
    other_feature_request: Optional[str] = None
    nps_score: int
    nps_reason: Optional[str] = None
    referral_contact_name: Optional[str] = None
    referral_contact_info: Optional[str] = None
    testimonial: Optional[str] = None
    testimonial_consent: bool = False
    solutions_feedback: Dict[str, str] = Field(default_factory=dict)
    other_solution_request: Optional[str] = None
    arrange_demo: bool = False
    submitted_at: datetime


class FeedbackLinkOut(BaseModel):
    id: int
    token: str
    client_name: Optional[str] = None
    client_email: Optional[str] = None
    status: Literal["active", "submitted", "expired", "revoked"]
    created_at: datetime
    expires_at: datetime
    used_at: Optional[datetime] = None
    is_revoked: bool
    submission: Optional[FeedbackSubmissionOut] = None
