"""Email over SMTP: aimm's ``smtp`` provider of ``[email.*]`` sections.

Plugins build providers with known servers on ``EmailNotificationConfig`` (aimm-email's
``gmail``, aimm-unitysvc's ``unitysvc``).
"""

from .channel import EmailError, EmailNotificationConfig, LoginError
from .messages import sample_listing

__all__ = ["EmailError", "EmailNotificationConfig", "LoginError", "sample_listing"]
