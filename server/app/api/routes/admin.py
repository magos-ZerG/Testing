import hmac
import logging

from fastapi import APIRouter, Depends, Header, HTTPException, Response, status

from app.api.route_logging import LoggedRoute
from app.core.config import settings
from app.schemas.auth import (
    PasswordAgeRequest,
    TechnicalUserCreateRequest,
    TechnicalUserResponse,
    TelegramBindRequest,
)
from app.services.admin_service import AdminService
from app.services.deps import get_admin_service, get_telegram_service
from app.services.telegram_service import TelegramService

logger = logging.getLogger(__name__)


def require_admin_token(x_admin_token: str | None = Header(default=None, alias="X-Admin-Token")) -> None:
    if not settings.admin_api_token:
        # The admin API does not exist unless a token is provisioned (e.g. from GitLab CI secrets).
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not Found")
    if not x_admin_token or not hmac.compare_digest(x_admin_token, settings.admin_api_token):
        logger.warning("Admin API: invalid or missing admin token")
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid admin token")


router = APIRouter(
    prefix="/api/v1/admin/technical-users",
    tags=["admin"],
    route_class=LoggedRoute,
    dependencies=[Depends(require_admin_token)],
)


@router.post("", response_model=TechnicalUserResponse, status_code=status.HTTP_201_CREATED)
def create_technical_user(payload: TechnicalUserCreateRequest, admin: AdminService = Depends(get_admin_service)):
    return admin.view(admin.create_technical_user(str(payload.email), payload.password))


@router.get("/{user_id}", response_model=TechnicalUserResponse)
def get_technical_user(user_id: str, admin: AdminService = Depends(get_admin_service)):
    return admin.view(admin.get_technical_user(user_id))


@router.post("/{user_id}/password-age", response_model=TechnicalUserResponse)
def set_password_age(user_id: str, payload: PasswordAgeRequest, admin: AdminService = Depends(get_admin_service)):
    return admin.view(admin.set_password_age(user_id, payload.days))


@router.post("/{user_id}/telegram", status_code=status.HTTP_204_NO_CONTENT)
def bind_telegram_chat(
    user_id: str,
    payload: TelegramBindRequest,
    admin: AdminService = Depends(get_admin_service),
    tg: TelegramService = Depends(get_telegram_service),
):
    """LR8: links a technical user to a known chat without /start (real-service E2E, demo)."""
    tg.bind_chat(admin.get_technical_user(user_id).id, payload.chatId)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.delete("/{user_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_technical_user(user_id: str, admin: AdminService = Depends(get_admin_service)):
    admin.delete_technical_user(user_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
