from typing import Protocol
from uuid import UUID, uuid4

from src.domain.user import User


class DuplicateEmailError(ValueError):
    pass


class InvalidCredentialsError(ValueError):
    pass


class UserRepository(Protocol):
    def add(self, user: User) -> None:
        """Persist the user or raise DuplicateEmailError if the email is taken."""
        ...

    def get_by_email(self, email: str) -> User | None: ...

    def exists(self, user_id: UUID) -> bool: ...


class PasswordHasher(Protocol):
    def hash(self, password: str) -> str: ...

    def verify(self, password: str, encoded_hash: str) -> bool: ...


class AuthService:
    def __init__(self, repository: UserRepository, hasher: PasswordHasher, dummy_hash: str) -> None:
        self.repository = repository
        self.hasher = hasher
        self.dummy_hash = dummy_hash

    def register(self, *, email: str, password: str) -> User:
        user = User(id=uuid4(), email=email, password_hash=self.hasher.hash(password))
        self.repository.add(user)
        return user

    def login(self, *, email: str, password: str) -> User:
        user = self.repository.get_by_email(email)
        encoded_hash = self.dummy_hash if user is None else user.password_hash
        verified = self.hasher.verify(password, encoded_hash)
        if user is None or not verified:
            raise InvalidCredentialsError("Invalid email or password.")
        return user
