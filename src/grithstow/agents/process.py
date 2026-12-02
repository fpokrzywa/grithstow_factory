import os
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Generator
from contextlib import ExitStack, contextmanager, suppress
from dataclasses import dataclass
from pathlib import Path
from typing import IO

from . import windows

_OUTPUT_LIMIT = 4 * 1024 * 1024
# The supervisor's stdin is owned by the host, so even an abrupt host exit closes it.
_GATED_EXEC = """
import os, sys
fd = int(sys.argv[1])
start = os.read(fd, 1)
os.close(fd)
if start:
    os.execv(sys.argv[2], sys.argv[2:])
"""
_WATCHDOG = """
import os, signal, sys
if not sys.stdin.buffer.read(1):
    try:
        os.killpg(int(sys.argv[1]), signal.SIGKILL)
    except ProcessLookupError:
        pass
"""


@dataclass(frozen=True, slots=True)
class Capture:
    stdout: bytes
    stderr: bytes
    exit_code: int
    timed_out: bool
    overflow: bool
    io_failed: bool


def start_time(pid: int) -> str | None:
    if pid <= 1:
        return None
    if sys.platform == "win32":
        return windows.start_time(pid)
    try:
        fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
        boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    except (FileNotFoundError, ProcessLookupError):
        return None
    return f"linux:{boot}:{fields[19]}" if fields[0] != "Z" else None


def stop_orphan(pid: int, stamp: str) -> None:
    if pid <= 1:
        return
    if sys.platform == "win32":
        windows.stop_orphan(pid, stamp)
        return
    with suppress(ProcessLookupError):
        owns_group = os.getpgid(pid) == pid and pid != os.getpgrp()
        if start_time(pid) != stamp:
            return
        if owns_group:
            os.killpg(pid, signal.SIGKILL)
        else:
            os.kill(pid, signal.SIGKILL)
        deadline = time.monotonic() + 5
        while start_time(pid) == stamp:
            if time.monotonic() >= deadline:
                raise OSError("Could not stop the recorded agent.")
            time.sleep(0.02)


@contextmanager
def _process_group(pid: int) -> Generator[None]:
    if sys.platform == "win32":
        raise OSError("Process groups require POSIX.")
    supervisor: subprocess.Popen[bytes] | None = None
    try:
        supervisor = subprocess.Popen(
            [sys.executable, "-I", "-S", "-c", _WATCHDOG, str(pid)],
            env={},
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        yield
    finally:
        try:
            with suppress(ProcessLookupError):
                os.killpg(pid, signal.SIGKILL)
        finally:
            if supervisor is not None:
                assert supervisor.stdin is not None
                with suppress(BrokenPipeError), supervisor.stdin:
                    supervisor.stdin.write(b"x")
                supervisor.wait()


def _read(pipe: IO[bytes], output: bytearray, overflow: threading.Event) -> None:
    while chunk := pipe.read(65536):
        remaining = _OUTPUT_LIMIT - len(output)
        output.extend(chunk[:remaining])
        if len(chunk) > remaining:
            overflow.set()
            return


def _write(pipe: IO[bytes], prompt: bytes) -> None:
    with suppress(BrokenPipeError), pipe:
        remaining = memoryview(prompt)
        while remaining:
            count = pipe.write(remaining)
            if not count:
                raise OSError("Could not write the agent prompt.")
            remaining = remaining[count:]


def capture(
    argv: list[str],
    cwd: Path,
    env: dict[str, str],
    prompt: bytes,
    timeout: int,
    record: Callable[[int, str], None],
) -> Capture:
    is_windows = sys.platform == "win32"
    command: str | list[str] = argv
    application: str | None = None
    if is_windows and Path(argv[0]).suffix.lower() in {".cmd", ".bat"}:
        application = str(Path(env["SYSTEMROOT"]) / "System32" / "cmd.exe")
        command = f'{subprocess.list2cmdline([application])} /d /s /v:off /c "{subprocess.list2cmdline(argv)}"'
    deadline = time.monotonic() + timeout
    stdout, stderr = bytearray(), bytearray()
    overflow, failed = threading.Event(), threading.Event()
    threads: list[threading.Thread] = []

    def start(action: Callable[[], None]) -> None:
        def communicate() -> None:
            try:
                action()
            except OSError:
                failed.set()

        thread = threading.Thread(target=communicate, daemon=True)
        thread.start()
        threads.append(thread)

    with ExitStack() as resources:
        inherited: tuple[int, ...] = ()
        gate_read: IO[bytes] | None = None
        gate: IO[bytes] | None = None
        if not is_windows:
            read_fd, write_fd = os.pipe()
            gate_read = resources.enter_context(os.fdopen(read_fd, "rb", buffering=0))
            gate = resources.enter_context(os.fdopen(write_fd, "wb", buffering=0))
            inherited = (gate_read.fileno(),)
            command = [
                sys.executable,
                "-I",
                "-S",
                "-c",
                _GATED_EXEC,
                str(read_fd),
                *argv,
            ]
        worker: subprocess.Popen[bytes] = subprocess.Popen(
            command,
            executable=application,
            cwd=cwd,
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            bufsize=0,
            pass_fds=inherited,
            start_new_session=not is_windows,
            creationflags=4 if is_windows else 0,  # CREATE_SUSPENDED
        )
        child = resources.enter_context(worker)
        if gate_read is not None:
            gate_read.close()
        assert (
            child.stdin is not None
            and child.stdout is not None
            and child.stderr is not None
        )
        stdin, out, err = child.stdin, child.stdout, child.stderr
        timed_out = False
        try:

            def record_child() -> None:
                stamp = start_time(child.pid)
                if stamp is None:
                    raise OSError("Could not identify the agent process.")
                record(child.pid, stamp)

            job = (
                windows.job(child.pid, record_child)
                if is_windows
                else _process_group(child.pid)
            )
            with job:
                if gate is not None:
                    record_child()
                    gate.write(b"x")
                    gate.close()
                start(lambda: _read(out, stdout, overflow))
                start(lambda: _read(err, stderr, overflow))
                start(lambda: _write(stdin, prompt))
                while not overflow.is_set() and not failed.is_set():
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        timed_out = True
                        break
                    # Leave the POSIX group leader unreaped until group cleanup.
                    if sys.platform == "win32":
                        try:
                            child.wait(timeout=min(remaining, 0.05))
                        except subprocess.TimeoutExpired:
                            continue
                        break
                    info = os.waitid(
                        os.P_PID, child.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT
                    )
                    if info is not None and info.si_pid:
                        break
                    time.sleep(min(remaining, 0.02))
        finally:
            if is_windows and child.returncode is None:
                child.kill()
            exit_code = child.wait()
            for thread in threads:
                thread.join(timeout=2)
                if thread.is_alive():
                    failed.set()
        return Capture(
            bytes(stdout),
            bytes(stderr),
            exit_code,
            timed_out,
            overflow.is_set(),
            failed.is_set(),
        )
