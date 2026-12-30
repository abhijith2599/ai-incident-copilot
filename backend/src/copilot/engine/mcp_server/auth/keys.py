"""The Ed25519 key pair of one laptop. The server reads only the public half.

The private key file asks for owner-only access, which Windows ignores: there it is as private as its folder.
"""

import os
import tempfile
from pathlib import Path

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


def load_public_key(path: Path) -> Ed25519PublicKey:
    """Read the verification key; raise `KeyFileError` for anything else, a private key included."""
    try:
        key = load_pem_public_key(_read(path))
    except KeyFileError as exc:
        raise KeyFileError(f"{exc.detail}; create the key pair with scripts/mint_token.py") from exc
    except ValueError as exc:
        raise KeyFileError(f"{path.name} is not a PEM public key") from exc
    if not isinstance(key, Ed25519PublicKey):
        raise KeyFileError(f"{path.name} is not an Ed25519 public key")
    return key


def ensure_key_pair(private_path: Path, public_path: Path) -> Ed25519PrivateKey:
    """Return the signing key, creating the pair on first use. An existing private key is never replaced."""
    if private_path.resolve() == public_path.resolve():
        raise KeyFileError("the private and the public key need different files")
    if not private_path.exists():
        _create_private_key(private_path)
    key = load_private_key(private_path)
    public_pem = key.public_key().public_bytes(Encoding.PEM, PublicFormat.SubjectPublicKeyInfo)
    _drop_empty_folder(public_path)
    if not public_path.exists():
        _publish(public_path, public_pem)
    if public_path.read_bytes() != public_pem:  # left over from another private key
        _write_whole(public_path, public_pem).replace(public_path)
    # The tool server's container runs as another user, who must be able to read this one.
    public_path.chmod(0o644)
    return key


def _drop_empty_folder(path: Path) -> None:
    """Remove an empty folder in place of a key: Docker makes one for a mounted file that is missing."""
    if not path.is_dir():
        return
    try:
        path.rmdir()
    except OSError as exc:
        raise KeyFileError(f"{path.name} is a folder that is not empty; move it away") from exc


def _create_private_key(path: Path) -> None:
    pem = Ed25519PrivateKey.generate().private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption())
    _publish(path, pem)


def _publish(path: Path, content: bytes) -> None:
    """Create `path` with all of `content`, or leave the file that is already there."""
    draft = _write_whole(path, content)
    try:
        # A link, not a rename, which would replace the file of a command started at the same moment.
        path.hardlink_to(draft)
    except FileExistsError:
        pass  # that command won, and its file is complete
    finally:
        draft.unlink()


def _write_whole(target: Path, content: bytes) -> Path:
    """Write a temporary file beside `target`, so that a crash never leaves half a key under its name."""
    target.parent.mkdir(parents=True, exist_ok=True)
    descriptor, name = tempfile.mkstemp(dir=target.parent, suffix=".pem")  # readable by the owner only
    draft = Path(name)
    try:
        with os.fdopen(descriptor, "wb") as file:
            file.write(content)
            file.flush()
            os.fsync(file.fileno())
    except BaseException:
        draft.unlink()
        raise
    return draft


def load_private_key(path: Path) -> Ed25519PrivateKey:
    """Read the signing key; raise `KeyFileError` for anything else."""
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
