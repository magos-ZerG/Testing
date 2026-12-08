"""Step definitions for the LR5 authentication features (behave, Russian Gherkin)."""
from __future__ import annotations

import os
import re
import secrets
import time
import uuid

from behave import given, then, when

from support.api import DEVICE_COOKIE, StudyMateApi
from support.model import new_technical_user
from support.secrets_provider import generate_password

SUBJECT_LOGIN = "Код входа в StudyMate"
SUBJECT_LOCKED = "Учётная запись StudyMate заблокирована"
SUBJECT_RECOVERY = "Восстановление доступа к StudyMate"
SUBJECT_RECOVERED = "Доступ к StudyMate восстановлен"
SUBJECT_CHANGED = "Пароль StudyMate изменён"

POLICY_FIELDS = {
    "двухфакторная аутентификация": "twoFactorEnabled",
    "неверных попыток входа до блокировки": "maxFailedLoginAttempts",
    "попыток ввода кода": "otpMaxAttempts",
    "срок действия кода, секунд": "otpTtlSeconds",
    "срок действия пароля, дней": "passwordMaxAgeDays",
    "срок доверия устройства, дней": "deviceTrustDays",
}
NEW_DEVICE = None  # a request without a device cookie comes from an unknown device
FLAG_VALUES = {"включена": True, "выключена": False}


# ----------------------------------------------------------------------------- helpers
def describe(context, response) -> str:
    text = f"{response.request.method} {response.request.path_url} -> {response.status_code} {response.text[:400]}"
    return context.redact(text)


def expect(context, response, status: int):
    assert response.status_code == status, f"Expected {status}: {describe(context, response)}"
    return response.json() if response.content else None


def snapshot_mail(context, *subjects: str) -> None:
    """Remembers which e-mails already exist, so later steps only accept NEW messages."""
    known = context.mail.ids(context.tech.email)
    for subject in subjects:
        context.mail_marks[subject] = known
        context.codes.pop(subject, None)


def code_from_mail(context, subject: str) -> str:
    if subject not in context.codes:
        mail = context.mail.wait_new(context.tech.email, subject, context.mail_marks.get(subject, set()))
        context.codes[subject] = mail.code()
        context.redact.add(context.codes[subject])
    return context.codes[subject]


def wrong_code(real_code: str) -> str:
    return f"{(int(real_code) + 1) % 1_000_000:06d}"


def password_login(context, password: str):
    snapshot_mail(context, SUBJECT_LOGIN, SUBJECT_LOCKED)
    response = context.api.post(
        "/api/v1/auth/login", {"email": context.tech.email, "password": password}, device=context.device
    )
    context.response = response
    context.login_step = response.json() if response.status_code == 200 else None
    context.challenge_id = (context.login_step or {}).get("challengeId")
    return response


def verify_code(context, code: str):
    assert getattr(context, "challenge_id", None), "No login challenge was issued"
    response = context.api.post(
        "/api/v1/auth/login/verify", {"challengeId": context.challenge_id, "code": code}, device=context.device
    )
    context.response = response
    context.issued_device = issued_device_cookie(response)
    if context.issued_device:
        context.redact.add(context.issued_device)
    return response


def issued_device_cookie(response) -> str | None:
    match = re.search(rf"{DEVICE_COOKIE}=([^;\s]+)", response.headers.get("set-cookie", ""))
    return match.group(1) if match else None


def on_device(context, device: str | None, action):
    """Runs a step action as a request from the given device cookie (None = unknown device)."""
    previous, context.device = context.device, device
    try:
        return action()
    finally:
        context.device = previous


def known_device(context, name: str) -> str:
    assert name in context.devices, f"Device '{name}' has not signed in in this scenario"
    return context.devices[name]


def sign_in_on_device(context, name: str) -> dict:
    """Full sign-in from a named device; remembers the cookie the server issued to it."""
    body = on_device(context, context.devices.get(name), lambda: full_login(context))
    assert body["status"] == "authenticated", body
    assert context.issued_device, "No device cookie issued after a full sign-in"
    context.devices[name] = context.issued_device
    return body


def wrong_passwords(context, times: int, device: str | None) -> None:
    marks_before = context.mail.ids(context.tech.email)
    on_device(context, device, lambda: repeat(context, times, lambda: password_login(context, generate_password())))
    context.mail_marks[SUBJECT_LOCKED] = marks_before


def full_login(context):
    expect(context, password_login(context, context.tech.password), 200)
    assert context.login_step["status"] == "otp_required", context.login_step
    code = code_from_mail(context, SUBJECT_LOGIN)
    response = verify_code(context, code)
    context.used_code = code
    body = expect(context, response, 200)
    context.login_step = body
    if body.get("passwordChangeToken"):
        context.redact.add(body["passwordChangeToken"])
    return body


def store_tokens(context, body: dict) -> None:
    context.tech.access_token = body["accessToken"]
    context.tech.refresh_token = body["refreshToken"]
    context.redact.add(body["accessToken"], body["refreshToken"])


def repeat(context, times: int, action) -> None:
    context.responses = [action() for _ in range(times)]
    context.response = context.responses[-1]


def commit_pending_password(context) -> None:
    assert context.pending_password, "No password change was attempted"
    context.tech.old_password, context.tech.password = context.tech.password, context.pending_password
    context.pending_password = None


def admin_state(context) -> dict:
    return expect(context, context.admin.get(context.tech.id), 200)


# ----------------------------------------------------------------------------- Дано
@given("сервис StudyMate доступен")
def step_service_up(context):
    assert context.api.get("/health").json() == {"status": "ok"}
    context.mail.ping()


@given("сервис StudyMate с коротким сроком действия кода доступен")
def step_short_otp_service_up(context):
    url = os.environ.get("LAB5_API_SHORT_OTP_URL", "http://api-short-otp:8000")
    context.api = StudyMateApi(url, context.run_id)  # scenario-level: restored after the scenario
    context.api.http.headers["traceparent"] = context.traceparent  # same scenario trace
    step_service_up(context)


@given("действует политика безопасности:")
def step_policy(context):
    policy = expect(context, context.api.get("/api/v1/auth/policy"), 200)
    for row in context.table:
        name, raw = row["параметр"].strip(), row["значение"].strip()
        key = POLICY_FIELDS[name]
        expected = FLAG_VALUES[raw] if raw in FLAG_VALUES else int(raw)
        assert policy[key] == expected, f"Policy {key}: server={policy[key]!r}, feature={expected!r}"
    context.policy = policy


@given("заведён технический пользователь")
def step_technical_user(context):
    tech = new_technical_user(context)
    body = expect(context, context.admin.create(tech.email, tech.password), 201)
    tech.id = body["id"]
    context.created_users.append(tech.id)  # registered for cleanup before any further check
    context.tech = tech
    state = admin_state(context)
    assert state["isTechnical"] is True and state["email"] == tech.email
    assert state["locked"] is False and state["failedLoginAttempts"] == 0
    if not hasattr(context, "policy"):
        context.policy = context.api.get("/api/v1/auth/policy").json()


@given("у технического пользователя есть активная сессия")
def step_active_session(context):
    body = full_login(context)
    assert body["status"] == "authenticated", body
    store_tokens(context, body)
    context.tech.session_access_token = body["accessToken"]
    context.tech.session_refresh_token = body["refreshToken"]


@given("пароль технического пользователя установлен {days:d} дней назад")
@given("пароль технического пользователя установлен {days:d} день назад")
@given("пароль технического пользователя установлен {days:d} дня назад")
def step_password_age(context, days):
    expect(context, context.admin.set_password_age(context.tech.id, days), 200)


@given("учётная запись технического пользователя заблокирована после превышения лимита попыток")
def step_locked_by_attempts(context):
    limit = context.policy["maxFailedLoginAttempts"]
    repeat(context, limit, lambda: password_login(context, generate_password()))
    assert [r.status_code for r in context.responses] == [401] * (limit - 1) + [423]
    assert admin_state(context)["locked"] is True


# ----------------------------------------------------------------------------- Когда: вход
@when("технический пользователь вводит свой email и пароль")
def step_password(context):
    password_login(context, context.tech.password)


@when("технический пользователь вводит код из письма")
def step_enter_code(context):
    context.used_code = code_from_mail(context, SUBJECT_LOGIN)
    verify_code(context, context.used_code)


@when("технический пользователь вводит неверный код")
def step_wrong_code(context):
    verify_code(context, wrong_code(code_from_mail(context, SUBJECT_LOGIN)))


@when("технический пользователь {times:d} раза вводит неверный код")
@when("технический пользователь {times:d} раз вводит неверный код")
def step_wrong_code_n(context, times):
    bad = wrong_code(code_from_mail(context, SUBJECT_LOGIN))
    repeat(context, times, lambda: verify_code(context, bad))


@when("технический пользователь {times:d} раза вводит неверный пароль")
@when("технический пользователь {times:d} раз вводит неверный пароль")
def step_wrong_password_n(context, times):
    wrong_passwords(context, times, NEW_DEVICE)


@when("технический пользователь входит в систему с паролем и кодом из письма")
def step_full_login(context):
    full_login(context)


@when("технический пользователь повторно отправляет тот же код")
def step_reuse_code(context):
    verify_code(context, context.used_code)


@when("проходит {seconds:d} секунд")
@when("проходит {seconds:d} секунды")
@when("проходит {seconds:d} секунда")
def step_wait(context, seconds):
    time.sleep(seconds)


@when("технический пользователь запрашивает профиль без токена доступа")
def step_me_without_token(context):
    context.response = context.api.get("/api/v1/auth/me")


@when("технический пользователь выходит из системы")
def step_logout(context):
    expect(context, context.api.post("/api/v1/auth/logout", {"refreshToken": context.tech.refresh_token}), 200)


# ----------------------------------------------------------------------------- Когда: восстановление
@when("технический пользователь запрашивает восстановление доступа")
def step_request_recovery(context):
    snapshot_mail(context, SUBJECT_RECOVERY)
    context.response = context.api.post("/api/v1/auth/recovery/request", {"email": context.tech.email})
    expect(context, context.response, 202)


def confirm_recovery(context, code: str, new_password: str):
    snapshot_mail(context, SUBJECT_RECOVERED)
    context.pending_password = new_password
    context.redact.add(new_password)
    context.response = context.api.post(
        "/api/v1/auth/recovery/confirm",
        {"email": context.tech.email, "code": code, "newPassword": new_password},
    )
    return context.response


@when("технический пользователь подтверждает восстановление кодом из письма и новым паролем")
def step_confirm_recovery(context):
    confirm_recovery(context, code_from_mail(context, SUBJECT_RECOVERY), generate_password())


@when("технический пользователь подтверждает восстановление кодом из письма и прежним паролем")
def step_confirm_recovery_same(context):
    confirm_recovery(context, code_from_mail(context, SUBJECT_RECOVERY), context.tech.password)


@when("технический пользователь подтверждает восстановление неверным кодом")
def step_confirm_recovery_wrong(context):
    confirm_recovery(context, wrong_code(code_from_mail(context, SUBJECT_RECOVERY)), generate_password())


@when("технический пользователь {times:d} раза подтверждает восстановление неверным кодом")
@when("технический пользователь {times:d} раз подтверждает восстановление неверным кодом")
def step_confirm_recovery_wrong_n(context, times):
    bad = wrong_code(code_from_mail(context, SUBJECT_RECOVERY))
    repeat(context, times, lambda: confirm_recovery(context, bad, generate_password()))
    assert all(r.status_code == 400 for r in context.responses), [r.status_code for r in context.responses]


@when("восстановление доступа запрашивается для адреса, которого нет в системе")
def step_recovery_unknown(context):
    context.ghost_email = f"ghost-{uuid.uuid4().hex}@example.com"
    context.reference_response = context.api.post("/api/v1/auth/recovery/request", {"email": context.tech.email})
    context.response = context.api.post("/api/v1/auth/recovery/request", {"email": context.ghost_email})


# ----------------------------------------------------------------------------- Когда: смена пароля
def change_expired(context, new_password: str):
    snapshot_mail(context, SUBJECT_CHANGED)
    context.pending_password = new_password
    context.redact.add(new_password)
    context.response = context.api.post(
        "/api/v1/auth/password/expired",
        {"passwordChangeToken": context.login_step["passwordChangeToken"], "newPassword": new_password},
    )


@when("технический пользователь устанавливает новый пароль")
def step_set_new_password(context):
    change_expired(context, generate_password())


@when("технический пользователь пытается установить текущий пароль в качестве нового")
def step_set_same_password(context):
    change_expired(context, context.tech.password)


def change_in_profile(context, current: str):
    snapshot_mail(context, SUBJECT_CHANGED)
    context.pending_password = generate_password()
    context.redact.add(context.pending_password)
    context.response = context.api.post(
        "/api/v1/auth/password/change",
        {"currentPassword": current, "newPassword": context.pending_password},
        token=context.tech.session_access_token,
    )


@when("технический пользователь меняет пароль в профиле, указав текущий пароль")
def step_change_in_profile(context):
    change_in_profile(context, context.tech.password)


@when("технический пользователь меняет пароль в профиле, указав неверный текущий пароль")
def step_change_in_profile_wrong(context):
    change_in_profile(context, generate_password())


# ----------------------------------------------------------------------------- Тогда
@then("сервер требует подтверждение вторым фактором")
def step_otp_required(context):
    body = expect(context, context.response, 200)
    assert body["status"] == "otp_required" and body["channel"] == "email", body
    assert body["challengeId"] and body["expiresIn"] == context.policy["otpTtlSeconds"]


@then("токены доступа ещё не выданы")
def step_no_tokens(context):
    assert context.login_step is not None
    assert "accessToken" not in context.login_step and "refreshToken" not in context.login_step, context.login_step
    # The last response (e.g. a rejected code) must not contain tokens either.
    last = context.response.text if context.response is not None else ""
    assert "accessToken" not in last and "refreshToken" not in last, describe(context, context.response)


@then('на почту технического пользователя приходит письмо "{subject}" с 6-значным кодом')
def step_mail_with_code(context, subject):
    code = code_from_mail(context, subject)
    assert len(code) == 6 and code.isdigit()


@then('на почту технического пользователя приходит письмо "{subject}"')
def step_mail(context, subject):
    mail = context.mail.wait_new(context.tech.email, subject, context.mail_marks.get(subject, set()))
    assert context.tech.email in mail.to
    assert context.tech.password not in mail.text, "Password must never be sent by e-mail"


@then("вход выполнен и выданы токены доступа")
def step_authenticated(context):
    body = expect(context, context.response, 200)
    assert body["status"] == "authenticated", body
    assert body["accessToken"] and body["refreshToken"] and body["tokenType"] == "bearer"
    store_tokens(context, body)


@then("профиль, полученный по access-токену, принадлежит техническому пользователю")
def step_me(context):
    me = expect(context, context.api.get("/api/v1/auth/me", token=context.tech.access_token), 200)
    assert me["id"] == context.tech.id and me["email"] == context.tech.email


@then("refresh-токен позволяет продлить сессию")
def step_refresh(context):
    body = expect(context, context.api.post("/api/v1/auth/refresh", {"refreshToken": context.tech.refresh_token}), 200)
    assert body["refreshToken"] != context.tech.refresh_token
    store_tokens(context, body)


@then("последний refresh-токен больше не принимается")
def step_last_refresh_revoked(context):
    expect(context, context.api.post("/api/v1/auth/refresh", {"refreshToken": context.tech.refresh_token}), 401)


@then("ранее выданный refresh-токен больше не принимается")
def step_session_refresh_revoked(context):
    response = context.api.post("/api/v1/auth/refresh", {"refreshToken": context.tech.session_refresh_token})
    expect(context, response, 401)


@then("запрос профиля по ранее выданному access-токену отклонён со статусом {status:d}")
def step_session_access(context, status):
    expect(context, context.api.get("/api/v1/auth/me", token=context.tech.session_access_token), status)


@then('сервер отвечает статусом {status:d} с сообщением "{message}"')
def step_status_message(context, status, message):
    body = expect(context, context.response, status)
    assert body["detail"] == message, describe(context, context.response)


@then("сервер отвечает статусом {status:d}")
def step_status(context, status):
    expect(context, context.response, status)


@then("каждая попытка отклонена со статусом {status:d}")
def step_each_rejected(context, status):
    codes = [r.status_code for r in context.responses]
    assert codes and all(code == status for code in codes), f"Statuses: {codes}"


@then("первые {first:d} попытки отклонены со статусом {status_a:d}, а последняя со статусом {status_b:d}")
def step_first_then_last(context, first, status_a, status_b):
    codes = [r.status_code for r in context.responses]
    assert codes == [status_a] * first + [status_b], f"Statuses: {codes}"


@then("учётная запись технического пользователя заблокирована")
def step_locked(context):
    assert admin_state(context)["locked"] is True


@then("учётная запись технического пользователя не заблокирована")
def step_not_locked(context):
    state = admin_state(context)
    assert state["locked"] is False, state


@then("новый код входа на почту не отправлен")
def step_no_new_code(context):
    context.mail.assert_nothing_new(context.tech.email, context.mail_marks[SUBJECT_LOGIN], SUBJECT_LOGIN)


@then("доступ восстановлен")
def step_recovered(context):
    body = expect(context, context.response, 200)
    assert body == {"status": "recovered"}, body
    commit_pending_password(context)


@then("пароль успешно изменён")
def step_password_changed(context):
    body = expect(context, context.response, 200)
    assert body == {"status": "password_changed"}, body
    commit_pending_password(context)


@then("вход со старым паролем отклонён со статусом {status:d}")
def step_old_password(context, status):
    assert context.tech.old_password, "Password has not been changed in this scenario"
    expect(context, password_login(context, context.tech.old_password), status)


@then("сервер требует плановую смену пароля")
def step_change_required(context):
    body = context.login_step
    assert body["status"] == "password_change_required", body
    assert body["passwordChangeToken"] and body["expiresIn"] > 0


@then("ответ совпадает с ответом для существующего пользователя")
def step_same_response(context):
    reference, ghost = context.reference_response, context.response
    assert (ghost.status_code, ghost.json()) == (reference.status_code, reference.json()), (
        f"{describe(context, ghost)} vs {describe(context, reference)}"
    )


@then("на несуществующий адрес письмо не отправлено")
def step_ghost_no_mail(context):
    context.mail.assert_nothing_new(context.ghost_email, set())



# ----------------------------------------------------------------------------- доверенные устройства
@given('технический пользователь уже входил с устройства "{name}"')
def step_signed_in_on_device(context, name):
    sign_in_on_device(context, name)


@given('у технического пользователя есть активная сессия на устройстве "{name}"')
def step_session_on_device(context, name):
    body = sign_in_on_device(context, name)
    store_tokens(context, body)
    context.tech.session_access_token = body["accessToken"]
    context.tech.session_refresh_token = body["refreshToken"]


@given('другой технический пользователь уже входил с устройства "{name}"')
def step_other_user_device(context, name):
    owner = context.tech
    step_technical_user(context)  # creates and registers the second user, sets it as context.tech
    context.extra_users.append(context.tech)  # deleted in after_scenario like the main user
    try:
        sign_in_on_device(context, name)
    finally:
        context.tech = owner


@when('технический пользователь входит в систему с паролем и кодом из письма с устройства "{name}"')
def step_full_login_on_device(context, name):
    on_device(context, context.devices.get(name), lambda: full_login(context))
    if context.issued_device:
        context.devices[name] = context.issued_device


@when("технический пользователь входит в систему с паролем и кодом из письма с нового устройства")
def step_full_login_new_device(context):
    on_device(context, NEW_DEVICE, lambda: full_login(context))


@when("злоумышленник {times:d} раз вводит неверный пароль технического пользователя с нового устройства")
@when("злоумышленник {times:d} раза вводит неверный пароль технического пользователя с нового устройства")
def step_attacker_new_device(context, times):
    wrong_passwords(context, times, NEW_DEVICE)


@when("злоумышленник {times:d} раз вводит неверный пароль технического пользователя с поддельной cookie устройства")
def step_attacker_forged_cookie(context, times):
    forged = secrets.token_urlsafe(32)
    context.redact.add(forged)
    wrong_passwords(context, times, forged)


@when('злоумышленник {times:d} раз вводит неверный пароль технического пользователя с устройства "{name}"')
def step_attacker_named_device(context, times, name):
    wrong_passwords(context, times, known_device(context, name))


@when('технический пользователь {times:d} раз вводит неверный пароль с устройства "{name}"')
@when('технический пользователь {times:d} раза вводит неверный пароль с устройства "{name}"')
def step_owner_wrong_on_device(context, times, name):
    wrong_passwords(context, times, known_device(context, name))


@when("злоумышленник вводит верный пароль технического пользователя с нового устройства")
def step_attacker_right_password(context):
    on_device(context, NEW_DEVICE, lambda: password_login(context, context.tech.password))


@then("сервер выдал cookie доверенного устройства с флагами HttpOnly, Secure и SameSite=Strict")
def step_device_cookie_flags(context):
    header = context.response.headers.get("set-cookie", "")
    assert context.issued_device, f"No {DEVICE_COOKIE} cookie in the response"
    attributes = {part.strip().split("=", 1)[0].lower(): part.strip() for part in header.split(";")[1:]}
    assert "httponly" in attributes and "secure" in attributes, context.redact(header)
    assert attributes.get("samesite", "").lower() == "samesite=strict", context.redact(header)
    assert attributes.get("path") == "Path=/api/v1/auth", context.redact(header)
    expected_age = context.policy["deviceTrustDays"] * 24 * 3600
    assert attributes.get("max-age") == f"Max-Age={expected_age}", context.redact(header)
    assert len(context.issued_device) >= 40, "Device token is too short to be unguessable"


@then("cookie устройства не попала в тело ответа")
def step_device_cookie_not_in_body(context):
    assert context.issued_device not in context.response.text, "Device token leaked into the JSON body"


@then("у технического пользователя {count:d} доверенное устройство")
@then("у технического пользователя {count:d} доверенных устройств")
@then("у технического пользователя {count:d} доверенных устройства")
def step_trusted_devices(context, count):
    state = admin_state(context)
    assert state["trustedDevices"] == count, state


@then("запрос профиля по ранее выданному access-токену выполнен успешно")
def step_session_access_ok(context):
    me = expect(context, context.api.get("/api/v1/auth/me", token=context.tech.session_access_token), 200)
    assert me["id"] == context.tech.id, me


@then("ранее выданный refresh-токен позволяет продлить сессию")
def step_session_refresh_ok(context):
    response = context.api.post("/api/v1/auth/refresh", {"refreshToken": context.tech.session_refresh_token})
    body = expect(context, response, 200)
    store_tokens(context, body)
