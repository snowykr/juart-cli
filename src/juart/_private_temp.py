"""Explicitly owned temporary directories below a verified, canonical temp root."""

from __future__ import annotations

import os
import stat
import tempfile
from collections.abc import Callable
from pathlib import Path

_WindowsAce = tuple[int, int, int, str]
_SecurityReader = Callable[[Path], tuple[str, list[_WindowsAce] | None]]

_TRUSTED_INSTALLER = "S-1-5-80-956008885-3418522649-1831038044-1853292631-2271478464"
_WINDOWS = os.name == "nt"
_INHERIT_ONLY = 0x08
_DENY_ACES = {1, 6, 10, 12}
_REPLACE_RIGHTS = 0x00010000 | 0x00000040 | 0x00040000 | 0x00080000 | 0x10000000


def _check_windows_acl(
    owner: str, aces: list[_WindowsAce] | None, current_sid: str, *, private: bool
) -> None:
    trusted = {current_sid, "S-1-5-18", "S-1-5-32-544", _TRUSTED_INSTALLER}
    if owner not in trusted:
        raise OSError("Temporary directory has an untrusted Windows owner")
    if aces is None:
        raise OSError("Temporary directory has a null Windows DACL")
    for kind, flags, mask, sid in aces:
        if kind in _DENY_ACES:  # Standard/object/callback deny ACEs grant no authority.
            continue
        if kind != 0:
            raise OSError("Temporary directory has an unsupported Windows ACE")
        # OWNER RIGHTS grants authority to the owner already verified above.
        if sid in trusted or sid == "S-1-3-4":
            continue
        inherit_only = bool(flags & _INHERIT_ONLY)
        if private:
            # CREATOR OWNER can grant rights only to this user's newly created objects.
            if sid == "S-1-3-0" and inherit_only:
                continue
            raise OSError("Temporary directory is not private to trusted Windows principals")
        if not inherit_only and mask & _REPLACE_RIGHTS:
            raise OSError("Temporary directory can be replaced by another Windows principal")


def _windows_security_reader() -> tuple[str, _SecurityReader]:
    """Return current SID and a directory owner/DACL reader; free every native allocation."""
    import ctypes
    from ctypes import wintypes

    advapi = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    pointer = ctypes.c_void_p
    advapi.OpenProcessToken.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.HANDLE),
    ]
    advapi.OpenProcessToken.restype = wintypes.BOOL
    advapi.GetTokenInformation.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        pointer,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
    ]
    advapi.GetTokenInformation.restype = wintypes.BOOL
    advapi.GetNamedSecurityInfoW.argtypes = [
        wintypes.LPWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.POINTER(pointer),
        ctypes.POINTER(pointer),
        ctypes.POINTER(pointer),
        ctypes.POINTER(pointer),
        ctypes.POINTER(pointer),
    ]
    advapi.GetNamedSecurityInfoW.restype = wintypes.DWORD
    advapi.GetAclInformation.argtypes = [pointer, pointer, wintypes.DWORD, wintypes.DWORD]
    advapi.GetAclInformation.restype = wintypes.BOOL
    advapi.GetAce.argtypes = [pointer, wintypes.DWORD, ctypes.POINTER(pointer)]
    advapi.GetAce.restype = wintypes.BOOL
    advapi.IsValidSid.argtypes = [pointer]
    advapi.IsValidSid.restype = wintypes.BOOL
    advapi.ConvertSidToStringSidW.argtypes = [pointer, ctypes.POINTER(pointer)]
    advapi.ConvertSidToStringSidW.restype = wintypes.BOOL
    kernel.GetCurrentProcess.argtypes = []
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.CloseHandle.restype = wintypes.BOOL
    kernel.LocalFree.argtypes = [pointer]
    kernel.LocalFree.restype = pointer

    def sid_text(sid):
        if not sid or not advapi.IsValidSid(sid):
            raise OSError("Invalid Windows security identifier")
        text = pointer()
        if not advapi.ConvertSidToStringSidW(sid, ctypes.byref(text)):
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            return ctypes.wstring_at(text)
        finally:
            kernel.LocalFree(text)

    token = wintypes.HANDLE()
    if not advapi.OpenProcessToken(kernel.GetCurrentProcess(), 0x0008, ctypes.byref(token)):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        needed = wintypes.DWORD()
        advapi.GetTokenInformation(token, 1, None, 0, ctypes.byref(needed))  # TokenUser
        if not 0 < needed.value <= 1024 * 1024:
            raise OSError("Invalid Windows token information size")
        buffer = ctypes.create_string_buffer(needed.value)
        if not advapi.GetTokenInformation(token, 1, buffer, len(buffer), ctypes.byref(needed)):
            raise ctypes.WinError(ctypes.get_last_error())
        current_sid = sid_text(pointer.from_buffer(buffer).value)
    finally:
        kernel.CloseHandle(token)

    class AclSize(ctypes.Structure):
        _fields_ = [("count", wintypes.DWORD), ("used", wintypes.DWORD), ("free", wintypes.DWORD)]

    def read(path: Path) -> tuple[str, list[_WindowsAce] | None]:
        owner, dacl, security = pointer(), pointer(), pointer()
        result = advapi.GetNamedSecurityInfoW(
            str(path),
            1,
            0x00000001 | 0x00000004,
            ctypes.byref(owner),
            None,
            ctypes.byref(dacl),
            None,
            ctypes.byref(security),
        )
        if result:
            if security:
                kernel.LocalFree(security)
            raise ctypes.WinError(result)
        try:
            owner_sid = sid_text(owner)
            if not dacl:
                return owner_sid, None
            size = AclSize()
            if not advapi.GetAclInformation(dacl, ctypes.byref(size), ctypes.sizeof(size), 2):
                raise ctypes.WinError(ctypes.get_last_error())
            if not 8 <= size.used <= 65535 or size.count > (size.used - 8) // 4:
                raise OSError("Invalid Windows ACL size")
            aces = []
            for index in range(size.count):
                ace = pointer()
                if not advapi.GetAce(dacl, index, ctypes.byref(ace)):
                    raise ctypes.WinError(ctypes.get_last_error())
                start, end = dacl.value + 8, dacl.value + size.used
                if not ace.value or not start <= ace.value <= end - 4:
                    raise OSError("Invalid Windows ACE address")
                header = ctypes.string_at(ace, 4)
                kind, flags = header[0], header[1]
                length = int.from_bytes(header[2:4], "little")
                if length < 4 or ace.value + length > end:
                    raise OSError("Invalid Windows ACE size")
                if kind in _DENY_ACES:
                    aces.append((kind, flags, 0, ""))
                    continue
                if kind != 0:
                    raise OSError("Unsupported Windows ACE type")
                # Standard allow ACEs contain mask at +4 and SID at +8.
                if length < 16:
                    raise OSError("Invalid Windows allow/deny ACE")
                mask = int.from_bytes(ctypes.string_at(ace.value + 4, 4), "little")
                sid = ace.value + 8
                sid_header = ctypes.string_at(sid, 8)
                if 8 + 4 * sid_header[1] > length - 8:
                    raise OSError("Windows ACE SID exceeds its bounds")
                aces.append((kind, flags, mask, sid_text(sid)))
            return owner_sid, aces
        finally:
            kernel.LocalFree(security)

    return current_sid, read


def _check_posix(path: Path, uid: int, *, private: bool) -> None:
    current = path.lstat()
    if not stat.S_ISDIR(current.st_mode) or current.st_uid not in {0, uid}:
        raise OSError(f"Untrusted temporary directory owner or type: {path}")
    mode = stat.S_IMODE(current.st_mode)
    if private:
        if current.st_uid != uid or mode != 0o700:
            raise OSError(f"Temporary directory is not private: {path}")
    elif mode & 0o022 and not mode & stat.S_ISVTX:
        raise OSError(f"Temporary directory can be replaced by another account: {path}")


def _posix_route(path: Path, uid: int) -> Path:
    """Walk lexical routing without hiding symlinks (including targets containing '..')."""
    absolute = path.absolute()
    current = Path(absolute.anchor)
    pending = list(absolute.parts[1:])
    seen: set[tuple[Path, tuple[str, ...]]] = set()
    links = 0
    _check_posix(current, uid, private=False)
    while pending:
        state = (current, tuple(pending))
        if state in seen:
            raise OSError("Temporary directory routing contains a symlink cycle")
        seen.add(state)
        component = pending.pop(0)
        if component == "..":
            current = current.parent
            continue
        candidate = current / component
        entry = candidate.lstat()
        if stat.S_ISLNK(entry.st_mode):
            if entry.st_uid not in {0, uid}:
                raise OSError(f"Untrusted temporary directory symlink owner: {candidate}")
            links += 1
            if links > 40:
                raise OSError("Temporary directory routing exceeds the symlink limit")
            target = Path(os.readlink(candidate))
            if target.is_absolute():
                current = Path(target.anchor)
                _check_posix(current, uid, private=False)
                pending = list(target.parts[1:]) + pending
            else:
                pending = list(target.parts) + pending
        else:
            _check_posix(candidate, uid, private=False)
            current = candidate
    return current


def _windows_route(path: Path, sid: str, read: _SecurityReader) -> Path:
    # Pathname ACL APIs follow reparse points. Reject these rather than accidentally
    # validating only a secure target behind a peer-controlled routing entry.
    absolute = path.absolute()
    current = Path(absolute.anchor)
    for component in ("", *absolute.parts[1:]):
        current = current.parent if component == ".." else current / component
        entry = current.lstat()
        if stat.S_ISLNK(entry.st_mode) or getattr(entry, "st_file_attributes", 0) & 0x400:
            raise OSError(
                f"Temporary directory routing contains a Windows reparse point: {current}"
            )
        if not stat.S_ISDIR(entry.st_mode):
            raise OSError(f"Temporary path is not a directory: {current}")
        owner, aces = read(current)
        _check_windows_acl(owner, aces, sid, private=False)
    return current


def validate_directory(path: str | Path, *, private_windows: bool = False) -> Path:
    """Return an existing canonical directory with peer-safe lexical routing and ancestry.

    Windows callers creating private children must also reject inheritable foreign grants.
    POSIX leaf-specific mode/UID requirements remain the caller's responsibility.
    Administrators and malicious same-user code are outside this boundary.
    """
    if _WINDOWS:
        sid, read = _windows_security_reader()
        root = _windows_route(Path(path), sid, read).resolve(strict=True)
        for ancestor in reversed((root, *root.parents)):
            if not stat.S_ISDIR(ancestor.lstat().st_mode):
                raise OSError(f"Temporary path is not a directory: {ancestor}")
            owner, aces = read(ancestor)
            _check_windows_acl(owner, aces, sid, private=False)
        if private_windows:
            owner, aces = read(root)
            _check_windows_acl(owner, aces, sid, private=True)
    else:
        uid = os.getuid()
        root = _posix_route(Path(path), uid).resolve(strict=True)
        for ancestor in reversed((root, *root.parents)):
            _check_posix(ancestor, uid, private=False)
    return root


def private_temporary_directory(*, prefix: str) -> tempfile.TemporaryDirectory:
    """Create verified private storage with explicit, never GC/atexit-owned deletion."""
    # Windows roots must be private even on Python 3.12.0, where mkdir(0700) can
    # inherit the parent DACL instead of installing its own private DACL.
    root = validate_directory(tempfile.gettempdir(), private_windows=True)
    directory = tempfile.TemporaryDirectory(prefix=prefix, dir=root, delete=False)
    leaf = Path(directory.name)
    created = leaf.lstat()
    try:
        if not stat.S_ISDIR(created.st_mode):
            raise OSError(f"Temporary path is not a directory: {leaf}")
        validate_directory(leaf, private_windows=True)
        if not _WINDOWS:
            _check_posix(leaf, os.getuid(), private=True)
    except BaseException:
        # Still empty; never recursively remove unverified or replaced storage.
        current = leaf.lstat()
        if stat.S_ISDIR(current.st_mode) and (current.st_dev, current.st_ino) == (
            created.st_dev,
            created.st_ino,
        ):
            leaf.rmdir()
        raise
    return directory
