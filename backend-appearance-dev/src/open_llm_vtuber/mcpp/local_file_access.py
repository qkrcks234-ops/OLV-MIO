"""Read-only access beneath an explicitly registered local root."""

from contextlib import contextmanager, ExitStack
import os
from pathlib import Path
import re
import stat


EXCLUDED_NAMES = {
    "node_modules", "venv", "__pycache__", "pycache", "cache", "caches",
    "build", "builds", "dist", "out", "output", "outputs", "target", "coverage",
    "id_rsa", "id_dsa", "id_ecdsa", "id_ed25519",
}
SENSITIVE_NAME = re.compile(
    r"(?:^|[^\w]|_)(?:credentials?|secrets?|passwords?|passwd|tokens?|auth|"
    r"(?:api|private|access|signing)[ _.-]*keys?|인증[ _.-]*정보|비밀[ _.-]*키|비밀번호)"
    r"(?=$|[^\w]|_)", re.IGNORECASE,
)
HIDDEN_OR_SYSTEM = 0x2 | 0x4
REPARSE_POINT = 0x400


def excluded_name(name):
    basename = name.casefold().split(".", 1)[0]
    return name.startswith(".") or basename in EXCLUDED_NAMES or bool(SENSITIVE_NAME.search(name))


def allowed_entry(name, info):
    attributes = getattr(info, "st_file_attributes", 0)
    return (
        not excluded_name(name) and not attributes & (HIDDEN_OR_SYSTEM | REPARSE_POINT)
        and not stat.S_ISLNK(info.st_mode)
    )


def valid_component(part):
    return (
        bool(part) and part not in {".", ".."} and not any(c in part for c in r"\/:")
        and (os.name != "nt" or not (Path(part).is_reserved() or part.endswith((".", " "))))
    )


def validate_root(path: Path) -> None:
    if (
        not path.is_absolute() or not all(valid_component(part) for part in path.parts[1:])
        or (os.name == "nt" and not (len(path.drive) == 2 and path.drive[1] == ":"))
    ):
        raise PermissionError("Expected an absolute local path")
    with open_under(path, (), directory=True):
        pass


if os.name == "nt":
    import ctypes
    from ctypes import wintypes
    import msvcrt

    _kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    _kernel.CreateFileW.argtypes = (
        wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
        wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
    )
    _kernel.CreateFileW.restype = wintypes.HANDLE
    _kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    _kernel.GetFileInformationByHandleEx.argtypes = (
        wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD,
    )
    _invalid_handle = ctypes.c_void_p(-1).value

    @contextmanager
    def _open_windows(path, directory):
        flags = 0x00200000 | (0x02000000 if directory else 0)
        # Never follow the final component. Hold each ancestor without sharing
        # write/delete so it cannot be replaced while opening a descendant.
        handle = _kernel.CreateFileW(str(path), 0x80 if directory else 0x80000000,
                                     1, None, 3, flags, None)
        if handle == _invalid_handle:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            info = (wintypes.DWORD * 2)()
            if not _kernel.GetFileInformationByHandleEx(handle, 9, ctypes.byref(info), ctypes.sizeof(info)):
                raise ctypes.WinError(ctypes.get_last_error())
            attributes = info[0]
            if attributes & REPARSE_POINT or bool(attributes & 0x10) != directory:
                raise PermissionError("Reparse point or unexpected file type")
            if directory:
                yield path, attributes
            else:
                fd = msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY)
                handle = None
                with os.fdopen(fd, "rb") as stream:
                    yield stream, attributes
        finally:
            if handle is not None:
                _kernel.CloseHandle(handle)


@contextmanager
def open_under(root: Path, parts: tuple[str, ...], *, directory=False):
    """Hold trusted directory handles until the directory or file is closed."""
    if not all(valid_component(part) for part in parts):
        raise PermissionError("Invalid relative component")
    path = Path(root.anchor)
    names = root.parts[1:] + parts
    with ExitStack() as held:
        if os.name == "nt":
            held.enter_context(_open_windows(path, directory=True))
            attributes = 0
            for index, part in enumerate(names):
                path /= part
                is_dir = directory or index < len(names) - 1
                opened, attributes = held.enter_context(_open_windows(path, is_dir))
                if index >= len(root.parts) - 1 and (
                    attributes & HIDDEN_OR_SYSTEM or excluded_name(part)
                ):
                    raise PermissionError("Hidden or excluded entry")
            yield path if directory else opened
        else:
            flags = os.O_RDONLY | os.O_NOFOLLOW
            fd = os.open(path, flags | os.O_DIRECTORY)
            held.callback(os.close, fd)
            for index, part in enumerate(names):
                is_dir = directory or index < len(names) - 1
                child = os.open(part, flags | (os.O_DIRECTORY if is_dir else os.O_NONBLOCK), dir_fd=fd)
                held.callback(os.close, child)
                if index >= len(root.parts) - 1 and not allowed_entry(part, os.fstat(child)):
                    raise PermissionError("Hidden or excluded entry")
                fd = child
            if directory:
                yield fd
            else:
                if not stat.S_ISREG(os.fstat(fd).st_mode):
                    raise PermissionError("Expected a regular file")
                with os.fdopen(fd, "rb", closefd=False) as stream:
                    yield stream
