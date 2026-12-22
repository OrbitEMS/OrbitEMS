"""Password hashing (PBKDF2-SHA256 from the stdlib, Django-style encoded string)."""
import base64
import hashlib
import hmac
import secrets

ALGORITHM = "pbkdf2_sha256"
ITERATIONS = 600_000


def hash_password(raw: str) -> str:
    salt = secrets.token_urlsafe(12)
    digest = hashlib.pbkdf2_hmac("sha256", raw.encode(), salt.encode(), ITERATIONS)
    return f"{ALGORITHM}${ITERATIONS}${salt}${base64.b64encode(digest).decode()}"


def verify_password(raw: str, encoded: str) -> bool:
    try:
        algorithm, iterations, salt, expected = encoded.split("$", 3)
        if algorithm != ALGORITHM:
            return False
        digest = hashlib.pbkdf2_hmac("sha256", raw.encode(), salt.encode(), int(iterations))
    except (ValueError, AttributeError):
        return False
    return hmac.compare_digest(base64.b64encode(digest).decode(), expected)


# Verified against when a username doesn't exist, so response time doesn't
# reveal which IDs are real.
DUMMY_HASH = hash_password(secrets.token_hex(8))


def password_problems(password: str, *, min_length: int = 6, username: str = "",
                      strict: bool = False) -> list:
    """Return a list of human-readable problems (empty list = acceptable)."""
    problems = []
    if len(password) < min_length:
        problems.append(f"Password must be at least {min_length} characters long.")
    if strict:
        if password.isdigit():
            problems.append("Password can't be entirely numeric.")
        if username and password.lower() == username.lower():
            problems.append("Password can't be the same as the username.")
    return problems
