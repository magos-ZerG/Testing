from datetime import datetime
from typing import Literal

from pydantic import BaseModel, EmailStr, Field


class RegisterRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=8, max_length=128)


class LoginRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=4, max_length=128)


class RefreshRequest(BaseModel):
    refreshToken: str


class TokenPairResponse(BaseModel):
    accessToken: str
    refreshToken: str
    tokenType: str = "bearer"


class UserResponse(BaseModel):
    id: str
    email: EmailStr
    createdAt: datetime


# --- LR5 ------------------------------------------------------------------------------
class VerifyLoginRequest(BaseModel):
    challengeId: str = Field(min_length=1, max_length=64)
    code: str = Field(min_length=1, max_length=16)


class LoginStepResponse(BaseModel):
    """Result of a login step.

    status=otp_required             -> challengeId + expiresIn, code is sent by e-mail
    status=password_change_required -> passwordChangeToken + expiresIn (planned rotation)
    status=authenticated            -> accessToken + refreshToken
    """

    status: Literal["otp_required", "password_change_required", "authenticated"]
    channel: str | None = None
    challengeId: str | None = None
    passwordChangeToken: str | None = None
    expiresIn: int | None = None
    accessToken: str | None = None
    refreshToken: str | None = None
    tokenType: str | None = None


class ExpiredPasswordChangeRequest(BaseModel):
    passwordChangeToken: str = Field(min_length=1, max_length=256)
    newPassword: str = Field(min_length=8, max_length=128)


class PasswordChangeRequest(BaseModel):
    currentPassword: str = Field(min_length=1, max_length=128)
    newPassword: str = Field(min_length=8, max_length=128)


class RecoveryRequest(BaseModel):
    email: EmailStr


class RecoveryConfirmRequest(BaseModel):
    email: EmailStr
    code: str = Field(min_length=1, max_length=16)
    newPassword: str = Field(min_length=8, max_length=128)


class StatusResponse(BaseModel):
    status: str


class AuthPolicyResponse(BaseModel):
    twoFactorEnabled: bool
    secondFactorChannel: str
    maxFailedLoginAttempts: int
    otpMaxAttempts: int
    otpTtlSeconds: int
    recoveryTtlSeconds: int
    passwordMaxAgeDays: int
    deviceTrustDays: int
    passwordMinLength: int = 8


class TechnicalUserCreateRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=8, max_length=128)


class PasswordAgeRequest(BaseModel):
    days: int = Field(ge=0, le=3650)


class TechnicalUserResponse(BaseModel):
    id: str
    email: EmailStr
    isTechnical: bool
    locked: bool
    failedLoginAttempts: int
    passwordChangedAt: datetime
    createdAt: datetime
    trustedDevices: int = 0


class TelegramBindRequest(BaseModel):
    chatId: int
