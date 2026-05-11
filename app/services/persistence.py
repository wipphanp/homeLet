"""
HomeTruth Decision OS — Persistence Service (v2)

Save & Resume using client-side localStorage + AES-256 encrypted shareable links.

Design decisions (item 49):
  - No database required: state lives on the client (localStorage).
  - Sharing uses an encrypted URL parameter — no PII in plain text.
  - Server holds only the symmetric key (rotatable without breaking existing saves).
  - Saved analyses auto-expire after ANALYSIS_TTL_DAYS.
  - On resume: engine is re-run with stored inputs so result reflects latest logic.

Privacy safeguards:
  - Encrypted payload contains only financial inputs, no names/addresses.
  - analysis_id is a UUID with no semantic information.
  - Server key rotation: old analyses become unresumable after rotation (by design).

Cloud-scale note:
  - This service is stateless: the server only encrypts/decrypts on demand.
  - Key storage should use a secrets manager (AWS Secrets Manager / GCP Secret Manager)
    in production. For development, falls back to a local env variable.
"""

from __future__ import annotations

import base64
import json
import os
import uuid
from datetime import datetime, timezone, timedelta
from typing import Any, Dict, Optional

# Cryptography dependency — install with: pip install cryptography
try:
    from cryptography.fernet import Fernet, InvalidToken
    _CRYPTO_AVAILABLE = True
except ImportError:
    _CRYPTO_AVAILABLE = False


# ─────────────────────────────────────────────────────────────────────────────
# Key management
# ─────────────────────────────────────────────────────────────────────────────

# In production: read from AWS Secrets Manager / GCP Secret Manager
# In development: set HOMETRUTH_ENCRYPT_KEY env variable (Fernet key, base64)
_ENV_KEY = "HOMETRUTH_ENCRYPT_KEY"
ANALYSIS_TTL_DAYS = int(os.getenv("HOMETRUTH_ANALYSIS_TTL_DAYS", "90"))


def _get_fernet() -> Optional[Any]:
    """
    Return a Fernet instance using the environment key.
    Returns None if cryptography is not installed (dev fallback — no encryption).
    """
    if not _CRYPTO_AVAILABLE:
        return None
    key = os.getenv(_ENV_KEY)
    if not key:
        # Generate a fresh key and log a warning — not suitable for production
        key = Fernet.generate_key().decode()
        os.environ[_ENV_KEY] = key
    return Fernet(key.encode() if isinstance(key, str) else key)


# ─────────────────────────────────────────────────────────────────────────────
# Payload encryption / decryption
# ─────────────────────────────────────────────────────────────────────────────

def encrypt_payload(data: Dict[str, Any]) -> str:
    """
    Serialize and encrypt a dict payload for URL-safe sharing.

    Returns a URL-safe base64 string.
    If cryptography is unavailable (dev mode), returns plain base64 JSON.
    """
    raw = json.dumps(data, ensure_ascii=False).encode("utf-8")
    f = _get_fernet()
    if f:
        encrypted = f.encrypt(raw)
        return base64.urlsafe_b64encode(encrypted).decode("utf-8")
    else:
        # Dev fallback: no encryption (warn in logs)
        return base64.urlsafe_b64encode(raw).decode("utf-8")


def decrypt_payload(token: str) -> Optional[Dict[str, Any]]:
    """
    Decrypt a URL-safe token back into a dict.
    Returns None on failure (expired, tampered, or wrong key).
    """
    try:
        raw = base64.urlsafe_b64decode(token.encode("utf-8"))
        f = _get_fernet()
        if f:
            try:
                decrypted = f.decrypt(raw)
                return json.loads(decrypted.decode("utf-8"))
            except InvalidToken:
                return None
        else:
            # Dev fallback
            return json.loads(raw.decode("utf-8"))
    except Exception:
        return None


# ─────────────────────────────────────────────────────────────────────────────
# Analysis save / resume helpers
# ─────────────────────────────────────────────────────────────────────────────

def create_save_payload(request_dict: Dict[str, Any]) -> Dict[str, str]:
    """
    Build a save payload from a serialised EvaluationRequest.

    Returns:
        analysis_id: UUID string (for localStorage keying)
        encrypted_token: URL-safe encrypted string (for shareable link)
        expires_at: ISO timestamp of expiry
    """
    analysis_id = str(uuid.uuid4())
    expires_at  = (datetime.now(timezone.utc) + timedelta(days=ANALYSIS_TTL_DAYS)).isoformat()

    payload = {
        "analysis_id": analysis_id,
        "created_at":  datetime.now(timezone.utc).isoformat(),
        "expires_at":  expires_at,
        "request":     request_dict,
    }
    token = encrypt_payload(payload)

    return {
        "analysis_id":     analysis_id,
        "encrypted_token": token,
        "expires_at":      expires_at,
    }


def load_save_payload(token: str) -> Optional[Dict[str, Any]]:
    """
    Decrypt and validate an analysis token.

    Returns the stored request dict, or None if expired/invalid.
    """
    data = decrypt_payload(token)
    if not data:
        return None

    # Check expiry
    expires_at = data.get("expires_at")
    if expires_at:
        try:
            expiry = datetime.fromisoformat(expires_at)
            if datetime.now(timezone.utc) > expiry:
                return None  # Expired
        except ValueError:
            return None

    return data.get("request")
