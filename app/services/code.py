import re
import secrets
import string

ALPHABET = string.ascii_letters + string.digits
CODE_LENGTH = 7
ALIAS_OR_CODE_RE = re.compile(r"^[A-Za-z0-9_-]{3,32}$")

RESERVED = {
    "api", "admin", "login", "signup", "health", "ready", "metrics", "register",
    "docs", "openapi.json", "static", "app", "favicon.ico", "robots.txt"
}

def generate_code() -> str:
    while True:
        code = "".join(secrets.choice(ALPHABET) for _ in range(CODE_LENGTH))
        if code.lower() not in RESERVED:
            return code

def validate_alias_or_code(alias: str) -> str:
    if not ALIAS_OR_CODE_RE.fullmatch(alias):
        raise ValueError("alias must be 3-32 characters of [A-Za-z0-9_-]")
    if alias.lower() in RESERVED:
        raise ValueError("alias is reserved")
    return alias    