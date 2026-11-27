import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from providers import subprocess_manager
from providers.subprocess_manager import CLIProcess, ProcessError, run


def python(code, *args):
    return [sys.executable, '-c', code, *args]


def alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    # An exited process waiting to be reaped is not running.
    try:
        with open(f'/proc/{pid}/stat') as handle:
            return handle.read().rsplit(')', 1)[1].split()[0] != 'Z'
    except OSError:
        return True


class SubprocessTests(unittest.TestCase):
    def test_output_is_captured_separately(self):
        code, out, err = run(python('import sys; print("out"); print("err", file=sys.stderr); sys.exit(4)'))
        self.assertEqual((code, out, err.strip()), (4, 'out', 'err'))

    def test_large_multiline_unicode_input_and_output(self):
        text = ('héllo 👋\n' * 100000).rstrip('\n')
        code, out, _ = run(python('import sys; sys.stdout.buffer.write(sys.stdin.buffer.read())'), stdin_text=text)
        self.assertEqual((code, out), (0, text))

    def test_arguments_are_not_interpreted_by_a_shell(self):
        marker = os.path.join(tempfile.gettempdir(), f'brexna-injection-{os.getpid()}')
        argument = f'; touch {marker} $(touch {marker}) `touch {marker}`'
        _, out, _ = run(python('import sys; print(sys.argv[1])', argument))
        self.assertEqual(out, argument)
        self.assertFalse(os.path.exists(marker))

    def test_shell_is_never_used(self):
        real = subprocess.Popen
        with patch.object(subprocess_manager.subprocess, 'Popen', side_effect=real) as popen:
            run(python('pass'))
        self.assertIs(popen.call_args.kwargs['shell'], False)

    def test_missing_executable(self):
        with self.assertRaises(ProcessError) as caught:
            run(['/definitely/not/here'])
        self.assertEqual(caught.exception.kind, 'not_found')

    @unittest.skipIf(os.name == 'nt', 'POSIX permissions')
    def test_permission_denied(self):
        with tempfile.NamedTemporaryFile() as handle:
            with self.assertRaises(ProcessError) as caught:
                run([handle.name])
        self.assertEqual(caught.exception.kind, 'permission')

    @unittest.skipIf(os.name == 'nt', 'Uses POSIX process checks')
    def check_tree_is_killed(self, expected, **options):
        code = ('import subprocess, sys, time;'
                'child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"]);'
                'print(child.pid, flush=True); time.sleep(60)')
        process = CLIProcess(python(code), **options)
        pids = []
        with self.assertRaises(ProcessError) as caught:
            for line in process.lines(heartbeat=0.1):
                if line:
                    pids.append(int(line))
                    if expected == 'cancelled':
                        process.cancel.set()
        self.assertEqual(caught.exception.kind, expected)
        self.assertFalse(alive(process.process.pid))
        time.sleep(0.1)
        self.assertFalse(alive(pids[0]))

    def test_timeout_kills_the_process_tree(self):
        self.check_tree_is_killed('timeout', timeout=2)

    def test_cancellation_kills_the_process_tree(self):
        self.check_tree_is_killed('cancelled', timeout=30)

    def test_already_cancelled_requests_never_start(self):
        cancel = threading.Event()
        cancel.set()
        with patch.object(subprocess_manager.subprocess, 'Popen') as popen, self.assertRaises(ProcessError):
            list(CLIProcess(python('pass'), cancel=cancel).lines())
        popen.assert_not_called()

    @unittest.skipIf(os.name == 'nt', 'Uses POSIX process checks')
    def test_orphaned_children_are_cleaned_after_exit(self):
        code = ('import subprocess, sys;'
                'child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"]);'
                'print(child.pid, flush=True)')
        started = time.monotonic()
        returncode, out, _ = run(python(code), timeout=30)
        self.assertEqual(returncode, 0)
        self.assertLess(time.monotonic() - started, 10)
        time.sleep(0.1)
        self.assertFalse(alive(int(out)))

    def test_excessive_output_is_stopped(self):
        process = CLIProcess(python('while True: print("x" * 10000)'), max_output=100000, timeout=20)
        with self.assertRaises(ProcessError) as caught:
            list(process.lines())
        self.assertEqual(caught.exception.kind, 'output_limit')

    def test_stderr_is_bounded(self):
        _, _, err = run(python('import sys; sys.stderr.write("x" * 1000000)'))
        self.assertLessEqual(len(err), subprocess_manager.MAX_STDERR_BYTES)


if __name__ == '__main__':
    unittest.main()
