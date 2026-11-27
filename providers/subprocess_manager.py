"""Safe execution of AI CLI processes.

Commands are always argument arrays (never a shell), output is bounded, and the
whole process tree is terminated on timeout, cancellation or error.
"""
import atexit
import os
import queue
import signal
import subprocess
import threading
import time

WINDOWS = os.name == 'nt'
MAX_OUTPUT_BYTES = 8 * 1024 * 1024
MAX_LINE_BYTES = 2 * 1024 * 1024
MAX_STDERR_BYTES = 64 * 1024
EXIT_GRACE_SECONDS = 2.0

_active = set()
_active_lock = threading.Lock()


class ProcessError(Exception):
    """kind is one of: not_found, permission, os_error, timeout, cancelled, output_limit."""

    def __init__(self, kind):
        super().__init__(kind)
        self.kind = kind


def _spawn_options():
    if WINDOWS:
        return {'creationflags': subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW}
    return {'start_new_session': True}


def kill_tree(process):
    """Terminate a process started by this module, including its children."""
    if WINDOWS:
        if process.poll() is None:
            try:
                subprocess.run(['taskkill', '/T', '/F', '/PID', str(process.pid)], capture_output=True,
                               timeout=10, creationflags=subprocess.CREATE_NO_WINDOW)
            except (OSError, subprocess.SubprocessError):
                pass
    else:
        # The child leads its own process group, which outlives it while children remain.
        for signum, wait in ((signal.SIGTERM, 1.0), (signal.SIGKILL, 0)):
            try:
                os.killpg(process.pid, signum)
            except (ProcessLookupError, PermissionError):
                break
            deadline = time.monotonic() + wait
            while time.monotonic() < deadline:
                process.poll()
                try:
                    os.killpg(process.pid, 0)
                except (ProcessLookupError, PermissionError):
                    break
                time.sleep(0.02)
    if process.poll() is None:
        process.kill()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        pass


@atexit.register
def kill_all():
    with _active_lock:
        processes = list(_active)
    for process in processes:
        kill_tree(process)


class CLIProcess:
    """One CLI invocation. Iterate over lines(), then read returncode and stderr."""

    def __init__(self, argv, *, stdin_text='', env=None, cwd=None, timeout=180,
                 cancel=None, max_output=MAX_OUTPUT_BYTES):
        self.argv = [str(part) for part in argv]
        self.stdin_text = stdin_text
        self.env = env
        self.cwd = cwd
        self.timeout = timeout
        self.cancel = cancel or threading.Event()
        self.max_output = max_output
        self.returncode = None
        self.process = None
        self._stderr = bytearray()

    @property
    def stderr(self):
        return self._stderr.decode('utf-8', 'replace')

    def lines(self, heartbeat=1.0):
        """Yield stdout lines as text, and None whenever the process has been quiet for a while."""
        if self.cancel.is_set():
            raise ProcessError('cancelled')
        try:
            process = subprocess.Popen(
                self.argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                env=self.env, cwd=self.cwd, shell=False, **_spawn_options())
        except FileNotFoundError:
            raise ProcessError('not_found') from None
        except PermissionError:
            raise ProcessError('permission') from None
        except (OSError, ValueError):
            raise ProcessError('os_error') from None
        self.process = process
        with _active_lock:
            _active.add(process)
        output = queue.Queue(maxsize=256)
        stop = threading.Event()

        def put(item):
            while not stop.is_set():
                try:
                    output.put(item, timeout=0.1)
                    return True
                except queue.Full:
                    continue
            return False

        def read_stdout():
            try:
                while True:
                    line = process.stdout.readline(MAX_LINE_BYTES + 1)
                    if not line or not put(line):
                        break
            except (OSError, ValueError):
                pass
            put(b'')

        def read_stderr():
            try:
                while True:
                    chunk = process.stderr.read1(4096)
                    if not chunk:
                        break
                    self._stderr.extend(chunk)
                    del self._stderr[:-MAX_STDERR_BYTES]
            except (OSError, ValueError):
                pass

        def write_stdin():
            try:
                process.stdin.write(self.stdin_text.encode('utf-8', 'replace'))
            except (OSError, ValueError):
                pass
            finally:
                try:
                    process.stdin.close()
                except (OSError, ValueError):
                    pass

        threads = [threading.Thread(target=target, daemon=True)
                   for target in (read_stdout, read_stderr, write_stdin)]
        for thread in threads:
            thread.start()
        deadline = time.monotonic() + self.timeout
        quiet_since = time.monotonic()
        exited_at = None
        total = 0
        try:
            while True:
                now = time.monotonic()
                if self.cancel.is_set():
                    raise ProcessError('cancelled')
                if now >= deadline:
                    raise ProcessError('timeout')
                if process.poll() is not None:
                    exited_at = exited_at or now
                    # A lingering grandchild may hold the pipe open after the CLI has exited.
                    if now - exited_at > EXIT_GRACE_SECONDS and output.empty():
                        break
                try:
                    line = output.get(timeout=0.05)
                except queue.Empty:
                    if now - quiet_since >= heartbeat:
                        quiet_since = now
                        yield None
                    continue
                if not line:
                    break
                total += len(line)
                if total > self.max_output or len(line) > MAX_LINE_BYTES:
                    raise ProcessError('output_limit')
                quiet_since = time.monotonic()
                yield line.decode('utf-8', 'replace').rstrip('\r\n')
            while process.poll() is None:
                if self.cancel.is_set():
                    raise ProcessError('cancelled')
                if time.monotonic() >= deadline:
                    raise ProcessError('timeout')
                time.sleep(0.02)
            self.returncode = process.returncode
        finally:
            stop.set()
            kill_tree(process)
            for thread in threads:
                thread.join(timeout=2)
            for pipe, thread in ((process.stdout, threads[0]), (process.stderr, threads[1])):
                if not thread.is_alive():
                    pipe.close()
            with _active_lock:
                _active.discard(process)


def run(argv, *, env=None, cwd=None, timeout=20, stdin_text=''):
    """Run a short probe command and return (returncode, stdout, stderr)."""
    process = CLIProcess(argv, env=env, cwd=cwd, timeout=timeout, stdin_text=stdin_text)
    lines = [line for line in process.lines() if line is not None]
    return process.returncode, '\n'.join(lines), process.stderr
