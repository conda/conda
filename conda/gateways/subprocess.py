# Copyright (C) 2012 Anaconda, Inc
# SPDX-License-Identifier: BSD-3-Clause
"""Helpler functions for subprocess."""

from __future__ import annotations

import os
import signal
import sys
import threading
from collections import namedtuple
from contextlib import contextmanager, nullcontext
from logging import getLogger
from os.path import abspath
from subprocess import PIPE, CalledProcessError, Popen
from typing import TYPE_CHECKING

from .. import ACTIVE_SUBPROCESSES
from ..auxlib.compat import shlex_split_unicode
from ..auxlib.ish import dals
from ..base.context import context
from ..common.compat import encode_environment, isiterable, on_win
from ..common.constants import TRACE
from ..common.signals import INTERRUPT_SIGNALS
from ..deprecations import deprecated
from ..gateways.disk.delete import rm_rf
from ..utils import wrap_subprocess_call

if TYPE_CHECKING:
    from collections.abc import Iterator, Sequence
    from pathlib import Path

log = getLogger(__name__)
Response = namedtuple("Response", ("stdout", "stderr", "rc"))


def _format_output(command_str, cwd, rc, stdout, stderr):
    return dals(
        """
    $ %s
    ==> cwd: %s <==
    ==> exit code: %d <==
    ==> stdout <==
    %s
    ==> stderr <==
    %s
    """
    ) % (command_str, cwd, rc, stdout, stderr)


def any_subprocess(args: Sequence[str], prefix, env=None, cwd=None):
    script_caller, command_args = wrap_subprocess_call(
        context.root_prefix,
        prefix,
        context._dev,
        context.debug,
        args,
    )
    process = Popen(
        command_args,
        cwd=cwd or prefix,
        universal_newlines=False,
        stdout=PIPE,
        stderr=PIPE,
        env=env,
    )
    stdout, stderr = process.communicate()
    if script_caller is not None:
        if "CONDA_TEST_SAVE_TEMPS" not in os.environ:
            rm_rf(script_caller)
        else:
            log.warning(
                "CONDA_TEST_SAVE_TEMPS :: retaining pip run_script %s", script_caller
            )
    if hasattr(stdout, "decode"):
        stdout = stdout.decode("utf-8", errors="replace")
    if hasattr(stderr, "decode"):
        stderr = stderr.decode("utf-8", errors="replace")
    return stdout, stderr, process.returncode


class _Job:
    """A subprocess running in its own process group, managed like a shell job."""

    def __init__(self, process: Popen):
        self.process = process
        # exit code, if the subprocess was reaped by on_child() and not by Popen,
        # which reports 0 for a subprocess that it did not reap
        self.returncode: int | None = None
        self.pgid = os.getpgrp()
        self.tty: int | None = None
        self.in_foreground = False
        try:
            self.tty = os.open(os.ctermid(), os.O_RDWR | os.O_NOCTTY)
        except OSError:
            pass  # no controlling terminal

    def kill(self, signum: int) -> None:
        """Send a signal to the process group of the subprocess."""
        try:
            os.killpg(self.process.pid, signum)
        except ProcessLookupError:
            pass
        except OSError as e:
            log.debug("failed to send signal %s to %s: %r", signum, self.process.pid, e)

    def set_foreground(self, pgid: int) -> None:
        """Make a process group the foreground process group of the terminal."""
        # a background process group gets SIGTTOU for this unless it is blocked
        mask = signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGTTOU})
        try:
            os.tcsetpgrp(self.tty, pgid)
            self.in_foreground = pgid != self.pgid
        except OSError as e:
            log.debug("failed to set the foreground process group: %r", e)
        finally:
            signal.pthread_sigmask(signal.SIG_SETMASK, mask)

    def acquire(self) -> None:
        """Hand the terminal to the subprocess if conda is the foreground job."""
        if self.tty is not None:
            try:
                if os.tcgetpgrp(self.tty) == self.pgid:
                    self.set_foreground(self.process.pid)
            except OSError as e:
                log.debug("failed to get the foreground process group: %r", e)

    def resume(self) -> None:
        """Continue the subprocess after conda itself was continued."""
        self.acquire()
        self.kill(signal.SIGCONT)

    def release(self) -> None:
        """Take the terminal back from the subprocess."""
        if self.tty is not None:
            if self.in_foreground:
                self.set_foreground(self.pgid)
            os.close(self.tty)
            self.tty = None

    def on_signal(self, signum: int, frame) -> None:
        self.kill(signum)

    def on_continue(self, signum: int, frame) -> None:
        self.resume()

    def on_child(self, signum: int, frame) -> None:
        try:
            pid, status = os.waitpid(self.process.pid, os.WUNTRACED | os.WNOHANG)
        except ChildProcessError:
            return
        if not pid:
            return
        if not os.WIFSTOPPED(status):
            self.returncode = os.waitstatus_to_exitcode(status)
        elif self.tty is not None:
            # The subprocess was suspended, such as with Ctrl+Z. Suspend conda
            # too so that the invoking shell regains control of the terminal.
            if self.in_foreground:
                self.set_foreground(self.pgid)
            os.killpg(self.pgid, signal.SIGTSTP)
            # conda is running again, either because the shell continued it or
            # because it could not be suspended
            self.resume()


@contextmanager
def _forward_signals(process: Popen) -> Iterator[_Job]:
    """Forward the signals that conda receives to the process group of a subprocess.

    The subprocess also becomes the foreground job of the terminal for as long as
    conda is, which keeps Ctrl+C, Ctrl+Z, and reading from the terminal working as
    if the subprocess was started by the shell.
    """
    job = _Job(process)
    handlers = {
        **dict.fromkeys(INTERRUPT_SIGNALS, job.on_signal),
        "SIGHUP": job.on_signal,
        "SIGCONT": job.on_continue,
        "SIGCHLD": job.on_child,
    }
    previous = {}
    try:
        for name, handler in handlers.items():
            if signum := getattr(signal, name, None):
                previous[signum] = signal.signal(signum, handler)
        job.acquire()
        yield job
    finally:
        job.release()
        for signum, handler in previous.items():
            # handlers that were not installed from Python cannot be restored
            if handler is not None:
                signal.signal(signum, handler)


def subprocess_call(
    command: str | os.PathLike | Path | Sequence[str | os.PathLike | Path],
    env: dict[str, str] | None = None,
    path: str | os.PathLike | Path | None = None,
    stdin: str | None = None,
    raise_on_error: bool = True,
    capture_output: bool = True,
    *,
    forward_signals: bool = False,
):
    """This utility function should be preferred for all conda subprocessing.
    It handles multiple tricky details.

    Args:
        forward_signals: Run the subprocess in its own process group and forward
            interrupt signals received by conda to that group. This has no effect
            on Windows.
    """
    env = encode_environment(env or os.environ)
    cwd = sys.prefix if path is None else abspath(path)
    if not isiterable(command):
        command = shlex_split_unicode(command)
    try:
        command_str = os.fspath(command)
    except TypeError:
        # TypeError: command is not a str or PathLike
        command_str = " ".join(map(os.fspath, command))
    log.debug("executing>> %s", command_str)

    pipe = None
    if capture_output:
        pipe = PIPE
    elif stdin:
        raise ValueError("When passing stdin, output needs to be captured")
    else:
        stdin = None

    # signal handlers can only be installed from the main thread
    forward_signals = (
        forward_signals
        and not on_win
        and threading.current_thread() is threading.main_thread()
    )
    # a new process group, but not a new session, so that the subprocess keeps
    # its controlling terminal
    group_kwargs = {"process_group": 0} if forward_signals else {}

    # spawn subprocess
    process = Popen(
        command,
        cwd=cwd,
        stdin=pipe,
        stdout=pipe,
        stderr=pipe,
        env=env,
        text=True,  # open streams in text mode so that we don't have to decode
        errors="replace",
        **group_kwargs,
    )
    ACTIVE_SUBPROCESSES.add(process)

    try:
        with _forward_signals(process) if forward_signals else nullcontext() as job:
            # decode output, if not PIPE, stdout/stderr will be None
            stdout, stderr = process.communicate(input=stdin)
    finally:
        ACTIVE_SUBPROCESSES.discard(process)

    rc = process.returncode
    if job is not None and job.returncode is not None:
        rc = job.returncode
    if (raise_on_error and rc != 0) or log.isEnabledFor(TRACE):
        formatted_output = _format_output(command_str, cwd, rc, stdout, stderr)
    if raise_on_error and rc != 0:
        log.info(formatted_output)
        raise CalledProcessError(rc, command, output=formatted_output)
    if log.isEnabledFor(TRACE):
        log.log(TRACE, formatted_output)

    return Response(stdout, stderr, int(rc))


@deprecated("27.3", "27.9")
def _subprocess_clean_env(env, clean_python=True, clean_conda=True):
    dels = []
    if clean_python:
        dels.extend(("PYTHONPATH", "PYTHONHOME"))
    if clean_conda:
        dels.extend(
            ("CONDA_ROOT", "CONDA_PROMPT_MODIFIER", "CONDA_EXE", "CONDA_DEFAULT_ENV")
        )
    for key in dels:
        if key in env:
            del env[key]


@deprecated(
    "27.3",
    "27.9",
    addendum="Use `subprocess_call` with a cleaned copy of `os.environ` instead.",
)
def subprocess_call_with_clean_env(
    command,
    path=None,
    stdin=None,
    raise_on_error=True,
    clean_python=True,
    clean_conda=True,
):
    # Any of these env vars are likely to mess the whole thing up.
    # This has been seen to be the case with PYTHONPATH.
    env = os.environ.copy()
    _subprocess_clean_env(env, clean_python, clean_conda)
    # env['CONDA_DLL_SEARCH_MODIFICATION_ENABLE'] = '1'
    return subprocess_call(
        command, env=env, path=path, stdin=stdin, raise_on_error=raise_on_error
    )
