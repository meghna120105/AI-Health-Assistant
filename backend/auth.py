import hashlib
import hmac
import re
import secrets
import sqlite3
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Generator


PASSWORD_ITERATIONS = 600_000
PASSWORD_MIN_LENGTH = 12
PASSWORD_MAX_LENGTH = 128
SESSION_LIFETIME_SECONDS = 7 * 24 * 60 * 60
SESSION_COOKIE_NAME = "aarogya_session"
EMAIL_PATTERN = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
DUMMY_SALT = bytes(16)


class AuthValidationError(ValueError):
    pass


class AccountExistsError(ValueError):
    pass


class InvalidCredentialsError(ValueError):
    pass


class InvalidSessionError(ValueError):
    pass


@dataclass(frozen=True)
class AuthSession:
    user_id: int
    email: str
    session_token: str
    csrf_token: str


@dataclass(frozen=True)
class AuthenticatedUser:
    user_id: int
    email: str
    csrf_token: str


class AuthStore:
    def __init__(self, database_path: Path):
        self.database_path = database_path

    def initialize(self) -> None:
        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        with self._connection() as connection:
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS users (
                    id INTEGER PRIMARY KEY,
                    email TEXT NOT NULL UNIQUE COLLATE NOCASE,
                    password_salt BLOB NOT NULL,
                    password_hash BLOB NOT NULL,
                    created_at INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS sessions (
                    token_hash TEXT PRIMARY KEY,
                    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    csrf_token TEXT NOT NULL,
                    expires_at INTEGER NOT NULL,
                    created_at INTEGER NOT NULL
                );
                CREATE INDEX IF NOT EXISTS sessions_user_id
                    ON sessions(user_id);
                CREATE INDEX IF NOT EXISTS sessions_expires_at
                    ON sessions(expires_at);
                """
            )
            connection.execute(
                "DELETE FROM sessions WHERE expires_at <= ?", (int(time.time()),)
            )

    def register(self, email: str, password: str) -> AuthSession:
        normalized_email = self._normalize_email(email)
        self._validate_password(password)
        salt = secrets.token_bytes(16)
        password_hash = self._hash_password(password, salt)
        now = int(time.time())
        with self._connection() as connection:
            try:
                cursor = connection.execute(
                    """
                    INSERT INTO users (email, password_salt, password_hash, created_at)
                    VALUES (?, ?, ?, ?)
                    """,
                    (normalized_email, salt, password_hash, now),
                )
            except sqlite3.IntegrityError as exc:
                raise AccountExistsError(
                    "An account with that email already exists."
                ) from exc
            return self._create_session(connection, cursor.lastrowid, normalized_email)

    def login(self, email: str, password: str) -> AuthSession:
        try:
            normalized_email = self._normalize_email(email)
        except AuthValidationError:
            self._hash_password(password, DUMMY_SALT)
            raise InvalidCredentialsError("Email or password is incorrect.") from None

        with self._connection() as connection:
            row = connection.execute(
                """
                SELECT id, email, password_salt, password_hash
                FROM users WHERE email = ? COLLATE NOCASE
                """,
                (normalized_email,),
            ).fetchone()
            if row is None:
                self._hash_password(password, DUMMY_SALT)
                raise InvalidCredentialsError("Email or password is incorrect.")
            if not self._password_matches(
                password, row["password_salt"], row["password_hash"]
            ):
                raise InvalidCredentialsError("Email or password is incorrect.")
            return self._create_session(connection, row["id"], row["email"])

    def get_session(self, session_token: str | None) -> AuthenticatedUser | None:
        if not session_token:
            return None
        token_hash = self._token_hash(session_token)
        now = int(time.time())
        with self._connection() as connection:
            row = connection.execute(
                """
                SELECT users.id, users.email, sessions.csrf_token
                FROM sessions
                JOIN users ON users.id = sessions.user_id
                WHERE sessions.token_hash = ? AND sessions.expires_at > ?
                """,
                (token_hash, now),
            ).fetchone()
        if row is None:
            return None
        return AuthenticatedUser(
            user_id=row["id"],
            email=row["email"],
            csrf_token=row["csrf_token"],
        )

    def change_password(
        self,
        session_token: str | None,
        current_password: str,
        new_password: str,
    ) -> AuthSession:
        self._validate_password(new_password)
        if not session_token:
            raise InvalidSessionError("Your session has expired. Please sign in again.")
        token_hash = self._token_hash(session_token)
        now = int(time.time())
        with self._connection() as connection:
            row = connection.execute(
                """
                SELECT users.id, users.email, users.password_salt, users.password_hash
                FROM sessions
                JOIN users ON users.id = sessions.user_id
                WHERE sessions.token_hash = ? AND sessions.expires_at > ?
                """,
                (token_hash, now),
            ).fetchone()
            if row is None:
                raise InvalidSessionError(
                    "Your session has expired. Please sign in again."
                )
            if not self._password_matches(
                current_password, row["password_salt"], row["password_hash"]
            ):
                raise InvalidCredentialsError("Current password is incorrect.")

            salt = secrets.token_bytes(16)
            password_hash = self._hash_password(new_password, salt)
            connection.execute(
                "UPDATE users SET password_salt = ?, password_hash = ? WHERE id = ?",
                (salt, password_hash, row["id"]),
            )
            connection.execute("DELETE FROM sessions WHERE user_id = ?", (row["id"],))
            return self._create_session(connection, row["id"], row["email"])

    def logout(self, session_token: str | None) -> None:
        if not session_token:
            return
        with self._connection() as connection:
            connection.execute(
                "DELETE FROM sessions WHERE token_hash = ?",
                (self._token_hash(session_token),),
            )

    def _create_session(
        self, connection: sqlite3.Connection, user_id: int, email: str
    ) -> AuthSession:
        now = int(time.time())
        connection.execute("DELETE FROM sessions WHERE expires_at <= ?", (now,))
        session_token = secrets.token_urlsafe(32)
        csrf_token = secrets.token_urlsafe(32)
        connection.execute(
            """
            INSERT INTO sessions (token_hash, user_id, csrf_token, expires_at, created_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (
                self._token_hash(session_token),
                user_id,
                csrf_token,
                now + SESSION_LIFETIME_SECONDS,
                now,
            ),
        )
        return AuthSession(user_id, email, session_token, csrf_token)

    @contextmanager
    def _connection(self) -> Generator[sqlite3.Connection, None, None]:
        connection = sqlite3.connect(self.database_path, timeout=5)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        try:
            yield connection
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    @staticmethod
    def _normalize_email(email: str) -> str:
        normalized = email.strip().casefold()
        if len(normalized) > 254 or not EMAIL_PATTERN.fullmatch(normalized):
            raise AuthValidationError("Enter a valid email address.")
        return normalized

    @staticmethod
    def _validate_password(password: str) -> None:
        if not PASSWORD_MIN_LENGTH <= len(password) <= PASSWORD_MAX_LENGTH:
            raise AuthValidationError(
                f"Password must be between {PASSWORD_MIN_LENGTH} and "
                f"{PASSWORD_MAX_LENGTH} characters."
            )
        if "\x00" in password:
            raise AuthValidationError("Password contains an unsupported character.")

    @staticmethod
    def _hash_password(password: str, salt: bytes) -> bytes:
        return hashlib.pbkdf2_hmac(
            "sha256", password.encode("utf-8"), salt, PASSWORD_ITERATIONS
        )

    @classmethod
    def _password_matches(
        cls, password: str, salt: bytes, stored_hash: bytes
    ) -> bool:
        return hmac.compare_digest(cls._hash_password(password, salt), stored_hash)

    @staticmethod
    def _token_hash(session_token: str) -> str:
        return hashlib.sha256(session_token.encode("utf-8")).hexdigest()
