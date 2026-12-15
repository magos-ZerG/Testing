"""LR8: Telegram integration API (for the mobile app: Profile -> Telegram)."""

from fastapi import APIRouter, Depends, HTTPException, Query, status

from app.api.route_logging import LoggedRoute
from app.core.config import settings
from app.integrations.telegram.client import TelegramError
from app.models.user import User
from app.services.deps import get_current_user, get_telegram_service
from app.services.telegram_service import TelegramService, bot_identity, notification_dto


def require_telegram_enabled() -> None:
    if not settings.telegram_enabled:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="Telegram integration is disabled")


router = APIRouter(
    prefix="/api/v1/telegram",
    tags=["telegram"],
    route_class=LoggedRoute,
    dependencies=[Depends(require_telegram_enabled)],
)


@router.get("/bot")
def bot():
    """Bot identity from getMe — also a health check of the configured Telegram endpoint (mock or real)."""
    try:
        me = bot_identity()
    except TelegramError as exc:
        bot_identity.cache_clear()
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=f"Telegram unavailable: {exc}") from None
    return {
        "id": me.id,
        "username": me.username,
        "firstName": me.first_name,
        "apiBaseUrl": settings.telegram_api_base_url,
    }


@router.post("/link")
def start_link(user: User = Depends(get_current_user), tg: TelegramService = Depends(get_telegram_service)):
    try:
        return tg.start_link(str(user.id))
    except TelegramError as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=f"Telegram unavailable: {exc}") from None


@router.get("/link")
def link_status(user: User = Depends(get_current_user), tg: TelegramService = Depends(get_telegram_service)):
    return tg.link_status(str(user.id))


@router.delete("/link")
def unlink(user: User = Depends(get_current_user), tg: TelegramService = Depends(get_telegram_service)):
    return {"unlinked": tg.unlink(str(user.id))}


@router.post("/test-message")
def test_message(user: User = Depends(get_current_user), tg: TelegramService = Depends(get_telegram_service)):
    return notification_dto(tg.send_test(str(user.id)))


@router.get("/notifications")
def notifications(
    limit: int = Query(default=50, ge=1, le=200),
    user: User = Depends(get_current_user),
    tg: TelegramService = Depends(get_telegram_service),
):
    return [notification_dto(n) for n in tg.repo.list_notifications(str(user.id), limit)]
