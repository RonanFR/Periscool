import hashlib
import secrets
from datetime import timedelta

from sqlalchemy import delete, select
from sqlalchemy.orm import Session
from werkzeug.security import check_password_hash, generate_password_hash

from periscool.db.models.admin import AdminAccount, AdminSession
from periscool.db.models.student_forms import utc_now

SESSION_LIFETIME = timedelta(hours=8)
DUMMY_HASH = generate_password_hash(secrets.token_urlsafe(32))


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def provision_account(
    session: Session, username: str, password: str | None, *, disable: bool = False
) -> None:
    username = username.strip().casefold()
    if not username or len(username) > 100:
        raise ValueError("Le nom de compte doit contenir entre 1 et 100 caractères.")
    if not disable and (password is None or len(password) < 12 or len(password) > 1024):
        raise ValueError("Le mot de passe doit contenir entre 12 et 1024 caractères.")
    account = session.scalar(
        select(AdminAccount).where(AdminAccount.username == username).with_for_update()
    )
    if account is None:
        if disable:
            raise ValueError("Ce compte n’existe pas.")
        account = AdminAccount(username=username, password_hash="", enabled=True)
        session.add(account)
        session.flush()
    if password is not None:
        account.password_hash = generate_password_hash(password)
    account.enabled = not disable
    account.failed_attempts = 0
    account.locked_until = None
    session.execute(delete(AdminSession).where(AdminSession.account_id == account.id))


def login(session: Session, username: str, password: str) -> str | None:
    account = session.scalar(
        select(AdminAccount)
        .where(AdminAccount.username == username.strip().casefold())
        .with_for_update()
    )
    now = utc_now()
    locked = bool(
        account
        and account.locked_until
        and account.locked_until.replace(tzinfo=now.tzinfo) > now
    )
    valid = check_password_hash(
        account.password_hash if account else DUMMY_HASH, password
    )
    if not account or not account.enabled or locked:
        return None
    if not valid:
        account.failed_attempts += 1
        if account.failed_attempts >= 5:
            account.locked_until = now + timedelta(minutes=5)
            account.failed_attempts = 0
        return None
    account.failed_attempts = 0
    account.locked_until = None
    session.execute(delete(AdminSession).where(AdminSession.expires_at <= now))
    token = secrets.token_urlsafe(32)
    session.add(
        AdminSession(
            token_hash=token_hash(token),
            account_id=account.id,
            expires_at=now + SESSION_LIFETIME,
        )
    )
    return token


def authenticate(session: Session, token: str) -> AdminAccount | None:
    return session.scalar(
        select(AdminAccount)
        .join(AdminSession)
        .where(
            AdminSession.token_hash == token_hash(token),
            AdminSession.expires_at > utc_now(),
            AdminAccount.enabled.is_(True),
        )
    )


def logout(session: Session, token: str) -> None:
    session.execute(
        delete(AdminSession).where(AdminSession.token_hash == token_hash(token))
    )
