# Copyright (C) 2012 Anaconda, Inc
# SPDX-License-Identifier: BSD-3-Clause
import os
import signal
import subprocess
import sys
import threading
import time
from textwrap import dedent

import pytest
from pytest import CaptureFixture

from conda.common.compat import on_win
from conda.gateways.subprocess import subprocess_call, subprocess_call_with_clean_env

_SIGNAL_READY_ENV = "CONDA_TEST_SIGNAL_READY_FILE"

_SIGNAL_HANDLER_SCRIPT = dedent("""
    import os
    import signal
    import sys
    import time

    def signal_handler(signum, frame):
        sys.stdout.write(f'child_received:{signum}\\n')
        sys.stdout.flush()
        sys.exit(0)

    signal.signal(signal.SIGINT, signal_handler)
    signal.signal(signal.SIGTERM, signal_handler)

    ready_file = os.environ.get("CONDA_TEST_SIGNAL_READY_FILE")
    if ready_file:
        with open(ready_file, "w") as handle:
            handle.write("ready")

    sys.stdout.write(f'child_ready:{os.getpid()}\\n')
    sys.stdout.flush()

    time.sleep(5)
""")


def test_subprocess_call_without_capture_output(capfd: CaptureFixture):
    resp = subprocess_call(
        (
            'python -c "'
            "import sys, time; "
            "sys.stdout.write('1\\n'); "
            "sys.stderr.write('2\\n'); "
            "time.sleep(.3); "
            "sys.stdout.write('end\\n')"
            '"'
        ),
        capture_output=False,
    )

    stdout, stderr = capfd.readouterr()
    assert stdout.replace("\r\n", "\n") == "1\nend\n"
    assert stderr.replace("\r\n", "\n") == "2\n"
    assert resp.rc == 0


def test_subprocess_call_with_capture_output():
    resp = subprocess_call(
        (
            'python -c "'
            "import sys, time; "
            "sys.stdout.write('1\\n'); "
            "sys.stderr.write('2\\n'); "
            "time.sleep(.3); "
            "number = int(input('number=')); "
            "sys.stdout.write(f'{number * 2}\\n'); "
            "sys.stdout.write('end\\n')"
            '"'
        ),
        stdin="4",
        capture_output=True,
    )

    assert resp.stdout.replace("\r\n", "\n") == "1\nnumber=8\nend\n"
    assert resp.stderr.replace("\r\n", "\n") == "2\n"
    assert resp.rc == 0


def test_subprocess_call_with_clean_env_deprecated():
    with pytest.deprecated_call():
        subprocess_call_with_clean_env('python -c "pass"')


@pytest.mark.skipif(on_win, reason="signals are not forwarded on Windows")
def test_subprocess_call_forwards_interrupt_signals(tmp_path):
    """Test that interrupt signals are forwarded to subprocess groups."""
    script = _SIGNAL_HANDLER_SCRIPT
    ready_file = tmp_path / "ready"
    env = os.environ.copy()
    env[_SIGNAL_READY_ENV] = str(ready_file)

    result: dict = {"response": None, "exception": None, "signal_error": None}

    def send_signal():
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            if ready_file.exists():
                try:
                    os.kill(os.getpid(), signal.SIGTERM)
                except Exception as e:
                    result["signal_error"] = e
                return
            time.sleep(0.05)
        result["signal_error"] = RuntimeError("subprocess did not signal readiness")

    signal_thread = threading.Thread(target=send_signal)
    signal_thread.start()

    try:
        result["response"] = subprocess_call(
            ["python", "-c", script],
            env=env,
            capture_output=True,
            raise_on_error=False,
            forward_signals=True,
        )
    except Exception as e:
        result["exception"] = e
    finally:
        signal_thread.join(timeout=5)

    assert result["exception"] is None
    assert result["signal_error"] is None
    assert not signal_thread.is_alive()
    assert result["response"] is not None
    assert "child_ready:" in result["response"].stdout
    assert "child_received:" in result["response"].stdout


@pytest.mark.skipif(on_win, reason="process groups work differently on Windows")
@pytest.mark.parametrize("forward_signals", [True, False])
def test_subprocess_call_process_group(forward_signals: bool):
    """Test that the subprocess only gets its own process group on request."""
    resp = subprocess_call(
        [sys.executable, "-c", "import os; print(os.getpgrp(), os.getsid(0))"],
        forward_signals=forward_signals,
    )
    pgid, sid = map(int, resp.stdout.split())
    assert (pgid != os.getpgrp()) is forward_signals
    assert sid == os.getsid(0)


@pytest.mark.skipif(on_win, reason="Windows has no controlling terminals")
def test_subprocess_call_hands_over_terminal():
    """Test that the subprocess is the foreground job of the terminal while it runs."""
    import pty

    child = dedent("""
        import os
        import time
        fd = os.open("/dev/tty", os.O_RDWR)
        # the terminal is handed over right after this process is started
        deadline = time.monotonic() + 5
        while os.tcgetpgrp(fd) != os.getpgrp() and time.monotonic() < deadline:
            time.sleep(0.05)
        print("child_foreground:", os.tcgetpgrp(fd) == os.getpgrp())
    """)
    parent = dedent(f"""
        import fcntl
        import os
        import sys
        import termios
        from conda.gateways.subprocess import subprocess_call
        # make the pseudo-terminal the controlling terminal of this session
        fcntl.ioctl(0, termios.TIOCSCTTY, 0)
        subprocess_call(
            [sys.executable, "-c", {child!r}],
            capture_output=False,
            forward_signals=True,
        )
        print("parent_foreground:", os.tcgetpgrp(0) == os.getpgrp())
    """)

    # run this in a new session, without forking the multi-threaded test process
    controller, terminal = pty.openpty()
    try:
        result = subprocess.run(
            [sys.executable, "-c", parent],
            stdin=terminal,
            capture_output=True,
            text=True,
            start_new_session=True,
            timeout=60,
        )
    finally:
        os.close(controller)
        os.close(terminal)

    assert "child_foreground: True" in result.stdout, result.stderr
    assert "parent_foreground: True" in result.stdout, result.stderr
