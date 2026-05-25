from pydantic import BaseModel, EmailStr
from typing import Optional


class EmailCheckRequest(BaseModel):
    email: EmailStr


class EmailClassifyRequest(BaseModel):
    email: EmailStr


class EmailClassifyResponse(BaseModel):
    is_corporate: bool
    domain: Optional[str] = None


class EmailCheckResponse(BaseModel):
    email: str
    valid: bool
    syntax_valid: bool
    domain_valid: bool
    mx_records_found: bool
    provider_name: str
    provider_type: str  # "personal", "corporate", "disposable", "unknown"
    is_disposable: bool
    is_corporate: bool
    is_personal: bool
    corporate_domain: Optional[str] = None
    message: str
