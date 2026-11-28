"""Verify an embedded Windows code signature and read its verified publisher."""

import ctypes as ct
import os
from ctypes import wintypes as wt
from pathlib import Path
from uuid import UUID


class _FileInfo(ct.Structure):
    _fields_ = [
        ("size", wt.DWORD), ("path", wt.LPCWSTR), ("handle", wt.HANDLE),
        ("known_subject", ct.c_void_p),
    ]


class _TrustData(ct.Structure):
    _fields_ = [
        ("size", wt.DWORD), ("policy_callback", ct.c_void_p), ("sip_client", ct.c_void_p),
        ("ui_choice", wt.DWORD), ("revocation_checks", wt.DWORD), ("union_choice", wt.DWORD),
        ("file_info", ct.POINTER(_FileInfo)), ("state_action", wt.DWORD), ("state", wt.HANDLE),
        ("url_reference", wt.LPCWSTR), ("provider_flags", wt.DWORD), ("ui_context", wt.DWORD),
        ("signature_settings", ct.c_void_p),
    ]


class _ProviderCertHeader(ct.Structure):
    _fields_ = [("size", wt.DWORD), ("certificate", ct.c_void_p)]


def verified_publisher(path: Path) -> str | None:
    """Return the verified signer's organization using only Windows' local trust cache."""
    if os.name != "nt":
        return None
    try:
        # LOAD_LIBRARY_SEARCH_SYSTEM32 confines loading to Windows system DLLs.
        trust = ct.WinDLL("wintrust.dll", winmode=0x800)
        crypto = ct.WinDLL("crypt32.dll", winmode=0x800)
        trust.WinVerifyTrust.argtypes = (wt.HWND, ct.c_void_p, ct.POINTER(_TrustData))
        trust.WinVerifyTrust.restype = wt.LONG
        trust.WTHelperProvDataFromStateData.argtypes = (wt.HANDLE,)
        trust.WTHelperProvDataFromStateData.restype = ct.c_void_p
        trust.WTHelperGetProvSignerFromChain.argtypes = (ct.c_void_p, wt.DWORD, wt.BOOL, wt.DWORD)
        trust.WTHelperGetProvSignerFromChain.restype = ct.c_void_p
        trust.WTHelperGetProvCertFromChain.argtypes = (ct.c_void_p, wt.DWORD)
        trust.WTHelperGetProvCertFromChain.restype = ct.POINTER(_ProviderCertHeader)
        crypto.CertGetNameStringW.argtypes = (
            ct.c_void_p, wt.DWORD, wt.DWORD, ct.c_char_p, wt.LPWSTR, wt.DWORD,
        )
        crypto.CertGetNameStringW.restype = wt.DWORD
        action = (ct.c_ubyte * 16).from_buffer_copy(UUID("00aac56b-cd44-11d0-8cc2-00c04fc295ee").bytes_le)
        info = _FileInfo(size=ct.sizeof(_FileInfo), path=str(path.resolve(strict=True)))
        data = _TrustData(
            size=ct.sizeof(_TrustData), ui_choice=2, union_choice=1, file_info=ct.pointer(info),
            state_action=1, provider_flags=0x1000,  # WTD_CACHE_ONLY_URL_RETRIEVAL
        )
        try:
            if trust.WinVerifyTrust(None, action, ct.byref(data)) != 0:
                return None
            provider = trust.WTHelperProvDataFromStateData(data.state)
            signer = trust.WTHelperGetProvSignerFromChain(provider, 0, False, 0) if provider else None
            leaf = trust.WTHelperGetProvCertFromChain(signer, 0) if signer else None
            if not leaf or not leaf.contents.certificate:
                return None
            # CERT_NAME_ATTR_TYPE extracts the organization without parsing
            # display text, where a different attribute could contain "O=".
            name = ct.create_unicode_buffer(1024)
            size = crypto.CertGetNameStringW(leaf.contents.certificate, 3, 0, b"2.5.4.10", name, len(name))
            return name.value if 1 < size < len(name) else None
        finally:
            if data.state:
                data.state_action = 2  # WTD_STATEACTION_CLOSE
                trust.WinVerifyTrust(None, action, ct.byref(data))
    except (OSError, ValueError, AttributeError):
        return None
