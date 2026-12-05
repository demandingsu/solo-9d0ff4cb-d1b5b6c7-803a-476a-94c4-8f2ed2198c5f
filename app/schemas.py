"""API 请求/响应模型与统一业务异常。"""

from __future__ import annotations

from typing import Any, Optional

from pydantic import BaseModel, Field, field_validator, model_validator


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


def _clean_box_no(value: str) -> str:
    value = value.strip()
    if not value:
        raise ValueError("箱号不能为空")
    return value


class BoxMergeCreate(BaseModel):
    """登记并箱：两个原箱 + 一个新箱（三个箱号必须互不相同）。"""

    source_box_nos: list[str] = Field(
        ...,
        min_length=2,
        max_length=2,
        description="两个原箱箱号（并箱后退出，只作为历史可查）",
        json_schema_extra={"examples": [["BX-1001", "BX-1002"]]},
    )
    new_box_no: str = Field(
        ...,
        min_length=1,
        max_length=64,
        description="新箱箱号（须已出过现用签；并箱后保留）",
        json_schema_extra={"examples": ["BX-2001"]},
    )
    net_tolerance_grams: float = Field(
        ...,
        ge=0,
        description="净重允差（克）：新箱净重与两原箱合计之差的绝对值不得超过该值",
        json_schema_extra={"examples": [10]},
    )
    note: Optional[str] = Field(default=None, max_length=500)

    @field_validator("new_box_no")
    @classmethod
    def _clean_new_box(cls, v: str) -> str:
        return _clean_box_no(v)

    @field_validator("source_box_nos")
    @classmethod
    def _clean_sources(cls, v: list[str]) -> list[str]:
        cleaned = [_clean_box_no(x) for x in v]
        if len(set(cleaned)) != len(cleaned):
            raise ValueError("两个原箱箱号必须不同")
        return cleaned

    @field_validator("note")
    @classmethod
    def _strip_note(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        v = v.strip()
        return v or None

    @model_validator(mode="after")
    def _three_distinct(self) -> "BoxMergeCreate":
        boxes = [*self.source_box_nos, self.new_box_no]
        if len(set(boxes)) != 3:
            raise ValueError("并箱需要三个互不相同的箱号（两个原箱 + 一个新箱）")
        return self
