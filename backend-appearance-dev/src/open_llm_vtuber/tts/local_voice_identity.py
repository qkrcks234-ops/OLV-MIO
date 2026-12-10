"""Identify the local Windows GPT-SoVITS V2 voice without changing its API or weights."""

import os
import subprocess
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlsplit

import yaml
from loguru import logger


@lru_cache(maxsize=1)
def _server_paths(pid, started):
    # Only query the process command line when the listener identity changes.
    import pythoncom
    import win32api
    import win32com.client

    pythoncom.CoInitialize()
    try:
        wmi = win32com.client.GetObject("winmgmts:")
        proc = wmi.Get(f"Win32_Process.Handle='{pid}'")
        args = win32api.CommandLineToArgv(proc.CommandLine)
        root = Path(proc.ExecutablePath).parent.parent
    finally:
        proc = wmi = None  # Release the COM proxies while the worker apartment is live.
        pythoncom.CoUninitialize()
    # In the bundled deployment, relative model paths are rooted in the directory
    # from which the server launches api_v2.py using runtime/python.exe.
    if len(args) < 2 or not any(Path(arg) == Path("api_v2.py") for arg in args[1:]):
        return None
    if not (root / "api_v2.py").is_file():
        return None
    config = Path("GPT_SoVITS/configs/tts_infer.yaml")
    for i, arg in enumerate(args[1:], 1):
        if arg in ("-c", "--tts_config"):
            config = Path(args[i + 1])
        elif arg.startswith("--tts_config="):
            config = Path(arg.split("=", 1)[1])
    return root, root / config


def _file_stamp(path):
    stat = path.stat()
    return str(path), stat.st_size, stat.st_mtime_ns


def _listener(api_url):
    if os.name != "nt":
        return None
    import win32api
    import win32process

    url = urlsplit(api_url)
    if url.scheme != "http" or url.hostname not in ("localhost", "127.0.0.1") or url.path != "/tts":
        return None
    port = url.port or 80
    rows = subprocess.check_output(
        [str(Path(win32api.GetSystemDirectory()) / "netstat.exe"), "-ano", "-p", "tcp"], timeout=2,
        creationflags=subprocess.CREATE_NO_WINDOW,
    ).splitlines()
    listeners = {f"{host}:{port}".encode() for host in ("0.0.0.0", "127.0.0.1")}
    pids = {int(fields[-1]) for row in rows if len(fields := row.split()) == 5
            and fields[1] in listeners and fields[2] == b"0.0.0.0:0"}
    if len(pids) != 1:
        return None
    pid = pids.pop()
    handle = win32api.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    try:
        started = win32process.GetProcessTimes(handle)["CreationTime"]
    finally:
        handle.Close()
    paths = _server_paths(pid, started)
    return (pid, started, *paths) if paths else None


def local_voice_key(engine):
    """Bypass reuse when the serving process, model or reference cannot be verified."""
    try:
        server = _listener(engine.api_url)
        if not server:
            return None
        pid, started, root, config = server
        settings = config.read_bytes()
        active = yaml.safe_load(settings)["custom"]
        options = engine.synthesis_options()
        files = (active["t2s_weights_path"], active["vits_weights_path"], options["ref_audio_path"])
        return (pid, started, engine.api_url, settings, tuple(options.items()),
                tuple(_file_stamp(root / name) for name in files))
    except Exception as exc:
        # A remote, stopped or uninspectable service still gets the ordinary TTS request.
        logger.debug("Fixed voice identity unavailable ({})", type(exc).__name__)
        return None
