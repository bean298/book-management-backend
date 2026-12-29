from app.db.database import IUnitOfWork
from app.exceptions.resource_exception import NotFoundError
from app.logging.logger import logger
from app.models.user_model import User
from app.schemas.base_schema import AppBasePagingRes
from app.schemas.user_schema import (
    UpdateUserReq,
    UserCreateReq,
    UserRes,
    req_to_user,
    user_to_res,
)
from app.services.cart_service import create_cart_for_user
from app.utils.security import (
    hash_password,
)


# Create new user
async def create_user(user_data: UserCreateReq, uow: IUnitOfWork) -> UserRes:
    """
    Create a new user account.

    Args:
        user_data (UserCreateReq): Request data containing the new user's information.
        uow (IUnitOfWork): uow used to access repositories and manage transactions.

    Raises:
        ValueError: If a user with the given email already exists.

    Returns:
        UserRes: Response containing the newly created user's information.
    """

    # Check existing email
    existing_user = await uow.users.get_user_by_email(user_data.email)
    if existing_user:
        raise ValueError(f"User with email {user_data.email} already exists.")

    # Create new user
    hashed_password = hash_password(user_data.password)
    user = req_to_user(user_data, hashed_password)
    new_user = await uow.users.add(user)

    # Create empty cart for new user
    await create_cart_for_user(uow, new_user.id)

    logger.info("User registered | id=%s, email=%s", new_user.id, new_user.email)
    return user_to_res(new_user)


# Update user
async def update_user(
    user_id: str, user_data: UpdateUserReq, uow: IUnitOfWork
) -> UserRes:
    """
    Update an existing user's information.

    Args:
        user_id (str): ID of the user to update.
        user_data (UpdateUserReq): Request data containing the fields to update.
        uow (IUnitOfWork): uow used to access repositories and manage transactions.

    Raises:
        NotFoundError: If the user with the given ID does not exist.

    Returns:
        UserRes: Response containing the updated user's information.
    """

    user = await uow.users.get_by_id(user_id)
    if not user:
        raise NotFoundError()

    update_user = user_data.model_dump(
        exclude_unset=True, exclude_none=True
    )  # skip None, skip field haven't set

    # items(): get key, value pairs of dict
    for field, value in update_user.items():
        setattr(user, field, value)

    logger.info(f"User updated: id={user_id}")

    return user_to_res(user)


# Delete user
async def delete_user(user_id: str, uow: IUnitOfWork) -> UserRes:
    """
    Delete an existing user account.

    Args:
        user_id (str): ID of the user to delete.
        uow (IUnitOfWork): uow used to access repositories and manage transactions.

    Raises:
        NotFoundError: If the user with the given ID does not exist.

    Returns:
        UserRes: Response containing the deleted user's information.
    """

    user = await uow.users.get_by_id(user_id)
    if not user:
        raise NotFoundError()

    await uow.users.delete(user)

    logger.info(f"User deleted: id={user_id}")


# Get list users
async def list_users(
    uow: IUnitOfWork,
    keyword: str | None = None,
    page: int = 1,
    page_size: int = 10,
) -> AppBasePagingRes[UserRes]:
    if keyword:
        condition = User.name.icontains(f"%{keyword}%")

        paging = await uow.users.paginate(
            condition,
            page=page,
            page_size=page_size,
        )
    else:
        paging = await uow.users.paginate(
            page=page,
            page_size=page_size,
        )

    return AppBasePagingRes[UserRes](
        items=[user_to_res(p) for p in paging.items],
        total=paging.total,
        page=paging.page,
        page_size=paging.page_size,
        is_full=paging.is_full,
    )


# Get user
async def get_user(
    user_id: str,
    uow: IUnitOfWork,
) -> UserRes:
    """
    Retrieve a user by ID.

    Args:
        user_id (str): ID of the user to retrieve.
        uow (IUnitOfWork): uow used to access repositories and manage transactions.

    Raises:
        NotFoundError: If the user with the given ID does not exist.

    Returns:
        UserRes: Response containing the user's information.
    """

    user = await uow.users.get_by_id(user_id)
    if not user:
        raise NotFoundError()

    return user_to_res(user)
