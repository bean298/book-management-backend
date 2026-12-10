from datetime import UTC, datetime, timedelta

from app.configs import config
from app.db.database import IUnitOfWork
from app.exceptions.resource_exception import NotFoundError
from app.exceptions.token_exception import InvalidTokenError
from app.logging.logger import logger
from app.models.password_reset_model import PasswordResetToken
from app.services import mail_service
from app.utils.security import (
    create_reset_token,
    hash_password,
    hash_token,
    verify_reset_token,
)


# Request reset password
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


# Reset password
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
