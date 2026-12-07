"""HS256 JWT helpers with no third-party imports (shared by stack.py and gateway.py)."""
import base64
import hashlib
import hmac
import json
import time


def b64u(b):
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def b64d(s):
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def jwt_encode(claims, secret):
    h = b64u(json.dumps({"alg": "HS256", "typ": "JWT"}, separators=(",", ":")).encode())
    p = b64u(json.dumps(claims, separators=(",", ":")).encode())
    sig = hmac.new(secret.encode(), f"{h}.{p}".encode(), hashlib.sha256).digest()
    return f"{h}.{p}.{b64u(sig)}"


def jwt_decode(token, secret):
    try:
        h, p, s = token.split(".")
        good = hmac.new(secret.encode(), f"{h}.{p}".encode(), hashlib.sha256).digest()
        if not hmac.compare_digest(good, b64d(s)):
            return None
        claims = json.loads(b64d(p))
        if claims.get("exp") and claims["exp"] < time.time():
            return None
        return claims
    except Exception:
        return None
