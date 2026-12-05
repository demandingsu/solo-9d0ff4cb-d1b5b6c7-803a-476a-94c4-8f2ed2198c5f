"""API 请求/响应模型与统一业务异常。"""

from __future__ import annotations

from typing import Any, Optional

from pydantic import BaseModel, Field, field_validator


class ApiError(Exception):
    """业务规则错误：带 HTTP 状态码、机器可读 code 与附加字段。"""

    def __init__(self, status_code: int, code: str, message: str, **extra: Any) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.extra = extra


def _clean_item_ids(values: list[str]) -> list[str]:
    cleaned = [str(v).strip() for v in values]
    if not cleaned or any(not v for v in cleaned):
        raise ValueError("筐托件号不能为空")
    if len(set(cleaned)) != len(cleaned):
        raise ValueError("同一次录入中筐托件号不能重复")
    return cleaned


class TareRecordCreate(BaseModel):
    ref: Optional[str] = Field(
        default=None,
        max_length=64,
        description="空称记录编号（可选，唯一），如 TC-A1；用于对账",
        json_schema_extra={"examples": ["TC-A1"]},
    )
    items: list[str] = Field(
        ...,
        min_length=1,
        description="本套空称包含的筐/内托件号列表，如 ['K-A1','T-B1']",
        json_schema_extra={"examples": [["K-A1", "T-B1"]]},
    )
    total_grams: float = Field(
        ..., gt=0, description="这套筐托成套空称的总克数（克，必须为正）",
        json_schema_extra={"examples": [1200]},
    )
    note: Optional[str] = Field(default=None, max_length=500, description="备注")

    @field_validator("items")
    @classmethod
    def _validate_items(cls, v: list[str]) -> list[str]:
        return _clean_item_ids(v)

    @field_validator("ref", "note")
    @classmethod
    def _strip_text(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        v = v.strip()
        return v or None


class TareRecordUpdate(BaseModel):
    """更正空称：件号或重量都可以改；只传需要改的字段。"""

    ref: Optional[str] = Field(default=None, max_length=64)
    items: Optional[list[str]] = Field(default=None, min_length=1)
    total_grams: Optional[float] = Field(default=None, gt=0)
    note: Optional[str] = Field(default=None, max_length=500)

    @field_validator("items")
    @classmethod
    def _validate_items(cls, v: Optional[list[str]]) -> Optional[list[str]]:
        return _clean_item_ids(v) if v is not None else None

    @field_validator("ref", "note")
    @classmethod
    def _strip_text(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        v = v.strip()
        return v or None


class LabelIssue(BaseModel):
    box_no: str = Field(
        ..., min_length=1, max_length=64, description="箱号（同一箱重复出签会自动换签）",
        json_schema_extra={"examples": ["BX-1001"]},
    )
    items: list[str] = Field(
        ..., min_length=1, description="本箱实际所用筐托的件号组合",
        json_schema_extra={"examples": [["K-A1", "T-B1"]]},
    )
    gross_grams: float = Field(
        ..., gt=0, description="装果后整箱毛重（克，必须为正）",
        json_schema_extra={"examples": [12500]},
    )
    note: Optional[str] = Field(default=None, max_length=500)

    @field_validator("box_no")
    @classmethod
    def _clean_box(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("箱号不能为空")
        return v

    @field_validator("items")
    @classmethod
    def _validate_items(cls, v: list[str]) -> list[str]:
        return _clean_item_ids(v)
