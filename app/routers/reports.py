"""POST /api/reports — "Denunciar resposta" from inside the app (flueai-app
docs/specs/2026-12-12-plantao-reserva-e-denuncia.md, ticket 03; ADR 0005)."""
from fastapi import APIRouter, Depends, HTTPException

from app.core.auth import AuthUser, get_current_user
from app.schemas.reports import FluaReportRequest, FluaReportResponse
from app.services import flua_reports

router = APIRouter(prefix="/api", tags=["reports"])

REPORT_LIMIT = {
    "code": "report_limit",
    "message": "Você já enviou muitas denúncias nesta hora. Tente de novo mais tarde.",
}
REPORT_UNAVAILABLE = {
    "code": "report_unavailable",
    "message": "Não foi possível enviar a denúncia agora.",
}


@router.post("/reports", response_model=FluaReportResponse, status_code=201)
async def report_flua_reply(
    body: FluaReportRequest,
    user: AuthUser = Depends(get_current_user),
) -> FluaReportResponse:
    """Keeps the report (201 with its id). 429 report_limit past 10 in the account's last hour; 503
    report_unavailable when it could not be kept (the app offers the support e-mail instead)."""
    try:
        report_id = await flua_reports.save(user.id, body)
    except flua_reports.ReportLimitReached as err:
        raise HTTPException(status_code=429, detail=REPORT_LIMIT) from err
    except flua_reports.ReportUnavailable as err:
        raise HTTPException(status_code=503, detail=REPORT_UNAVAILABLE) from err
    return FluaReportResponse(id=report_id)
