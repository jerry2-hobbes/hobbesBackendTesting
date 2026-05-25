from __future__ import annotations

from datetime import datetime
from typing import Literal, Optional

from pydantic import BaseModel, Field


PerformanceRange = Literal["today", "yesterday", "7d", "30d", "custom"]
PerformanceGranularity = Literal["hour", "day"]
PerformanceSource = Literal["custom", "baseline"]
PerformanceDataSource = Literal["live", "eval"]
RubricStatus = Literal["active", "draft"]


class ScorePoint(BaseModel):
    ts: datetime
    avg_score: float
    sample_count: int = Field(ge=0)


class PerformanceWindow(BaseModel):
    start: datetime
    end: datetime
    granularity: PerformanceGranularity
    range: PerformanceRange


class RubricTrendSeries(BaseModel):
    key: str
    name: str
    status: RubricStatus
    points: list[ScorePoint]


class RubricOverviewItem(BaseModel):
    criterion_key: str
    name: str
    description: str
    status: RubricStatus
    score_window: Optional[float] = None
    score_7d: Optional[float] = None
    sample_count: int = Field(default=0, ge=0)
    sample_count_7d: int = Field(default=0, ge=0)
    last_modified_at: Optional[datetime] = None
    set_id: str
    active_version_id: Optional[str] = None
    version_id: str


class PerformanceOverviewResponse(BaseModel):
    organization_id: str
    eval_set_name: Optional[str] = None
    range: PerformanceWindow
    trend_series: list[RubricTrendSeries]
    rubrics: list[RubricOverviewItem]


class RubricDetailResponse(BaseModel):
    organization_id: str
    criterion_key: str
    name: str
    description: str
    status: RubricStatus
    score_window: Optional[float] = None
    score_7d: Optional[float] = None
    sample_count: int = Field(default=0, ge=0)
    sample_count_7d: int = Field(default=0, ge=0)
    last_modified_at: Optional[datetime] = None
    evaluation_prompt: str
    set_id: str
    version_id: str


class RubricHistoryResponse(BaseModel):
    organization_id: str
    criterion_key: str
    range: PerformanceWindow
    points: list[ScorePoint]
    summary: dict[str, Optional[float]]


class RubricChangeEvent(BaseModel):
    version_id: str
    version_number: int
    status: str
    timestamp: datetime
    author: Optional[str] = None
    author_user_id: Optional[str] = None
    change_summary: str
    notes: Optional[str] = None


class RubricChangesResponse(BaseModel):
    organization_id: str
    criterion_key: str
    changes: list[RubricChangeEvent]
