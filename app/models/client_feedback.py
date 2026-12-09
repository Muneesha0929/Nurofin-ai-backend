from datetime import datetime
from typing import Any
from sqlalchemy import Boolean, Column, DateTime, ForeignKey, Integer, JSON, String, Text
from sqlalchemy.orm import relationship

from app.db.base_class import Base


class ClientFeedbackLink(Base):
    """Expiring 48-hour single-use private token link for external client feedback."""

    __tablename__ = "client_feedback_link"

    id = Column(Integer, primary_key=True, index=True)
    token = Column(String(128), unique=True, nullable=False, index=True)
    client_name = Column(String(255), nullable=True)
    client_email = Column(String(255), nullable=True)
    created_by_id = Column(Integer, ForeignKey("user.id"), nullable=True)
    expires_at = Column(DateTime, nullable=False)
    used_at = Column(DateTime, nullable=True)
    is_revoked = Column(Boolean, default=False, nullable=False)

    created_by = relationship("User", foreign_keys=[created_by_id])
    submission = relationship(
        "ClientFeedbackSubmission",
        back_populates="link",
        uselist=False,
        cascade="all, delete-orphan",
    )

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)


class ClientFeedbackSubmission(Base):
    """Stored response from a client submitting the 7-section Nurofin GMDI feedback form."""

    __tablename__ = "client_feedback_submission"

    id = Column(Integer, primary_key=True, index=True)
    link_id = Column(
        Integer,
        ForeignKey("client_feedback_link.id", ondelete="CASCADE"),
        unique=True,
        nullable=False,
    )

    # Section 1: About you
    name = Column(String(255), nullable=False)
    designation = Column(String(255), nullable=True)
    company = Column(String(255), nullable=False)
    industry = Column(String(255), nullable=True)
    email = Column(String(255), nullable=False)
    phone = Column(String(100), nullable=True)
    tenure = Column(String(100), nullable=True)

    # Section 2: Your pain points
    pain_points = Column(JSON, nullable=False, default=list)
    biggest_pain_point = Column(Text, nullable=True)

    # Section 3: How are we doing?
    overall_rating = Column(Integer, nullable=False)
    area_ratings = Column(JSON, nullable=False, default=dict)
    liked_most = Column(Text, nullable=True)
    improve_first = Column(Text, nullable=True)

    # Section 4: Features you'd like
    desired_features = Column(JSON, nullable=False, default=list)
    other_feature_request = Column(Text, nullable=True)

    # Section 5: Would you recommend us?
    nps_score = Column(Integer, nullable=False)
    nps_reason = Column(Text, nullable=True)
    referral_contact_name = Column(String(255), nullable=True)
    referral_contact_info = Column(String(255), nullable=True)

    # Section 6: A few words for our website
    testimonial = Column(Text, nullable=True)
    testimonial_consent = Column(Boolean, default=False, nullable=False)

    # Section 7: Our solutions
    solutions_feedback = Column(JSON, nullable=False, default=dict)
    other_solution_request = Column(Text, nullable=True)
    arrange_demo = Column(Boolean, default=False, nullable=False)

    submitted_at = Column(DateTime, nullable=False, default=datetime.utcnow)

    link = relationship("ClientFeedbackLink", back_populates="submission")

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
