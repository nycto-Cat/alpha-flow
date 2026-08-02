"""Pydantic schemas for structured LLM outputs (factor mining, consult, auto-trade)."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, RootModel, field_validator


class FactorCandidateItem(BaseModel):
    """Single mined factor candidate from quant_researcher LLM."""

    name: str | None = None
    expression: str = Field(min_length=1)
    hypothesis: str = Field(min_length=1)
    family: str | None = None
    fields_used: list[str] | None = None
    rationale: str | None = None

    @field_validator("expression", "hypothesis", mode="before")
    @classmethod
    def _strip_required(cls, v: object) -> str:
        s = str(v or "").strip()
        if not s:
            raise ValueError("required")
        return s


class FactorCandidateList(RootModel[list[FactorCandidateItem]]):
    """Root JSON array of factor candidates."""


# --- Expert consult ---


ExpertRating = Literal["bullish", "neutral", "bearish"]


class ExpertOpinion(BaseModel):
    symbol: str = Field(min_length=1)
    rating: ExpertRating = "neutral"
    score: float | int | None = None
    rationale: str = ""
    confidence: float | None = None
    cites: list[str] = Field(default_factory=list)

    @field_validator("rating", mode="before")
    @classmethod
    def _normalize_rating(cls, v: object) -> str:
        s = str(v or "neutral").lower().strip()
        if s in {"bullish", "neutral", "bearish"}:
            return s
        return "neutral"


class ExpertConsultOutput(BaseModel):
    role_id: str | None = None
    opinions: list[ExpertOpinion] = Field(default_factory=list)
    summary: str = ""


# --- Strategy manager ---


TradeSide = Literal["buy", "sell", "hold", "reject"]


class StrategyAction(BaseModel):
    symbol: str = ""
    side: TradeSide
    quantity_pct: float = 0
    rationale: str = ""
    pool_override: bool = False


class StrategyManagerDecision(BaseModel):
    summary: str = ""
    actions: list[StrategyAction] = Field(default_factory=list)


# --- Risk officer ---


RiskVerdict = Literal["approve", "veto"]


class RiskOfficerOutput(BaseModel):
    verdict: RiskVerdict = "approve"
    reason: str = ""
    flags: list[str] = Field(default_factory=list)
