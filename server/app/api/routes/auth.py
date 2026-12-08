from fastapi import APIRouter, Depends, status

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
from app.services.auth_service import AuthService
from app.services.deps import get_auth_service, get_current_user

router = APIRouter(prefix="/api/v1/auth", tags=["auth"], route_class=LoggedRoute)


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
def login(payload: LoginRequest, auth: AuthService = Depends(get_auth_service)):
    """Step 1. With 2FA enabled returns `otp_required` and e-mails a one-time code."""
    return auth.login_user(payload)


@router.post(
    "/login/verify",
    response_model=LoginStepResponse,
    response_model_exclude_none=True,
    responses={401: {"description": "Invalid or expired code"}, 423: {"description": "Account locked"}},
)
def verify_login(payload: VerifyLoginRequest, auth: AuthService = Depends(get_auth_service)):
    """Step 2. Exchanges the e-mailed code for tokens (or a planned password change ticket)."""
    return auth.verify_login_code(payload.challengeId, payload.code)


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
