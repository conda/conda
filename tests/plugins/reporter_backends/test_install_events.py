# Copyright (C) 2012 Anaconda, Inc
# SPDX-License-Identifier: BSD-3-Clause
from __future__ import annotations

import pytest

from conda.core.link import ChangeReport, format_transaction_summary
from conda.models.match_spec import MatchSpec
from conda.models.records import PackageRecord
from conda.plugins.reporter_backends.console import ConsoleReporterRenderer
from conda.plugins.reporter_backends.events import (
    NothingToDoEvent,
    PackageMessagesEvent,
    TransactionSummaryEvent,
)
from conda.plugins.reporter_backends.json import JSONReporterRenderer

PREC = PackageRecord(
    name="zlib", version="1.2.13", build="h0", build_number=0, channel="defaults"
)
SUMMARY = TransactionSummaryEvent(
    prefix="/opt/env",
    specs_to_add=(MatchSpec("zlib"),),
    new_precs={PREC.namekey: PREC},
)


def test_format_transaction_summary_matches_change_report():
    report = ChangeReport(
        "/opt/env", (), (MatchSpec("zlib"),), {}, {PREC.namekey: PREC}, {}, {}, {},
        set(), {},
    )  # fmt: skip
    assert format_transaction_summary(SUMMARY) == format_transaction_summary(report)


def test_console_transaction_summary(capsys):
    ConsoleReporterRenderer().handle(SUMMARY)
    out, err = capsys.readouterr()
    assert out == f"{format_transaction_summary(SUMMARY)}\n"
    assert "The following NEW packages will be INSTALLED" in out
    assert not err


def test_console_nothing_to_do(capsys):
    ConsoleReporterRenderer().handle(NothingToDoEvent(message="All done."))
    assert capsys.readouterr().out == "\n# All done.\n\n"


@pytest.mark.parametrize("event", [SUMMARY, NothingToDoEvent(message="x")])
def test_json_install_events_are_silent(capsys, event):
    JSONReporterRenderer().handle(event)
    assert capsys.readouterr() == ("", "")


PRE_LINK = PackageMessagesEvent(phase="pre_link", messages=(("msg.txt", "hello"),))
POST_LINK = PackageMessagesEvent(phase="post_link", messages=(("", "done"),))


@pytest.mark.parametrize(
    "event,expected",
    [
        (
            PRE_LINK,
            (
                "\n\nThe following PRELINK MESSAGES are INCLUDED:\n\n\n"
                "  File msg.txt:\n\n  hello\n\n"
            ),
        ),
        (POST_LINK, "done\n"),
    ],
)
def test_console_package_messages(capsys, event, expected):
    ConsoleReporterRenderer().handle(event)
    assert capsys.readouterr() == (expected, "")


@pytest.mark.parametrize("event", [PRE_LINK, POST_LINK])
def test_json_package_messages_go_to_stderr(capsys, event):
    JSONReporterRenderer().handle(event)
    out, err = capsys.readouterr()
    assert not out
    assert err
