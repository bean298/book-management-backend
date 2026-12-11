# Password Reset Flow — Flow & Logic Notes

> Architecture and processing flow notes for the password reset feature of the Book Management project.
> **Web-only** flow: request a reset link → open the SPA page → set a new password with a **one-time** token.

---

## 1. Architecture Overview

One-directional pipeline, each layer has one responsibility:

```mermaid
flowchart LR
    FE["Web SPA<br/>Vite + React"] -->|"POST /auth/request-password-reset"| RT["Router<br/>auth_router"]
    RT --> SV["Service<br/>password_reset_service"]
    SV --> RP["Repository<br/>users / password_reset_token / refresh_tokens"]
    RP --> DB[("PostgreSQL<br/>via UnitOfWork")]
    SV -->|"send_reset_link"| MAIL["Mail service"]
    MAIL -->|"{SERVER_URL}/reset-password?token=..."| PAGE["main.py<br/>GET /reset-password"]
    PAGE -->|"302 redirect"| SPA["{FRONTEND_URL}/reset-password?token=..."]
    SPA -->|"POST /auth/reset-password"| RT
```

### Core principles

- `auth_router` exposes **2** endpoints: `request-password-reset` and `reset-password`.
- `password_reset_service` owns all business validation and database updates; it never touches HTTP details.
- The email link contains a **JWT** (`type="reset"`, signed with `JWT_SECRET_KEY`), but the database stores only its **SHA-256 hash** (`hash_token`) → a DB leak cannot be turned into a usable link.
- **One-time token**: `find_valid_token` requires `token == sha256(raw)`, `used = False` and `expires_at > now`. `reset_password` sets `used = True` in the same transaction as the password update, so a second use always fails.
- **Revocation**: every new request calls `delete_by_user_id`, so all older links for that user stop working immediately.
- **Anti-enumeration**: an unknown email returns the same generic message (200) and writes nothing to the database.
- **Session revoke**: after a successful reset, every refresh token of the user is revoked (`refresh_tokens.revoke_all_by_user`).
- Token TTL = `RESET_LINK_EXPIRE_MINUTES` (default **10 minutes**), read from `.env`.
- Each request runs inside a single **UnitOfWork** (auto-commit on success, auto-rollback on error).

---

## 2. File Map

Ordered top-down, following the request path:

| Layer | File | Role |
|---|---|---|
| Router | `app/routers/auth_router.py` | HTTP entry: `request-password-reset`, `reset-password` |
| Redirect | `app/main.py` | `GET /reset-password` → 302 to `{FRONTEND_URL}/reset-password` (not in OpenAPI) |
| Service | `app/services/password_reset_service.py` | Business logic: `request_password_reset`, `reset_password` |
|  | `app/services/mail_service.py` | `send_reset_link` — emails the reset URL |
| Utils | `app/utils/security.py` | `create_reset_token`, `verify_reset_token`, `hash_token`, `hash_password` |
| Repository | `app/repositories/password_reset_repository.py` | `delete_by_user_id`, `find_valid_token` |
|  | `app/repositories/user_repository.py` | `get_user_by_email`, `get_by_id` (inherited) |
|  | `app/repositories/refresh_token_repository.py` | `revoke_all_by_user` |
| Model | `app/models/password_reset_model.py` | `PasswordResetToken` (`token` = hash, `expires_at`, `used`) |
| Schema | `app/schemas/password_reset_schema.py` | `ForgetPasswordReq`, `ResetPasswordReq`, `MessageResponse` |
| Template | `app/templates/reset_link_mail.html` | Email body containing the SPA link |
|  | `app/templates/reset_password.html` | Legacy server-rendered form — only a fallback in `main.py` |
| DB | `app/orm/unit_of_work.py` | `UnitOfWork` — one DB transaction per HTTP request |
| Config | `app/configs/config.py` | `SERVER_URL`, `FRONTEND_URL`, `RESET_LINK_EXPIRE_MINUTES` |

---

## 3. API Endpoints

| # | Method & Path | Auth | Purpose |
|---|---|---|---|
| 3.1 | `POST /auth/request-password-reset` | ❌ | Create a one-time link and email it to the user |
| 3.2 | `POST /auth/reset-password` | ❌ | Consume the token and set the new password |
| 3.3 | `GET /reset-password?token=...` | ❌ | 302 redirect to the SPA page (not in OpenAPI) |

---

## 4. Case 1 — Request a reset link

### Payload

```http
POST /auth/request-password-reset HTTP/1.1
Content-Type: application/json

{"email": "user@example.com"}
```

### Flow

```mermaid
sequenceDiagram
    participant FE as Web SPA
    participant RT as auth_router
    participant SV as password_reset_service
    participant RP as Repositories
    participant SEC as security
    participant MAIL as mail_service

    FE->>RT: POST /auth/request-password-reset {email}
    RT->>SV: request_password_reset(uow, email)
    SV->>RP: users.get_user_by_email(email)
    alt email not found
        SV-->>RT: generic message (anti-enumeration, no DB write)
    else found
        SV->>RP: password_reset_token.delete_by_user_id(user.id)
        SV->>SEC: raw_token = create_reset_token(user.id)
        SV->>RP: password_reset_token.add(PasswordResetToken(token=sha256(raw_token), expires_at))
        SV->>RP: uow.commit()
        SV->>MAIL: send_reset_link(email, name, raw_token)
        SV-->>RT: generic message
    end
    RT-->>FE: 200 MessageResponse{message}
```

### Validation chain

| # | Step | Behavior | Why? |
|---|---|---|---|
| 1 | Email exists | Missing → still returns the generic message (200), nothing written | Anti-enumeration |
| 2 | Revoke old tokens | `delete_by_user_id(user.id)` | Only the newest link stays usable |
| 3 | Create JWT | `create_reset_token()` → `{id, type:"reset", exp: now + RESET_LINK_EXPIRE_MINUTES}` | Signed, scoped, short-lived |
| 4 | Store hash only | `token = hash_token(raw_token)` (SHA-256 hex, 64 chars) | A DB leak cannot be replayed as a link |
| 5 | Commit before mail | `uow.commit()` then `send_reset_link` | Mail failure never leaves an uncommitted token |

### Trace — file by file

#### 4.1 `app/routers/auth_router.py` — `request_password_reset`

```python
@router.post(
    "/request-password-reset", status_code=HTTPStatus.OK, response_model=MessageResponse
)
async def request_password_reset(
    data: ForgetPasswordReq, uow: IUnitOfWork = Depends(get_uow)
):
    async with uow:
        message = await password_reset_service.request_password_reset(uow, data.email)
    return MessageResponse(message=message)
```

#### 4.2 `app/services/password_reset_service.py` — `request_password_reset`

```python
async def request_password_reset(uow: IUnitOfWork, email: str, method: str) -> str:
    """
    Create JWT link
    - method="link" -> Create JWT, sent email contain URL to change password
    """

    # Check
    user = await uow.users.get_user_by_email(email)
    if not user:
        logger.warning("Password reset requested for non-existent email: %s", email)
        return "If this email is registered, an OTP has been sent"

    # Revoke every previous reset token
    await uow.password_reset_token.delete_by_user_id(user_id=user.id)

    raw_token = create_reset_token(str(user.id))
    expires_at = datetime.now(UTC) + timedelta(minutes=config.RESET_LINK_EXPIRE_MINUTES)

    # Create new reset token
    await uow.password_reset_token.add(
        PasswordResetToken(
            user_id=user.id,
            token=hash_token(raw_token),  # store hash, never the raw token
            expires_at=expires_at,
        )
    )
    await uow.commit()

    # Sent mail
    await mail_service.send_reset_link(
        email=user.email,
        name=user.name,
        token=raw_token,
    )
    logger.info("Password reset link sent | email=%s", user.email)

    return "If this email is registered, a reset instruction has been sent."
```

> ⚠️ The signature still declares `method: str`, but the router calls it with 2 arguments — see “Known issues” (§7.3).

#### 4.3 `app/utils/security.py` — `create_reset_token` / `hash_token`

```python
def create_reset_token(user_id: str) -> str:
    """Create JWT contain user_id"""

    expire = datetime.now(UTC) + timedelta(minutes=config.RESET_LINK_EXPIRE_MINUTES)
    payload = {"id": user_id, "type": "reset", "exp": expire}
    return jwt.encode(payload, config.JWT_SECRET_KEY, algorithm=config.JWT_ALGORITHM)


def hash_token(token: str) -> str:
    """Hash Token by SHA-256 (hex with 64 characters)"""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()
```

#### 4.4 `app/repositories/password_reset_repository.py` — `delete_by_user_id`

```python
async def delete_by_user_id(self, user_id: str) -> None:
    stmt = delete(PasswordResetToken).where(PasswordResetToken.user_id == user_id)
    await self.session.execute(stmt)
```

#### 4.5 `app/services/mail_service.py` — `send_reset_link`

```python
async def send_reset_link(email: str, name: str, token: str) -> None:
    """Render reset link template and send email"""

    template = jinja_env.get_template("reset_link_mail.html")

    reset_url = f"{config.SERVER_URL}/reset-password?token={token}"
    html = template.render(name=name, reset_url=reset_url)

    message = MessageSchema(
        subject="🔑 Reset Your Password - Book Management",
        recipients=[email],
        body=html,
        subtype="html",
    )

    try:
        await get_mail().send_message(message)
        logger.info("Reset link email sent to %s", email)
    except Exception as e:
        logger.error("Failed to send reset link email to %s: %s", email, str(e))
```

**Result:** one `auth.password_reset` row (`token = sha256(jwt)`, `expires_at`, `used = False`) is committed, then the raw JWT is emailed inside a link. Only the newest row per user can survive, because the previous ones are deleted first.

---

## 5. Case 2 — Open the reset page (redirect to SPA)

The email link points to the backend, which forwards to the SPA. Old emails keep working even after the frontend moves to another host.

### Flow

```mermaid
sequenceDiagram
    participant BR as Browser
    participant BE as main.py /reset-password
    participant SPA as Frontend SPA

    BR->>BE: GET /reset-password?token=<jwt>
    BE-->>BR: 302 Location: {FRONTEND_URL}/reset-password?token=<jwt>
    BR->>SPA: GET /reset-password?token=<jwt>
    SPA-->>BR: Reset form (token read from the query string)
```

### Trace — file by file

#### 5.1 `app/main.py` — `reset_password_page`

```python
@app.get("/reset-password", include_in_schema=False)
async def reset_password_page(request: Request, token: str = ""):
    """Render the web page for resetting password."""

    # Uncomment if SPA page error, or if you want to user "reset_password.html"
    # return templates.TemplateResponse(request, "reset_password.html", {"token": token})
    return RedirectResponse(f"{config.FRONTEND_URL}/reset-password?token={token}")
```

#### 5.2 Config used by this flow

| Key | Used in | Purpose |
|---|---|---|
| `SERVER_URL` | `mail_service.send_reset_link` | Host written into the link stored in the email |
| `FRONTEND_URL` | `main.reset_password_page` | SPA host the browser is redirected to |
| `RESET_LINK_EXPIRE_MINUTES` | `security.create_reset_token` | JWT lifetime in minutes (default 10) |


**Result:** the browser lands on the SPA reset page with `?token=<jwt>` still attached; the SPA then calls `POST /auth/reset-password`.

---

## 6. Case 3 — Reset password (consume one-time token)

### Payload

```http
POST /auth/reset-password HTTP/1.1
Content-Type: application/json

{"reset_token": "<jwt>", "new_password": "newpass123"}
```

### Flow

```mermaid
sequenceDiagram
    participant FE as Web SPA
    participant RT as auth_router
    participant SV as password_reset_service
    participant RP as Repositories
    participant SEC as security

    FE->>RT: POST /auth/reset-password {reset_token, new_password}
    RT->>SV: reset_password(uow, reset_token, new_password)

    SV->>SEC: user_id = verify_reset_token(reset_token)

    alt Invalid signature / expired / type != reset
        SEC-->>SV: InvalidTokenError / ExpiredTokenError (401)
    else Valid JWT
        SV->>RP: password_reset_token.find_valid_token(user_id, sha256(reset_token))

        alt No record (used / revoked / expired)
            SV-->>RT: InvalidTokenError (401)
        else Record found
            SV->>RP: users.get_by_id(user_id)
            SV->>SEC: hash_password(new_password)
            SV->>SV: Update user.hashed_password and record.used
            SV->>RP: refresh_tokens.revoke_all_by_user(user.id)
            SV->>RP: uow.commit() (single transaction)
            SV-->>RT: Password reset successfully
        end
    end
    RT-->>FE: 200 MessageResponse {message}
```

### Validation chain

| # | Check | Fail → | Why? |
|---|---|---|---|
| 1 | JWT signature, `type="reset"`, not expired | `InvalidTokenError` / `ExpiredTokenError` → 401 | Reject forged or expired tokens |
| 2 | Record exists: `token == sha256(raw)`, `used = False`, `expires_at > now` | `InvalidTokenError` → 401 | **One-time**: a used or revoked token can never pass again |
| 3 | User exists for `user_id` | `NotFoundError` → 404 | Token must reference a real user |
| 4 | `new_password` valid (`validate_password`: 6–72 chars) | Pydantic `422` + `fields` | Password policy enforced by the schema |
| 5 | Password + `used = True` + revoke sessions committed together | rollback | Atomic: the token is never burned without changing the password |

### Trace — file by file

#### 6.1 `app/routers/auth_router.py` — `reset_password`

```python
@router.post("/reset-password", status_code=HTTPStatus.OK, response_model=MessageResponse)
async def reset_password(
    data: ResetPasswordReq,
    uow: IUnitOfWork = Depends(get_uow),
):
    """
    Reset new password by reset_token
    - Web: token from link email
    """

    async with uow:
        message = await password_reset_service.reset_password(
            uow, data.reset_token, data.new_password
        )
    return MessageResponse(message=message)
```

#### 6.2 `app/services/password_reset_service.py` — `reset_password`

```python
async def reset_password(uow: IUnitOfWork, reset_token: str, new_password: str) -> str:
    """
    Reset new password by reset_token
    - Web: token from link email
    """

    user_id = verify_reset_token(reset_token)

    # Find valid reset token of user (issued, unused and not expired)
    record = await uow.password_reset_token.find_valid_token(
        user_id, hash_token(reset_token)
    )
    if not record:
        logger.warning("Reset password: token used/revoked | user_id=%s", user_id)
        raise InvalidTokenError()

    # Get user
    user = await uow.users.get_by_id(user_id)
    if not user:
        logger.warning("Reset password failed: user not found | user_id=%s", user_id)
        raise NotFoundError()

    # new password + burn token + revoke sessions
    user.hashed_password = hash_password(new_password)
    record.used = True
    await uow.refresh_tokens.revoke_all_by_user(user_id=user.id)
    await uow.commit()

    logger.info("Password reset successful for user_id=%s", user_id)
    return "Password has been reset successfully. You can now login."
```

#### 6.3 `app/repositories/password_reset_repository.py` — `find_valid_token`

```python
async def find_valid_token(self, user_id: str, token_hash: str) -> PasswordResetToken:
    stmt = select(PasswordResetToken).where(
        PasswordResetToken.user_id == user_id,
        PasswordResetToken.used == False,  # noqa: E712
        PasswordResetToken.expires_at > datetime.now(UTC),
        PasswordResetToken.token == token_hash,
    )
    result = await self.session.execute(stmt)
    return result.scalars().first()
```

#### 6.4 `app/utils/security.py` — `verify_reset_token`

```python
def verify_reset_token(reset_token: str) -> str:
    """
    Verify reset JWT, return user_id.
    Raise exception if token wrong or expired.
    """
    try:
        payload = jwt.decode(
            reset_token, config.JWT_SECRET_KEY, algorithms=[config.JWT_ALGORITHM]
        )
        if payload.get("type") != "reset":
            raise InvalidTokenError()

        return payload["id"]
    except ExpiredSignatureError as error:
        raise ExpiredTokenError(
            "Reset token has expired. Please request a new one."
        ) from error
    except JWTError as error:
        raise InvalidTokenError() from error
```

**Result:** password updated, token burned (`used = True`) and all sessions revoked — all in one commit. The same link can never be used again.
