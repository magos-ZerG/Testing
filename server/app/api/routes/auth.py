from fastapi import APIRouter, Cookie, Depends, Response, status

from app.api.route_logging import LoggedRoute
from app.core.config import settings
from app.models.user import User
from app.schemas.auth import (
    AuthPolicyResponse,
    ExpiredPasswordChangeRequest,
    LoginRequest,
    LoginStepResponse,
    PasswordChangeRequest,
    RecoveryConfirmRequest,
    RecoveryRequest,
    RefreshRequest,
    RegisterRequest,
    StatusResponse,
    TokenPairResponse,
    UserResponse,
    VerifyLoginRequest,
)
from app.services.auth_service import (
    DEVICE_COOKIE_NAME,
    DEVICE_COOKIE_PATH,
    ISSUED_DEVICE_TOKEN,
    AuthService,
)
from app.services.deps import get_auth_service, get_current_user

router = APIRouter(prefix="/api/v1/auth", tags=["auth"], route_class=LoggedRoute)


def _apply_device_cookie(result: dict, response: Response) -> dict:
    """Moves an issued device token into an HttpOnly cookie: it never appears in the JSON body."""
    token = result.pop(ISSUED_DEVICE_TOKEN, None)
    if token:
        response.set_cookie(
            DEVICE_COOKIE_NAME,
            token,
            max_age=settings.auth_device_trust_days * 24 * 3600,
            path=DEVICE_COOKIE_PATH,
            secure=settings.auth_device_cookie_secure,
            httponly=True,
            samesite="strict",
        )
    return result


@router.post("/register", response_model=UserResponse)
def register(payload: RegisterRequest, auth: AuthService = Depends(get_auth_service)):
    user = auth.register_user(payload)
    return UserResponse(id=user.id, email=user.email, createdAt=user.created_at)


@router.post(
    "/login",
    response_model=LoginStepResponse | TokenPairResponse,
    response_model_exclude_none=True,
    responses={401: {"description": "Invalid credentials"}, 423: {"description": "Account locked"}},
)
def login(
    payload: LoginRequest,
    response: Response,
    device: str | None = Cookie(default=None, alias=DEVICE_COOKIE_NAME, include_in_schema=False),
    auth: AuthService = Depends(get_auth_service),
):
    """Step 1. With 2FA enabled returns `otp_required` and e-mails a one-time code.

    The `studymate_device` cookie (set after a full sign-in) marks a trusted device: its failed
    attempts are counted separately, and a lock caused from unknown devices does not apply to it.
    """
    return _apply_device_cookie(auth.login_user(payload, device_token=device), response)


@router.post(
    "/login/verify",
    response_model=LoginStepResponse,
    response_model_exclude_none=True,
    responses={401: {"description": "Invalid or expired code"}, 423: {"description": "Account locked"}},
)
def verify_login(
    payload: VerifyLoginRequest,
    response: Response,
    device: str | None = Cookie(default=None, alias=DEVICE_COOKIE_NAME, include_in_schema=False),
    auth: AuthService = Depends(get_auth_service),
):
    """Step 2. Exchanges the e-mailed code for tokens (or a planned password change ticket).

    On success sets the HttpOnly `studymate_device` cookie that makes this device trusted.
    """
    return _apply_device_cookie(
        auth.verify_login_code(payload.challengeId, payload.code, device_token=device), response
    )


@router.post("/password/expired", response_model=StatusResponse)
def change_expired_password(payload: ExpiredPasswordChangeRequest, auth: AuthService = Depends(get_auth_service)):
    return auth.change_expired_password(payload.passwordChangeToken, payload.newPassword)


@router.post("/password/change", response_model=StatusResponse)
def change_password(
    payload: PasswordChangeRequest,
    current_user: User = Depends(get_current_user),
    auth: AuthService = Depends(get_auth_service),
):
    return auth.change_password(current_user, payload.currentPassword, payload.newPassword)


@router.post("/recovery/request", response_model=StatusResponse, status_code=status.HTTP_202_ACCEPTED)
def request_recovery(payload: RecoveryRequest, auth: AuthService = Depends(get_auth_service)):
    return auth.request_recovery(str(payload.email))


@router.post("/recovery/confirm", response_model=StatusResponse)
def confirm_recovery(payload: RecoveryConfirmRequest, auth: AuthService = Depends(get_auth_service)):
    return auth.confirm_recovery(str(payload.email), payload.code, payload.newPassword)


@router.get("/policy", response_model=AuthPolicyResponse)
def policy():
    return AuthPolicyResponse(
        twoFactorEnabled=settings.auth_two_factor_enabled,
        secondFactorChannel="email",
        maxFailedLoginAttempts=settings.auth_max_failed_login_attempts,
        otpMaxAttempts=settings.auth_otp_max_attempts,
        otpTtlSeconds=settings.auth_otp_ttl_seconds,
        recoveryTtlSeconds=settings.auth_recovery_ttl_seconds,
        passwordMaxAgeDays=settings.auth_password_max_age_days,
        deviceTrustDays=settings.auth_device_trust_days,
    )


@router.post("/refresh", response_model=TokenPairResponse)
def refresh(payload: RefreshRequest, auth: AuthService = Depends(get_auth_service)):
    return auth.refresh_access_token(payload.refreshToken)


@router.post("/logout")
def logout(payload: RefreshRequest, auth: AuthService = Depends(get_auth_service)):
    auth.logout_by_refresh_token(payload.refreshToken)
    return {"status": "ok"}


@router.get("/me", response_model=UserResponse)
def me(current_user: User = Depends(get_current_user)):
    return UserResponse(id=str(current_user.id), email=str(current_user.email), createdAt=current_user.created_at)
