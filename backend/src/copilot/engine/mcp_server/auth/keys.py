"""The Ed25519 key pair of one laptop. The server reads only the public half."""

import os
from pathlib import Path
from typing import Final

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from cryptography.hazmat.primitives.serialization import (
    Encoding,
    NoEncryption,
    PrivateFormat,
    PublicFormat,
    load_pem_private_key,
    load_pem_public_key,
)

from copilot.engine.mcp_server.errors import KeyFileError

_OWNER_ONLY: Final = 0o600


def load_public_key(path: Path) -> Ed25519PublicKey:
    """Read the verification key; raise `KeyFileError` for anything else, a private key included."""
    try:
        key = load_pem_public_key(_read(path))
    except ValueError as exc:
        raise KeyFileError(f"{path.name} is not a PEM public key") from exc
    if not isinstance(key, Ed25519PublicKey):
        raise KeyFileError(f"{path.name} is not an Ed25519 public key")
    return key


def ensure_key_pair(private_path: Path, public_path: Path) -> Ed25519PrivateKey:
    """Return the signing key, creating the pair on first use. An existing private key is never replaced."""
    if not private_path.exists():
        _create_private_key(private_path)
    key = _load_private_key(private_path)
    public_pem = key.public_key().public_bytes(Encoding.PEM, PublicFormat.SubjectPublicKeyInfo)
    if not public_path.exists() or public_path.read_bytes() != public_pem:
        public_path.parent.mkdir(parents=True, exist_ok=True)
        public_path.write_bytes(public_pem)
    return key


def _create_private_key(path: Path) -> None:
    pem = Ed25519PrivateKey.generate().private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption())
    path.parent.mkdir(parents=True, exist_ok=True)
    # O_EXCL: of two commands started together, one creates the key and the other fails, not replaces it.
    try:
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, _OWNER_ONLY)
    except FileExistsError as exc:
        raise KeyFileError("another command is creating the key pair; try again") from exc
    with os.fdopen(descriptor, "wb") as file:
        file.write(pem)


def _load_private_key(path: Path) -> Ed25519PrivateKey:
    try:
        key = load_pem_private_key(_read(path), password=None)
    except (ValueError, TypeError) as exc:
        raise KeyFileError(f"{path.name} is not an unencrypted PEM private key") from exc
    if not isinstance(key, Ed25519PrivateKey):
        raise KeyFileError(f"{path.name} is not an Ed25519 private key")
    return key


def _read(path: Path) -> bytes:
    try:
        return path.read_bytes()
    except OSError as exc:
        raise KeyFileError(f"{path.name} cannot be read") from exc
