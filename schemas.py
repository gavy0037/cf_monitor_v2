from pydantic import BaseModel, ConfigDict, Field
from typing import Optional, List
from datetime import datetime

class UserProfileResponse(BaseModel):
    cf_handle: str
    current_rating: int
    max_rating: int
    last_fetched: datetime

    model_config = ConfigDict(from_attributes=True)

class DailyStatsResponse(BaseModel):
    handle: str
    date: str
    accepted_count: int
    average_difficulty: float

    model_config = ConfigDict(from_attributes=True)

class ProblemLogCreate(BaseModel):
    handle: str
    problem_id: str
    problem_title: str
    rating: Optional[int] = None
    status: str # 'AC', 'FAILED', 'UP_SOLVING'
    mistake_category: Optional[str] = None
    custom_notes: Optional[str] = None
    solved_date: str

class ProblemLogResponse(BaseModel):
    id: int
    handle: str
    problem_id: str
    problem_title: str
    rating: Optional[int]
    status: str
    mistake_category: Optional[str]
    custom_notes: Optional[str]
    solved_date: str
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)

class DashboardResponse(BaseModel):
    cf_handle: str
    rating: int
    rank: str
    accepted_today: int
    average_difficulty_today: float
    recent_submissions: List[dict]
    wa_today: int = 0


class RevisitCreate(BaseModel):
    handle: str
    url: str
    note: Optional[str] = None
    tz: int = Field(0, ge=-840, le=840)  # minutes east of UTC, so "added today" means the user's day
