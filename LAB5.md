# ТИОПО — лабораторная работа № 5 — BDD E2E-тесты аутентификации StudyMate

Объект тестирования — серверная часть StudyMate из ЛР № 2 и № 4 (FastAPI + SQLAlchemy + PostgreSQL 17).
BDD-фреймворк — **behave** (Python); сценарии написаны на Gherkin на русском языке (`# language: ru`).

В исходном проекте была только одношаговая аутентификация (`/login` → токены). Двухфакторной
аутентификации, ограничения попыток, блокировки, восстановления и плановой смены пароля не было,
поэтому по пункту 2 задания они реализованы **по BDD**: сначала написаны `.feature`-сценарии
(`lab5/features/*.feature`), по ним — шаги, затем серверный код, пока все сценарии не прошли.

## Быстрый старт

```bash
make lab5                # все сценарии: стенд поднимается, тесты, отчёт, стенд удаляется
make lab5-2fa            # только @2fa        (также lab5-lockout, lab5-recovery, lab5-rotation, lab5-otp-ttl)
make lab5-report-open    # Allure-отчёт по http://127.0.0.1:8765 (без sudo)
```

Нужны только Docker и Docker Compose ≥ 2.23 (секреты из переменных окружения). Если Docker требует root — `sudo make lab5`.

## Ручная проверка

```bash
make lab5-demo-up      # Swagger UI: http://127.0.0.1:8000/docs, почта: http://127.0.0.1:8025
make lab5-demo-down    # остановить и стереть все данные
```

Стенд с той же политикой, что в тестах (2FA, блокировка после 5 ошибок, срок пароля 90 дней). Секреты генерируются на время работы стенда и не выводятся.
Порты меняются переменными `LAB5_API_PORT` / `LAB5_MAIL_UI_PORT`.

## Карта требований

| Требование | Как выполнено | Где проверяется |
|---|---|---|
| E2E с полной проверкой аутентификации, BDD-фреймворк | behave, 5 feature-файлов, 24 сценария, 209 шагов. Тесты ходят по реальному HTTP в API, API пишет в PostgreSQL и отправляет письма по SMTP | `lab5/features/` |
| Плановая смена пароля | Политика `AUTH_PASSWORD_MAX_AGE_DAYS=90`. После истечения срока вход (пароль + код) возвращает `password_change_required` и одноразовый тикет вместо токенов; новый пароль задаётся через `/password/expired`; все прежние сессии отзываются, приходит письмо. Плюс добровольная смена в профиле | `password_rotation.feature` |
| 1. Двухфакторная аутентификация (email) | Шаг 1 — пароль → `otp_required` + `challengeId`, 6-значный код уходит на почту. Шаг 2 — `/login/verify` с кодом → токены. Код одноразовый, живёт ограниченное время (300 с), хранится в БД только как HMAC. Истечение срока проверяется в реальном времени на втором экземпляре API с TTL 5 с. Письма перехватывает Mailpit, тест читает код через его REST API | `two_factor_auth.feature`, `otp_expiry.feature` |
| 2. Ограниченное количество попыток ввода | 5 неудачных попыток подряд (неверный пароль **или** неверный код 2FA) → блокировка (`423 Account locked`), отзыв всех refresh-токенов, письмо о блокировке. Отдельно: 3 неверных ввода одного кода аннулируют этот код. Успешный вход сбрасывает счётчик | `login_attempts_limit.feature`, `two_factor_auth.feature` |
| 3. Восстановление после блокировки | `/recovery/request` → код на почту (ответ одинаковый для существующих и несуществующих адресов). `/recovery/confirm` с кодом и **новым** паролем снимает блокировку и отзывает сессии. Неверный код блокировку не снимает, 3 ошибки аннулируют код | `account_recovery.feature` |
| 4. Технический пользователь: создание перед тестом и удаление после | Хук `before_scenario` + шаг «заведён технический пользователь»: служебный API `POST /api/v1/admin/technical-users` создаёт пользователя с уникальным email и случайным паролем, проверяется его наличие и флаг `isTechnical`. Хук `after_scenario` **всегда** (в том числе после падения) удаляет пользователя вместе с данными, проверяет `GET → 404` и чистит его почтовый ящик. `after_all` подчищает остатки | `lab5/features/environment.py` |
| 5. Интеграция в CI/CD без хранения паролей в явном виде | Джоб `lab5-bdd-auth` в `.gitlab-ci.yml`. Секреты берутся из замаскированных CI/CD-переменных GitLab, локально — из keyring ОС, иначе генерируются на один прогон. В контейнеры передаются как Docker secrets (`/run/secrets/*`). Пароль технического пользователя нигде не хранится. После прогона отчёты проверяются на утечку секретов | см. раздел «Секреты» |

## Новое API (сервер)

| Метод | Назначение | Ответы |
|---|---|---|
| `POST /api/v1/auth/login` | шаг 1: email + пароль | `200 {status: otp_required, challengeId, channel: email, expiresIn}`; `401 Invalid credentials`; `423 Account locked` |
| `POST /api/v1/auth/login/verify` | шаг 2: `challengeId` + `code` | `200 {status: authenticated, accessToken, refreshToken}` или `200 {status: password_change_required, passwordChangeToken}`; `401 Invalid verification code` / `Verification code expired`; `423` |
| `POST /api/v1/auth/password/expired` | плановая смена: тикет + новый пароль | `200 {status: password_changed}`; `400 New password must differ…`; `401` |
| `POST /api/v1/auth/password/change` | смена в профиле (Bearer) | `200`; `401 Invalid current password`; `400` |
| `POST /api/v1/auth/recovery/request` | код восстановления на почту | всегда `202 {status: accepted}` |
| `POST /api/v1/auth/recovery/confirm` | email + код + новый пароль → разблокировка | `200 {status: recovered}`; `400 Invalid or expired recovery code` |
| `GET /api/v1/auth/policy` | действующая политика (тесты сверяют её с таблицей в `Предыстории`) | `200` |
| `POST/GET/DELETE /api/v1/admin/technical-users[/{id}]`, `POST …/{id}/password-age` | служебный API для технических пользователей, заголовок `X-Admin-Token` | без настроенного `ADMIN_API_TOKEN` API отвечает 404; работает **только** с пользователями `is_technical=true` |

Кроме того: заблокированному пользователю отказывают и по ранее выданным access/refresh-токенам (`423`/`401`).
Для неизвестного email выполняется bcrypt-проверка с фиктивным хешем, чтобы время ответа не выдавало, есть ли такой пользователь.

Изменения БД — миграция `server/migrations/versions/20261130_0003_auth_hardening.py`: в `users` добавлены `failed_login_attempts`,
`locked_at`, `password_changed_at`, `is_technical`; новая таблица `auth_challenges` (коды 2FA, коды восстановления, тикеты смены пароля).
Счётчик попыток увеличивается атомарно одним `UPDATE … RETURNING`, поэтому параллельный перебор не обходит лимит.
Реализация есть и для MongoDB-бэкенда.

Настройки (`server/app/core/config.py`, переменные окружения):
`AUTH_TWO_FACTOR_ENABLED`, `AUTH_MAX_FAILED_LOGIN_ATTEMPTS`, `AUTH_OTP_TTL_SECONDS`, `AUTH_OTP_MAX_ATTEMPTS`,
`AUTH_RECOVERY_TTL_SECONDS`, `AUTH_PASSWORD_MAX_AGE_DAYS`, `ADMIN_API_TOKEN`, `SMTP_HOST/PORT/USERNAME/PASSWORD/STARTTLS`, `MAIL_FROM`.

## Сценарии

```
two_factor_auth.feature        Двухфакторная аутентификация по email           5 сценариев
login_attempts_limit.feature   Ограничение количества попыток входа            5 сценариев
account_recovery.feature       Восстановление доступа после блокировки         5 сценариев
password_rotation.feature      Плановая смена пароля                           6 сценариев
otp_expiry.feature             Срок действия кода второго фактора              3 сценария
```

Пример (`account_recovery.feature`):

```gherkin
  Предыстория:
    Дано сервис StudyMate доступен
    И действует политика безопасности:
      | параметр                             | значение |
      | неверных попыток входа до блокировки | 5        |
      | попыток ввода кода                   | 3        |
    И заведён технический пользователь
    И учётная запись технического пользователя заблокирована после превышения лимита попыток

  Сценарий: Разблокировка по коду из письма с установкой нового пароля
    Когда технический пользователь запрашивает восстановление доступа
    Тогда на почту технического пользователя приходит письмо "Восстановление доступа к StudyMate" с 6-значным кодом
    Когда технический пользователь подтверждает восстановление кодом из письма и новым паролем
    Тогда доступ восстановлен
    И на почту технического пользователя приходит письмо "Доступ к StudyMate восстановлен"
    И учётная запись технического пользователя не заблокирована
    И вход со старым паролем отклонён со статусом 401
    Когда технический пользователь входит в систему с паролем и кодом из письма
    Тогда вход выполнен и выданы токены доступа
```

Тесты принимают только **новые** письма: перед каждым действием запоминается снимок почтового ящика, поэтому старый код не может случайно подойти.
Неверный код строится из настоящего (`код + 1`), значит он гарантированно неверный.

## Стенд

`lab5/docker-compose.e2e.yml` — отдельный compose-проект на каждый прогон (`studymate_lab5_<CI_JOB_ID|время>`):

* `postgres` — PostgreSQL 17, данные в tmpfs, пароль из `POSTGRES_PASSWORD_FILE`;
* `mailpit` — SMTP-ловушка с REST API, канал второго фактора;
* `api` — тот же `server/Dockerfile`, политика ЛР5 включена;
* `api-short-otp` — тот же образ на той же БД и почте, но срок действия кода 5 с (`LAB5_SHORT_OTP_TTL`): так истечение срока кода проверяется в реальном времени и не замедляет остальные сценарии. Миграции на нём отключены, чтобы не было гонки с `api`;
* `bdd` — раннер behave (`lab5/Dockerfile.bdd-runner`), сценарии копируются в образ;
* `report` — генерация Allure HTML (образ из ЛР2).

`lab5/scripts/run-lab5.sh` поднимает стенд, запускает behave (pretty + JUnit + Allure), сохраняет лог API,
**всегда** удаляет стенд (`down --volumes`), собирает Allure-отчёт и проверяет отчёты на утечку секретов.

Отчёты: `lab5/reports/junit/*.xml` (JUnit для GitLab), `allure-results/`, `allure-report/`, `behave.log`, `api.log`.

## Секреты

В репозитории нет ни одного пароля или токена ЛР5. Используемые секреты:

| Секрет | Кто использует |
|---|---|
| `admin_api_token` | API (проверка `X-Admin-Token`) и тест (создание/удаление технического пользователя) |
| `jwt_secret` | API: подпись JWT и HMAC одноразовых кодов |
| `db_password` | PostgreSQL и API (в составе `database_url`) |
| пароль технического пользователя | генерируется заново для каждого сценария (`secrets`), живёт только в памяти теста до удаления пользователя |

Источники (`run-lab5.sh`, затем `lab5/support/secrets_provider.py`), по приоритету:

1. **GitLab CI/CD variables** (вариант 5a): `LAB5_ADMIN_API_TOKEN`, `LAB5_JWT_SECRET`, `LAB5_DB_PASSWORD` —
   *Settings → CI/CD → Variables*, видимость **Masked and hidden**, флаг **Protected**. В `.gitlab-ci.yml` в комментарии есть
   вариант с HashiCorp Vault через ключевое слово `secrets:` (вариант 5c, GitLab Premium).
2. **OS keyring** (вариант 5b, библиотека `keyring`) для локальных прогонов:
   `make lab5-secrets-init` генерирует значения и сохраняет их в Secret Service / KWallet / Keychain,
   `make lab5-secrets-status` показывает, что хранится (без значений). Нужно `pip install --user keyring`.
3. Если ни того ни другого нет — значение **генерируется на один прогон** и нигде не сохраняется. Стенд одноразовый, так что это безопасно.

Как секреты попадают в контейнеры: через Docker secrets (`secrets: …: environment: LAB5_…` в compose). Они монтируются файлами
в `/run/secrets/<имя>`, а `pydantic-settings` читает их оттуда (`Settings(_secrets_dir=…)`). Поэтому их не видно в `docker inspect`
и в окружении процессов.

Дополнительные меры:
* скрипт печатает только **источник** каждого секрета, а не значение;
* `Redactor` в тестах заменяет на `***` известные пароли, токены и коды, а также значения полей `accessToken`, `refreshToken`, `passwordChangeToken`, `code`, `password…` и любые JWT в сообщениях об ошибках, даже если значение тесту заранее не известно;
* сервер не пишет коды и пароли в лог;
* после прогона `run-lab5.sh` ищет значения секретов во всех отчётах (`api.log`, `behave.log`, JUnit, Allure) и **роняет джоб**,
  если что-то нашлось; дополнительно ищется любой JWT в `behave.log`, `api.log`, JUnit и Allure-результатах: `Secret leak check: OK (no secret values in reports)`;
* служебный API работает только с пользователями `is_technical`, так что утечка admin-токена не позволит удалить или изменить реальных пользователей.

## CI/CD

Джоб `lab5-bdd-auth` (`.gitlab-ci.yml`) работает на Docker-раннере с `docker:27-dind`, как джоб ЛР2. Он запускает
`bash lab5/scripts/run-lab5.sh` и публикует `lab5/reports/` как artifacts, а `lab5/reports/junit/*.xml` — как JUnit-отчёт
(результаты видны на вкладке *Tests* пайплайна).

## Совместимость с ЛР2/ЛР4 и мобильным клиентом

По умолчанию сервер теперь защищён (2FA, блокировка, срок действия пароля включены). Стенды, которые проверяют старый
одношаговый контракт входа, отключают это явно:

* `lab2/docker-compose.test.yml` — тесты ЛР2; после изменений проверено: integration 9/9 и E2E 3/3 проходят;
* `lab4/docker-compose.sut.yml` — k6 из ЛР4 намеренно шлёт неверные пароли и иначе блокировал бы виртуальных пользователей;
* `server/docker-compose.yml` — локальный стенд для мобильного приложения: оно пока умеет только одношаговый вход.

При `AUTH_TWO_FACTOR_ENABLED=false` ответ `/login` в точности такой же, как до ЛР5.

## Проверка, что тесты ловят ошибки (мутационная проверка)

В сервер временно вносились две ошибки: код 2FA не помечается использованным, восстановление не снимает блокировку.
Упали ровно соответствующие сценарии: «Код из письма одноразовый», «Разблокировка по коду из письма…»,
«После исчерпания попыток нужен новый код восстановления» (18 прошли, 3 упали). Отдельно убиралась проверка срока действия кода — упали оба сценария `otp_expiry.feature` об истёкшем коде. После отката — всё зелёное.

## Результат прогона

```
5 features passed, 0 failed, 0 skipped
24 scenarios passed, 0 failed, 0 skipped
209 steps passed, 0 failed, 0 skipped
Secret leak check: OK (no secret values in reports)
LR5 BDD E2E PASSED.
```

## Файлы ЛР5

| Файл | Назначение |
|---|---|
| `lab5/features/*.feature` | BDD-сценарии (Gherkin, ru) |
| `lab5/features/steps/auth_steps.py` | реализация шагов |
| `lab5/features/environment.py` | хуки: проверка стенда, создание/удаление технического пользователя |
| `lab5/support/` | HTTP-клиенты API, клиент Mailpit, источник секретов, состояние сценария |
| `lab5/docker-compose.e2e.yml`, `lab5/Dockerfile.bdd-runner`, `lab5/behave.ini`, `lab5/requirements.txt` | стенд и раннер |
| `lab5/scripts/run-lab5.sh` | оркестрация прогона, секреты, отчёты, проверка утечек |
| `lab5/scripts/lab5_secrets.py` | секреты в keyring ОС |
| `server/app/services/auth_service.py` | 2FA, лимит попыток, блокировка, восстановление, смена пароля |
| `server/app/services/admin_service.py`, `server/app/api/routes/admin.py` | служебный API технических пользователей |
| `server/app/services/mail_service.py` | отправка писем по SMTP |
| `server/app/api/routes/auth.py`, `server/app/schemas/auth.py` | новые эндпоинты и схемы |
| `server/app/models/user.py`, `server/app/repositories/**/user_repository.py`, миграция `0003` | данные |
