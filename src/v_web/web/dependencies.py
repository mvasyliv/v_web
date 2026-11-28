from typing import Annotated

from fastapi import Depends, Request

from v_web.mail import EmailSender
from v_web.settings import Settings


def get_settings(request: Request) -> Settings:
    settings: Settings | None = getattr(request.app.state, "settings", None)
    if settings is None:
        raise RuntimeError("The application settings have not been initialized.")
    return settings


def get_email_sender(request: Request) -> EmailSender:
    sender: EmailSender | None = getattr(request.app.state, "email_sender", None)
    if sender is None:
        raise RuntimeError("The email sender has not been initialized.")
    return sender


SettingsDep = Annotated[Settings, Depends(get_settings)]
EmailSenderDep = Annotated[EmailSender, Depends(get_email_sender)]
