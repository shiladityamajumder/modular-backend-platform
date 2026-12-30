"""Types that several modules use in requests and responses."""

from typing import Annotated

from pydantic import AfterValidator, BaseModel, ConfigDict, EmailStr, StringConstraints

# Control characters could add headers to emails, and PostgreSQL refuses the first of them.
_NO_CONTROLS = r"^[^\x00-\x1f\x7f-\x9f]*$"
Line = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=100, pattern=_NO_CONTROLS),
]
Text = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True, max_length=5000, pattern=r"^[^\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]*$"
    ),
]
Email = Annotated[EmailStr, AfterValidator(str.lower)]


class Output(BaseModel):
    model_config = ConfigDict(from_attributes=True)
