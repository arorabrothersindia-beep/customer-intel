from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

_hasher = PasswordHasher()  # argon2id with the library's current recommended parameters

# Verified against when the email is unknown, so response time does not reveal which
# addresses have accounts.
_DUMMY_HASH = _hasher.hash("not-a-real-password")

MIN_PASSWORD_LENGTH = 12


class WeakPasswordError(ValueError):
    pass


# With two-step sign-in off (D90), the password is the only lock: the ones every guessing list
# starts with are refused, with digits or symbols tacked on, and so is this trade's own
# vocabulary (audit L7).
_COMMON = frozenset(
    [
        "password",
        "passw0rd",
        "p@ssword",
        "qwerty",
        "qwertyuiop",
        "asdfgh",
        "asdfghjkl",
        "zxcvbnm",
        "letmein",
        "welcome",
        "admin",
        "administrator",
        "iloveyou",
        "monkey",
        "dragon",
        "football",
        "baseball",
        "sunshine",
        "princess",
        "shadow",
        "master",
        "superman",
        "batman",
        "trustno1",
        "abc123",
        "changeme",
        "secret",
        "login",
        "hello",
        "freedom",
        "whatever",
        "starwars",
        "computer",
        "internet",
        "charlie",
        "michael",
        "jordan",
        "summer",
        "winter",
        "spring",
        "autumn",
        "india",
        "mumbai",
        "newyork",
        "london",
        "diamond",
        "diamonds",
        "jewel",
        "jewels",
        "jewelry",
        "jewellery",
        "labgrown",
        "culet",
        "gold",
        "silver",
        "platinum",
        "sales",
        "customer",
        "customers",
        "company",
        "business",
        "lgdusa",
    ]
)
_ROWS = ("abcdefghijklmnopqrstuvwxyz", "0123456789", "qwertyuiopasdfghjklzxcvbnm")


def check_strength(password: str, email: str | None = None) -> None:
    if len(password) < MIN_PASSWORD_LENGTH:
        raise WeakPasswordError(f"Password must be at least {MIN_PASSWORD_LENGTH} characters")
    folded = password.casefold()
    core = folded.strip("0123456789!@#$%^&*()_+-=.,?~ ")  # "Password2026!" is "password"
    if core in _COMMON or folded.replace(" ", "") in _COMMON:
        raise WeakPasswordError("That password is on every guessing list: choose another")
    if len(set(folded)) <= 3:
        raise WeakPasswordError("Use more different characters")
    if folded.isdigit():  # dates, phone numbers, 123456789012
        raise WeakPasswordError("Use letters as well as digits")
    if any(folded in row or folded in row[::-1] for row in _ROWS):
        raise WeakPasswordError("A run of keys or digits is easy to guess: choose another")
    local = (email or "").split("@", 1)[0].casefold()
    if len(local) >= 4 and local in folded:
        raise WeakPasswordError("Don't use your email address in your password")


def hash_password(password: str, email: str | None = None) -> str:
    check_strength(password, email)
    return _hasher.hash(password)


def rehash(password: str) -> str:
    """A password already in use, hashed again with newer settings: not judged again, or a
    user whose older password predates a rule could not sign in."""
    return _hasher.hash(password)


def verify_password(password_hash: str | None, password: str) -> bool:
    try:
        return _hasher.verify(password_hash or _DUMMY_HASH, password) and password_hash is not None
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


def needs_rehash(password_hash: str) -> bool:
    return _hasher.check_needs_rehash(password_hash)
