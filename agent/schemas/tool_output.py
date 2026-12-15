"""모든 툴이 공유하는 반환 봉투 (기획서 §6).

바깥 구조는 4명이 똑같이 쓰고, 안쪽 data 만 툴마다 다르다. 통합 쪽은 status 만 보고 분기한다.

  success : data 있음
  no_data : 조회는 됐으나 결과 없음 → data=None, 사유는 caveats[0]
  error   : 조회 자체가 실패       → data=None, 사유는 error, caveats=[]
"""

from __future__ import annotations

from typing import Any, Literal, Optional

from pydantic import BaseModel, ConfigDict, model_serializer, model_validator


class Source(BaseModel):
    """근거 출처. 인용 검증이 이 ref 로 원본을 되찾는다.

    ref 포맷(type 별): internal "run_id=... / entity_id=...", openfda_label "effective_time=...",
    europepmc "PMID:<id>", kfda "entity_id=...", rxnorm "rxcui=<id>" (check_combination).
    """

    model_config = ConfigDict(extra="forbid")

    type: Literal["internal", "openfda_label", "europepmc", "kfda", "rxnorm"]
    ref: str


class ToolOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tool: str
    status: Literal["success", "no_data", "error"]
    data: Optional[dict[str, Any]] = None
    sources: list[Source] = []
    caveats: list[str] = []
    error: Optional[str] = None

    @model_validator(mode="after")
    def _check_status_rules(self) -> "ToolOutput":
        if self.status == "success":
            if self.data is None:
                raise ValueError("success 면 data 가 있어야 한다")
        elif self.data is not None:
            raise ValueError(f"{self.status} 면 data 는 None 이어야 한다")
        if self.status == "no_data" and not self.caveats:
            raise ValueError("no_data 면 caveats[0] 에 사유가 있어야 한다")
        if self.status == "error":
            if not self.error:
                raise ValueError("error 면 error 에 사유가 있어야 한다")
            if self.caveats:
                raise ValueError("error 면 caveats 는 비어 있어야 한다")
        elif self.error is not None:
            raise ValueError("error 필드는 status=error 일 때만 쓴다")
        return self

    @model_serializer(mode="wrap")
    def _drop_unused_error(self, handler):
        # §6: error 필드는 조회 실패일 때만 추가되는 필드다.
        out = handler(self)
        if self.status != "error":
            out.pop("error", None)
        return out


def success(tool: str, data: BaseModel, sources: list[Source],
            caveats: Optional[list[str]] = None) -> ToolOutput:
    return ToolOutput(tool=tool, status="success", data=data.model_dump(),
                      sources=sources, caveats=caveats or [])


def no_data(tool: str, reason: str) -> ToolOutput:
    return ToolOutput(tool=tool, status="no_data", caveats=[reason])


def error(tool: str, reason: str) -> ToolOutput:
    return ToolOutput(tool=tool, status="error", error=reason)
