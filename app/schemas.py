"""Request/response models for the card release API."""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import BaseModel, BeforeValidator, Field


def _valid_cell(value: Any) -> Any:
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        raise ValueError("号码必须是字符串或整数")
    return value


Flip = Literal["left_right", "top_bottom", "undecided"]
Number = Annotated[str | int, BeforeValidator(_valid_cell)]
Matrix = list[list[Number]]


# --------------------------------------------------------------------------- #
# Requests
# --------------------------------------------------------------------------- #

class PaperCreate(BaseModel):
    paper_no: str = Field(..., min_length=1, description="纸号（业务主键）")
    front_matrix: Matrix = Field(
        ...,
        description='正面朝上时的号码矩阵，行×列，如 [["101","102"],["103","104"]]',
        json_schema_extra={"example": [["101", "102"], ["103", "104"]]},
    )
    back_matrix: Matrix = Field(
        ...,
        description="背面朝上时的号码矩阵，行列尺寸必须与正面一致",
        json_schema_extra={"example": [["102", "101"], ["104", "103"]]},
    )
    flip: Flip = Field(
        "undecided",
        description="核定翻向：left_right 左右翻、top_bottom 上下翻、undecided 未定",
    )


class MatricesUpdate(BaseModel):
    front_matrix: Matrix = Field(..., description="更正后的正面号码矩阵")
    back_matrix: Matrix = Field(..., description="更正后的背面号码矩阵")


class FlipUpdate(BaseModel):
    flip: Flip = Field(..., description="更正后的翻向")


class ReleaseRequest(BaseModel):
    cells: list[str] = Field(
        ...,
        min_length=1,
        description='要整单放行的正面格号（1 基），如 ["R1C1","R1C2"]',
        json_schema_extra={"example": ["R1C1", "R1C2"]},
    )
    serials: dict[str, str] | None = Field(
        None,
        description="可选：为指定格号指定实体卡序号；未给出的由系统生成",
        json_schema_extra={"example": {"R1C1": "CARD-0001"}},
    )


class DestroyRequest(BaseModel):
    original_order_no: str = Field(..., description="原放行单号")
    original_cell: str = Field(..., description="原放行单内的正面格号")


class ReplacementRequest(BaseModel):
    original_order_no: str = Field(..., description="被追回卡的原放行单号")
    original_cell: str = Field(..., description="被追回卡的原格号")
    serial: str | None = Field(None, description="可选：补印卡的实体序号")


# --------------------------------------------------------------------------- #
# Responses
# --------------------------------------------------------------------------- #

class PaperOut(BaseModel):
    paper_no: str
    front_matrix: list[list[str]]
    back_matrix: list[list[str]]
    flip: Flip
    rows: int
    cols: int
    updated_seq: int
    created_at: str
    updated_at: str


class CellOut(BaseModel):
    cell: str
    front: str
    back: str | list[str]
    numbers: list[str]
    front_back_match: bool = Field(..., description="两面在该格是否同号")
    can_release: bool = Field(..., description="当前是否真的可以放行（含同号卡/重复校验）")
    blockers: list[str] = Field(default_factory=list)


class RetractionOut(BaseModel):
    serial: str
    paper_no: str
    original_order_no: str
    cell: str
    origin_flip: Flip
    origin_numbers: list[str]
    reason: str
    status: Literal["outstanding", "destroyed"]
    created_seq: int
    created_at: str


class CardOut(BaseModel):
    serial: str
    cell: str
    order_no: str
    origin_front: str
    origin_back: str
    origin_flip: Flip
    status: Literal["out", "destroyed"]
    source: Literal["order", "replacement"]


class OrderOut(BaseModel):
    order_no: str
    paper_no: str
    status: Literal["released", "returned"]
    flip: Flip
    cells: list[str]
    numbers: list[str]
    cards: list[CardOut]
    reason: Any = None
    seq: int
    created_at: str


class StatusOut(BaseModel):
    paper_no: str
    flip: Flip
    rows: int
    cols: int
    releasable_cells: list[str]
    cells: list[CellOut]
    retractions: list[RetractionOut] = Field(
        default_factory=list, description="仍须追回的卡（原单号 + 格号）"
    )
    resolved_retractions: list[RetractionOut] = Field(
        default_factory=list, description="已凭原单+格号确认销毁的追回项"
    )


class DestroyOut(BaseModel):
    paper_no: str
    serial: str
    original_order_no: str
    original_cell: str
    seq: int
    retraction_closed: bool


class ReplacementOut(BaseModel):
    order: OrderOut
    paper_no: str
    destroyed_order: str
    destroyed_cell: str
    original_serial: str
    replacement_serial: str
    replacement_seq: int


class HealthOut(BaseModel):
    status: str
    database: str
    detail: Any = None
