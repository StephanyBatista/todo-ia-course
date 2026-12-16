from dataclasses import FrozenInstanceError
from uuid import UUID, uuid4

import pytest

from src.domain.user import User
from src.services.auth_service import AuthService, DuplicateEmailError, InvalidCredentialsError


class InMemoryUserRepository:
    def __init__(self) -> None:
        self.users: dict[str, User] = {}

    def add(self, user: User) -> None:
        if user.email in self.users:
            raise DuplicateEmailError
        self.users[user.email] = user

    def get_by_email(self, email: str) -> User | None:
        return self.users.get(email)

    def exists(self, user_id: UUID) -> bool:
        return any(user.id == user_id for user in self.users.values())


class InMemoryPasswordHasher:
    def __init__(self) -> None:
        self.verified: list[tuple[str, str]] = []

    def hash(self, password: str) -> str:
        return f"test-hash:{password}"

    def verify(self, password: str, encoded_hash: str) -> bool:
        self.verified.append((password, encoded_hash))
        return encoded_hash == self.hash(password)


def test_register_saves_hash_and_propagates_duplicate() -> None:
    repository = InMemoryUserRepository()
    hasher = InMemoryPasswordHasher()
    service = AuthService(repository, hasher, hasher.hash("dummy test password"))
    email, password = "reader@example.test", "  sample password  "

    user = service.register(email=email, password=password)

    saved = repository.get_by_email(email)
    assert saved is not None and saved == user
    assert isinstance(saved.id, UUID)
    assert saved.password_hash != password
    assert saved.password_hash == "test-hash:  sample password  "
    with pytest.raises(DuplicateEmailError):
        service.register(email=email, password="another test password")
    assert repository.users == {email: user}
    assert service.register(email="other@example.test", password=password).id != user.id


def test_login_requires_correct_password_without_distinguishing_unknown_email() -> None:
    repository = InMemoryUserRepository()
    hasher = InMemoryPasswordHasher()
    dummy_password = "dummy test password"
    dummy_hash = hasher.hash(dummy_password)
    service = AuthService(repository, hasher, dummy_hash)
    email, password = "reader@example.test", "  sample password  "
    user = User(uuid4(), email, hasher.hash(password))
    repository.add(user)

    assert service.login(email=email, password=password) == user
    with pytest.raises(InvalidCredentialsError) as wrong_password:
        service.login(email=email, password=password.strip())
    with pytest.raises(InvalidCredentialsError) as unknown_email:
        service.login(email="absent@example.test", password=dummy_password)

    assert str(wrong_password.value) == str(unknown_email.value)
    assert hasher.verified == [
        (password, user.password_hash),
        (password.strip(), user.password_hash),
        (dummy_password, dummy_hash),
    ]


def test_user_is_immutable_and_excludes_password_hash_from_repr() -> None:
    password_hash = "synthetic-user-hash"
    user = User(UUID(int=1), "reader@example.test", password_hash)

    assert password_hash not in repr(user)
    with pytest.raises(FrozenInstanceError):
        user.__setattr__("email", "other@example.test")
