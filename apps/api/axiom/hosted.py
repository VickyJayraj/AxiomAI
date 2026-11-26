"""Start the application image and supervise the co-located Vercel runner."""

import argparse
import base64
import ctypes
import errno
import os
import pwd
import signal
import socket
import subprocess
import sys
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory
from threading import Event


class SocketArgument(ctypes.Structure):
    _fields_ = [
        ("index", ctypes.c_uint),
        ("comparison", ctypes.c_int),
        ("value", ctypes.c_uint64),
        ("second_value", ctypes.c_uint64),
    ]


def block_external_network():
    """Allow Unix sockets, including socket pairs used by the asyncio event loop."""
    lib = ctypes.CDLL("libseccomp.so.2")
    lib.seccomp_init.argtypes = [ctypes.c_uint32]
    lib.seccomp_init.restype = ctypes.c_void_p
    lib.seccomp_release.argtypes = [ctypes.c_void_p]
    lib.seccomp_release.restype = None
    lib.seccomp_load.argtypes = [ctypes.c_void_p]
    lib.seccomp_syscall_resolve_name.argtypes = [ctypes.c_char_p]
    lib.seccomp_rule_add_array.argtypes = [
        ctypes.c_void_p, ctypes.c_uint32, ctypes.c_int, ctypes.c_uint, ctypes.POINTER(SocketArgument),
    ]

    allow = 0x7FFF0000
    deny = 0x00050000 | errno.EPERM
    not_unix = SocketArgument(0, 1, socket.AF_UNIX, 0)  # SCMP_CMP_NE
    context = lib.seccomp_init(allow)
    if not context:
        raise RuntimeError("Could not initialize runner network isolation")
    try:
        for name in (b"socket", b"socketpair", b"io_uring_setup", b"io_uring_enter", b"io_uring_register"):
            syscall = lib.seccomp_syscall_resolve_name(name)
            rule = ctypes.pointer(not_unix) if name in {b"socket", b"socketpair"} else None
            if syscall < 0 or lib.seccomp_rule_add_array(context, deny, syscall, int(rule is not None), rule) != 0:
                raise RuntimeError("Could not configure runner network isolation")
        status = lib.seccomp_load(context)
        if status != 0:
            raise RuntimeError(f"Could not enforce runner network isolation ({status})")
    finally:
        lib.seccomp_release(context)


def as_user(user, command):
    account = pwd.getpwnam(user)
    return [
        "/usr/bin/setpriv", f"--reuid={account.pw_uid}", f"--regid={account.pw_gid}", "--clear-groups",
        "--no-new-privs", *command,
    ]


def prepare_database_ca():
    encoded = os.environ.get("AXIOM_DATABASE_CA_B64")
    if encoded:
        certificate = base64.b64decode(encoded, validate=True)
        with NamedTemporaryFile(dir="/tmp", prefix="axiom-ca-", delete=False) as copy:
            path = Path(copy.name)
            try:
                copy.write(certificate)
                copy.flush()
                os.fchmod(copy.fileno(), 0o644)
                path.replace("/tmp/axiom-database-ca.pem")
            finally:
                path.unlink(missing_ok=True)


def serve():
    prepare_database_ca()
    command = [
        sys.executable, "-m", "uvicorn", "axiom.api:app", "--host", "0.0.0.0",
        "--port", os.environ.get("PORT", "3000"), "--no-access-log",
    ]
    if os.geteuid() == 0:
        command = as_user("axiom", command)
    os.execv(command[0], command)


def stop_process(process, timeout):
    if process is not None and process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


def supervise_worker():
    prepare_database_ca()
    stop = Event()
    for signum in (signal.SIGTERM, signal.SIGINT):
        signal.signal(signum, lambda *_: stop.set())
    with TemporaryDirectory(prefix="axiom-services-") as temp:
        runner_account = pwd.getpwnam("axiom-runner")
        os.chown(temp, runner_account.pw_uid, runner_account.pw_gid)
        os.chmod(temp, 0o750)
        address = Path(temp) / "runner.sock"
        runner = subprocess.Popen(
            as_user("axiom-runner", [sys.executable, "-m", "axiom.hosted", "runner", str(address)]),
            env={"PATH": os.defpath, "LANG": "C.UTF-8", "PYTHONUNBUFFERED": "1"},
        )
        worker = None
        try:
            for _ in range(80):
                if stop.is_set():
                    return
                if runner.poll() is not None:
                    raise RuntimeError("The isolated runner exited before startup")
                if address.is_socket():
                    break
                stop.wait(0.25)
            else:
                raise RuntimeError("The isolated runner did not start")
            worker = subprocess.Popen(
                as_user("axiom", [sys.executable, "-m", "axiom.worker"]),
                env=dict(os.environ, AXIOM_RUNNER_SOCKET=str(address)),
            )
            while not stop.wait(0.25):
                if worker.poll() is not None or runner.poll() is not None:
                    raise RuntimeError("The worker or isolated runner exited")
        finally:
            stop_process(worker, 75)
            stop_process(runner, 5)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("role", choices=("web", "worker", "runner"))
    parser.add_argument("socket_path", nargs="?")
    args = parser.parse_args()
    if args.role == "web":
        serve()
    elif args.role == "worker":
        supervise_worker()
    else:
        from uvicorn import run

        block_external_network()
        run("axiom.runner:service", uds=args.socket_path, access_log=False, limit_concurrency=6)


if __name__ == "__main__":
    main()
