from datetime import UTC, datetime, timedelta

from app.configs import config
from app.db.database import IUnitOfWork
from app.exceptions.auth_exception import (
    EmailAlreadyRegisteredError,
    InvalidCredentialsError,
    UserNotFoundError,
)
from app.exceptions.token_exception import (
    InvalidRefreshTokenError,
    RefreshTokenReusedError,
)
from app.logging.logger import logger
from app.models.refresh_token_model import RefreshToken
from app.models.user_model import User
from app.schemas.auth_schema import TokenRes, token_to_res
from app.schemas.user_schema import UserCreateReq, req_to_user, user_to_res
from app.services.cart_service import create_cart_for_user
from app.utils.security import (
    create_access_token,
    create_refresh_token,
    hash_password,
    hash_token,
    verify_password,
)


# Register new account
async def register(uow: IUnitOfWork, data: UserCreateReq) -> User:
    """
    Register a new user account.

    Args:
        uow (IUnitOfWork): uow used to access repositories and manage transactions.
        data (UserCreateReq): Request data containing the new user's information.

    Raises:
        EmailAlreadyRegisteredError: If the email is already registered.

    Returns:
        User: The newly registered user.
    """

    # Check existing email
    existing = await uow.users.get_user_by_email(data.email)
    if existing:
        logger.warning("Email already exists | email=%s", data.email)
        raise EmailAlreadyRegisteredError()

    # Create new user
    hashed_password = hash_password(data.password)
    user = req_to_user(data, hashed_password)
    new_user = await uow.users.add(user)

    # Create empty cart for new user
    await create_cart_for_user(uow, new_user.id)

    await uow.commit()

    logger.info("User registered | id=%s, email=%s", new_user.id, new_user.email)
    return user_to_res(new_user)


# User login, return JWT token
async def login(uow: IUnitOfWork, email: str, password: str) -> TokenRes:
    """
    Authenticate a user and generate access and refresh tokens.

    Args:
        uow (IUnitOfWork): uow used to access repositories and manage transactions.
        email (str): Email address used to log in.
        password (str): Plain-text password provided by the user.

    Raises:
        InvalidCredentialsError: If the email does not exist or the password is incorrect.

    Returns:
        TokenRes: Response containing access token, refresh token, and user information.
    """

    # Check existing email and verify password
    user = await uow.users.get_user_by_email(email)
    if not user or not verify_password(password, user.hashed_password):
        logger.warning("Login failed | email=%s", email)
        raise InvalidCredentialsError()

    # Create new jwt token (access token)
    access_token = create_access_token(data={"id": str(user.id), "role": user.role.value})

    # Create new refresh token
    raw, token_hash = create_refresh_token()
    expires_at = datetime.now(UTC) + timedelta(days=config.REFRESH_TOKEN_EXPIRE_DAYS)
    absolute_expires_at = datetime.now(UTC) + timedelta(
        days=config.REFRESH_TOKEN_MAX_DAYS
    )
    await uow.refresh_tokens.add(
        RefreshToken(
            user_id=user.id,
            token_hash=token_hash,
            expires_at=expires_at,
            absolute_expires_at=absolute_expires_at,
        )
    )

    logger.info("Login successful | user_id=%s", user.id)

    # Return access token, refresh token (raw), user information
    return token_to_res(access_token, raw, user)


# Refresh token for user
async def refresh_token(uow: IUnitOfWork, refresh_token_raw: str) -> TokenRes:
    """
    Refresh the access token and rotate the refresh token.

    Args:
        uow (IUnitOfWork): uow used to access repositories and manage transactions.
        refresh_token_raw (str): Raw refresh token received from the client.

    Raises:
        InvalidRefreshTokenError: If the refresh token is not found, revoked, or expired.
        RefreshTokenReusedError: If a revoked refresh token that has been replaced is reused.
        UserNotFoundError: If the user associated with the refresh token does not exist.

    Returns:
        TokenRes: Response containing a new access token, refresh token, and user information.
    """  # noqa: E501

    # Hash refresh token (received from client)
    token_hash = hash_token(refresh_token_raw)

    # Get refresh token
    stored = await uow.refresh_tokens.get_by_hash(token_hash)
    if not stored:
        logger.warning("Refresh token failed: token not found")
        raise InvalidRefreshTokenError()

    # Checked token was revoked and replaced or not ?
    if stored.revoked and stored.replaced_by:
        # Revoke all token of user
        # User have to relogin
        await uow.refresh_tokens.revoke_all_by_user(str(stored.user_id))
        await uow.commit()
        logger.warning("Refresh token failed: token reused | user_id=%s", stored.user_id)
        raise RefreshTokenReusedError()

    # Checked token was expired or absolute lifetime or revoked ?
    if (
        stored.revoked
        or stored.expires_at < datetime.now(UTC)
        or stored.absolute_expires_at < datetime.now(UTC)
    ):
        logger.warning(
            "Refresh token failed: token revoked or expired | user_id=%s",
            stored.user_id,
        )
        raise InvalidRefreshTokenError()

    user = await uow.users.get_by_id(str(stored.user_id))
    if not user:
        logger.warning(
            "Refresh token failed: user not found | user_id=%s", stored.user_id
        )
        raise UserNotFoundError()

    # Create new refresh token
    raw, new_hash = create_refresh_token()
    new_exp = min(
        datetime.now(UTC) + timedelta(days=config.REFRESH_TOKEN_EXPIRE_DAYS),
        stored.absolute_expires_at,
    )

    # Revoke old token
    await uow.refresh_tokens.revoke(stored, replaced_by=new_hash)

    # Add new refresh token into db
    await uow.refresh_tokens.add(
        RefreshToken(
            user_id=user.id,
            token_hash=new_hash,
            expires_at=new_exp,
            absolute_expires_at=stored.absolute_expires_at,
        )
    )

    access_token = create_access_token(data={"id": str(user.id), "role": user.role.value})
    logger.info("Refresh token successful | user_id=%s", user.id)
    return token_to_res(access_token, raw, user)


# Revoke token when user logout
async def logout(uow: IUnitOfWork, refresh_token_raw: str) -> None:
    """
    Revoke the refresh token when the user logs out.

    Args:
        uow (IUnitOfWork): uow used to access repositories and manage transactions.
        refresh_token_raw (str): Raw refresh token received from the client.
    """

    token_hash = hash_token(refresh_token_raw)
    stored = await uow.refresh_tokens.get_by_hash(token_hash)
    if stored:
        await uow.refresh_tokens.revoke(stored)
        logger.info("Logout successful | user_id=%s", stored.user_id)
    else:
        logger.warning("Logout failed: refresh token not found")


# Delete expired token
async def delete_expired_token(uow: IUnitOfWork) -> int:
    """
    Delete expired refresh tokens from the database.

    Args:
        uow (IUnitOfWork): uow used to access repositories and manage transactions.

    Returns:
        int: Number of expired refresh tokens deleted.
    """
    now = datetime.now(UTC)

    deleted = await uow.refresh_tokens.delete_expired_refresh_tokens(now)
    await uow.commit()
    return deleted
