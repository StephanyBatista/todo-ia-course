from uuid import UUID

from psycopg.errors import UniqueViolation
from sqlalchemy import Text, UniqueConstraint, Uuid, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Mapped, Session, mapped_column

from src.adapters.persistence.models import Base
from src.domain.user import User
from src.services.auth_service import DuplicateEmailError

_EMAIL_CONSTRAINT = "uq_users_email"


class UserRow(Base):
    __tablename__ = "users"
    __table_args__ = (UniqueConstraint("email", name=_EMAIL_CONSTRAINT),)

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    email: Mapped[str] = mapped_column(Text)
    password_hash: Mapped[str] = mapped_column(Text)

    def to_entity(self) -> User:
        return User(id=self.id, email=self.email, password_hash=self.password_hash)


class SqlAlchemyUserRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    def add(self, user: User) -> None:
        self.session.add(UserRow(id=user.id, email=user.email, password_hash=user.password_hash))
        try:
            self.session.commit()
        except IntegrityError as error:
            self.session.rollback()
            cause = error.orig
            if (
                isinstance(cause, UniqueViolation)
                and cause.diag.constraint_name == _EMAIL_CONSTRAINT
            ):
                raise DuplicateEmailError("Email already registered.") from None
            raise

    def get_by_email(self, email: str) -> User | None:
        row = self.session.scalar(select(UserRow).where(UserRow.email == email))
        return row.to_entity() if row is not None else None

    def exists(self, user_id: UUID) -> bool:
        return self.session.scalar(select(UserRow.id).where(UserRow.id == user_id)) is not None
