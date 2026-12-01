import ctypes
import os
import shutil
import signal
import subprocess
from contextlib import suppress
from pathlib import Path
from typing import cast

from .model import WorktreeError

_HOST_ENV = frozenset(
    {
        "PATH",
        "HOME",
        "USERPROFILE",
        "HOMEDRIVE",
        "HOMEPATH",
        "SYSTEMROOT",
        "WINDIR",
        "SYSTEMDRIVE",
        "COMSPEC",
        "PATHEXT",
        "TEMP",
        "TMP",
        "TMPDIR",
        "APPDATA",
        "LOCALAPPDATA",
        "PROGRAMDATA",
        "XDG_CONFIG_HOME",
        "SSH_AUTH_SOCK",
        "GIT_CONFIG_GLOBAL",
        "GIT_CONFIG_NOSYSTEM",
        "UV_CACHE_DIR",
    }
)


def executable(name: str, repo: Path) -> str:
    working_dir = Path.cwd().resolve()
    suffix = ".exe" if os.name == "nt" else ""
    for entry in os.get_exec_path():
        directory = Path(entry.strip('"'))
        if not directory.is_absolute():
            continue
        directory = directory.resolve()
        if directory.is_relative_to(repo) or directory.is_relative_to(working_dir):
            continue
        candidate = directory / (name + suffix)
        if shutil.which(str(candidate)):
            target = candidate.resolve()
            if not target.is_relative_to(repo) and not target.is_relative_to(
                working_dir
            ):
                return str(target)
    raise WorktreeError(f"Could not find {name} on an absolute tool path.")


def run(
    cwd: Path,
    args: list[str],
    *,
    timeout: float,
    index: Path | None = None,
    input_data: bytes | None = None,
    process_tree: bool = False,
    operation: str | None = None,
) -> subprocess.CompletedProcess[bytes]:
    env = {key: value for key, value in os.environ.items() if key.upper() in _HOST_ENV}
    env.update(
        GIT_TERMINAL_PROMPT="0",
        GIT_ASKPASS="",
        SSH_ASKPASS="",
        SSH_ASKPASS_REQUIRE="never",
        GCM_INTERACTIVE="never",
        GIT_OPTIONAL_LOCKS="0",
        LC_ALL="C",
    )
    if index is not None:
        env["GIT_INDEX_FILE"] = str(index)
    try:
        if process_tree:
            return _run_tree(cwd, args, env, timeout)
        return subprocess.run(
            args,
            cwd=cwd,
            env=env,
            stdin=subprocess.DEVNULL if input_data is None else None,
            input=input_data,
            capture_output=True,
            timeout=timeout,
            check=False,
        )
    except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
        raise WorktreeError(
            f"Could not complete {operation or Path(args[0]).stem}."
        ) from exc


def _run_tree(
    cwd: Path, args: list[str], env: dict[str, str], timeout: float
) -> subprocess.CompletedProcess[bytes]:
    with subprocess.Popen(
        args,
        cwd=cwd,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        start_new_session=os.name != "nt",
        creationflags=0x00000004 if os.name == "nt" else 0,  # CREATE_SUSPENDED
    ) as child:
        if os.name == "nt":
            stdout, stderr = _communicate_job(child, timeout)
        else:
            try:
                stdout, stderr = child.communicate(timeout=timeout)
            except BaseException:
                with suppress(ProcessLookupError):
                    os.killpg(child.pid, signal.SIGKILL)
                raise
        return subprocess.CompletedProcess(args, child.returncode, stdout, stderr)


def _communicate_job(
    child: subprocess.Popen[bytes], timeout: float
) -> tuple[bytes, bytes]:
    windll = cast("type[ctypes.CDLL]", vars(ctypes)["WinDLL"])
    kernel = windll("kernel32", use_last_error=True)
    create = kernel.CreateJobObjectW
    create.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p]
    create.restype = ctypes.c_void_p
    open_process = kernel.OpenProcess
    open_process.argtypes = [ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong]
    open_process.restype = ctypes.c_void_p
    assign = kernel.AssignProcessToJobObject
    assign.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    assign.restype = ctypes.c_int
    terminate = kernel.TerminateJobObject
    terminate.argtypes = [ctypes.c_void_p, ctypes.c_uint]
    terminate.restype = ctypes.c_int
    close = kernel.CloseHandle
    close.argtypes = [ctypes.c_void_p]
    close.restype = ctypes.c_int
    resume = windll("ntdll").NtResumeProcess
    resume.argtypes = [ctypes.c_void_p]
    resume.restype = ctypes.c_long

    job = cast("int | None", create(None, None))
    process = cast("int | None", open_process(0x0901, False, child.pid))
    try:
        if not job or not process or not assign(job, process) or resume(process):
            raise OSError("Could not start Git in a Windows job.")
        return child.communicate(timeout=timeout)
    except BaseException:
        if job:
            terminate(job, 1)
        child.kill()
        raise
    finally:
        if process:
            close(process)
        if job:
            close(job)


def decode(value: bytes) -> str:
    return os.fsdecode(value)
