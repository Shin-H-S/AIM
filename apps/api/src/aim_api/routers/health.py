from typing import Literal

from fastapi import APIRouter
from pydantic import BaseModel

router = APIRouter(tags=["health"])


class HealthResponse(BaseModel):
    status: Literal["ok"]
    service: Literal["aim-api"]


# 외부 업타임 모니터는 본문이 필요 없어 HEAD로 확인한다(UptimeRobot의 HTTP(s) 유형이
# 기본으로 그렇다). FastAPI는 Starlette의 Route와 달리 GET 라우트에 HEAD를 붙여 주지
# 않으므로, 따로 등록하지 않으면 405가 나가고 정상인 API가 Down으로 기록된다.
# 같은 핸들러를 HEAD에도 걸어 GET과 같은 헤더를 내보낸다 — 본문은 ASGI 서버가 뺀다.
# 스키마에서는 뺀다: GET과 계약이 같아 생성되는 프런트 타입에 더할 것이 없다.
@router.head("/health", include_in_schema=False)
@router.get("/health", response_model=HealthResponse)
async def health_check() -> HealthResponse:
    return HealthResponse(status="ok", service="aim-api")
