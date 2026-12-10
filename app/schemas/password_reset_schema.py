from typing import Annotated

from pydantic import AfterValidator, BaseModel, EmailStr, Field

from app.utils.format_password import validate_password

# Annotated password
NewPassword = Annotated[
    str,
    Field(None, description="NewPassword"),
    AfterValidator(validate_password),  # Validate password
]


class ForgetPasswordReq(BaseModel):
    """Schema: Request sent link"""

    email: EmailStr = Field(..., description="Email of user")


class ResetPasswordReq(BaseModel):
    """Schema confirm and change pass"""

    reset_token: str = Field(..., description="Token from Link email")
    new_password: NewPassword


class MessageResponse(BaseModel):
    message: str
