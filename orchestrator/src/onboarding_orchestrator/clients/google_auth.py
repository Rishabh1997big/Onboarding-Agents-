"""Google credentials without key files.

- Chat: the running service account impersonates CHAT_APP_SA, the account the
  shared "BigStep - HR Assistant" app is bound to (app auth, chat.bot only), as the
  HR agent does. Needs roles/iam.serviceAccountTokenCreator on CHAT_APP_SA.
- Gmail, Calendar, Chat spaces, Sheets, Drive: domain-wide delegation through
  WORKSPACE_SERVICE_ACCOUNT_EMAIL, acting as the HR mailbox; the Directory acts as
  WORKSPACE_ADMIN_USER. The JWT is signed by the IAM API, so no key file is stored.
  Needs roles/iam.serviceAccountTokenCreator on that account, and its client id
  allowed in the Admin console for the scopes below.
- Cloud Tasks: the running service account itself.

Locally, Application Default Credentials come from `gcloud auth application-default
login` or GOOGLE_APPLICATION_CREDENTIALS.
"""

from __future__ import annotations

import google.auth
from google.auth import iam, impersonated_credentials
from google.auth.transport.requests import AuthorizedSession, Request
from google.oauth2 import service_account

CLOUD_PLATFORM = "https://www.googleapis.com/auth/cloud-platform"
CHAT_BOT = "https://www.googleapis.com/auth/chat.bot"
GMAIL_SEND = "https://www.googleapis.com/auth/gmail.send"
# Actions (clients/workspace.py), all by domain-wide delegation:
CALENDAR_EVENTS = "https://www.googleapis.com/auth/calendar.events"
CHAT_MEMBERSHIPS = "https://www.googleapis.com/auth/chat.memberships"
CHAT_MEMBERSHIPS_APP = "https://www.googleapis.com/auth/chat.memberships.app"
CHAT_SPACES_CREATE = "https://www.googleapis.com/auth/chat.spaces.create"
SHEETS = "https://www.googleapis.com/auth/spreadsheets"
DRIVE = "https://www.googleapis.com/auth/drive"
DIRECTORY_USER = "https://www.googleapis.com/auth/admin.directory.user"
TOKEN_URI = "https://oauth2.googleapis.com/token"

# Every scope asked for by domain-wide delegation: the list to allow in the Admin
# console (deploy/setup-iam.sh prints it).
DELEGATED_SCOPES = (
    GMAIL_SEND,
    CALENDAR_EVENTS,
    CHAT_MEMBERSHIPS,
    CHAT_MEMBERSHIPS_APP,
    CHAT_SPACES_CREATE,
    SHEETS,
    DRIVE,
    DIRECTORY_USER,
)


def default_credentials():
    credentials, _ = google.auth.default(scopes=[CLOUD_PLATFORM])
    return credentials


def app_credentials(target: str, scopes: list[str]):
    """Act as another service account (here: the Chat app's)."""
    return impersonated_credentials.Credentials(
        source_credentials=default_credentials(),
        target_principal=target,
        target_scopes=scopes,
    )


def delegated_credentials(service_account_email: str, subject: str, scopes: list[str]):
    """Act as a Workspace user through domain-wide delegation, signed by the IAM API."""
    signer = iam.Signer(Request(), default_credentials(), service_account_email)
    return service_account.Credentials(
        signer, service_account_email, TOKEN_URI, scopes=scopes, subject=subject
    )


def session(credentials) -> AuthorizedSession:
    return AuthorizedSession(credentials)
