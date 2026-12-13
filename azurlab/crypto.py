"""UnityCN decryption setup for Azur Promilia bundles.

Bundles carry UnityFS flag 0x400 (UnityCN encryption).  The CN header's
signature block decrypts to the Manjuu signature `#$manjuuunity*!@` with the
AES key below (ASCII `z4l23bh5#35h&321`), the key AnimeStudio ships as
`GameType.AzurPromiliaCBT2` (AnimeStudio/BundleFile.cs).  It was verified on
the installed build by decrypting the signature of several bundles, so it is
the current retail key too, not only the CBT2 one.

UnityPy only accepts the generic `#$unity3dchina!@` signature, so the module
constant is patched before any bundle is opened.  The serialized files strip
the Unity version ("0.0.0"), hence the fallback version.
"""
from __future__ import annotations

UNITY_VERSION = "2022.3.62f3"
UNITYCN_KEY = bytes.fromhex("7a346c32336268352333356826333231")
MANJUU_SIGNATURE = b"#$manjuuunity*!@"

_ready = False


def setup_unitypy():
    """Configure UnityPy for this game; safe to call repeatedly (and per worker)."""
    global _ready
    import warnings

    import UnityPy

    # Every serialized file strips its version; the fallback is expected.
    warnings.filterwarnings("ignore", message="No valid Unity version found")
    from UnityPy.helpers import ArchiveStorageManager

    if not _ready:
        ArchiveStorageManager.UNITY3D_SIGNATURE = MANJUU_SIGNATURE
        UnityPy.config.FALLBACK_UNITY_VERSION = UNITY_VERSION
        UnityPy.set_assetbundle_decrypt_key(UNITYCN_KEY)
        _ready = True
    return UnityPy


def check_signature(header_tail: bytes) -> bool:
    """Decrypt the 0x10-byte signature check of a UnityCN header.

    `header_tail` starts at the CN block, right after the UnityFS
    size/compressed/uncompressed/flags fields: u32 value, 16-byte info vector,
    16-byte info key, one separator byte, 16-byte sig vector, 16-byte sig key
    (layout as read by AnimeStudio/Crypto/UnityCN.cs).
    """
    from Crypto.Cipher import AES

    aes = AES.new(UNITYCN_KEY, AES.MODE_ECB)
    p = 4
    p += 33  # info vector + info key + separator byte
    sig_vec = header_tail[p:p + 16]
    sig_key = header_tail[p + 16:p + 32]
    mask = aes.encrypt(sig_key)
    return bytes(a ^ b for a, b in zip(sig_vec, mask)) == MANJUU_SIGNATURE
