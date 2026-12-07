# Copyright (C) 2012 Anaconda, Inc
# SPDX-License-Identifier: BSD-3-Clause
from __future__ import annotations

import pytest

from conda.core.link import ChangeReport, format_transaction_summary
from conda.models.match_spec import MatchSpec
from conda.models.records import PackageRecord
from conda.plugins.reporter_backends.console import ConsoleReporterRenderer
from conda.plugins.reporter_backends.events import (
    ActivationHintEvent,
    CloneInfoEvent,
    EnvironmentRemovalEvent,
    NothingToDoEvent,
    NoticesEvent,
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


def test_console_activation_hint_matches_legacy(capsys):
    from conda.auxlib.ish import dals

    ConsoleReporterRenderer().handle(ActivationHintEvent("my env"))
    legacy = dals(
        """
        #
        # To activate this environment, use
        #
        #     $ conda activate "my env"
        #
        # To deactivate an active environment, use
        #
        #     $ conda deactivate
        """
    )
    assert capsys.readouterr().out == f"{legacy}\n"


@pytest.mark.parametrize(
    "reason,expected",
    [
        ("existing", "Removing existing environment at '/opt/env'.\n"),
        ("all", "\nRemove all packages in environment /opt/env:\n\n"),
        ("empty", "No conda packages found in /opt/env.\n"),
    ],
)
def test_console_environment_removal(capsys, reason, expected):
    ConsoleReporterRenderer().handle(EnvironmentRemovalEvent("/opt/env", reason))
    assert capsys.readouterr().out == expected


@pytest.mark.parametrize(
    "event,expected",
    [
        (
            CloneInfoEvent(source="/a", destination="/b"),
            "Source:      /a\nDestination: /b\n",
        ),
        (CloneInfoEvent(packages=3, files=0), "Packages: 3\nFiles: 0\n"),
    ],
)
def test_console_clone_info(capsys, event, expected):
    ConsoleReporterRenderer().handle(event)
    assert capsys.readouterr().out == expected


@pytest.mark.parametrize(
    "event",
    [
        ActivationHintEvent("env"),
        EnvironmentRemovalEvent("/opt/env", "all"),
        CloneInfoEvent(source="/a", destination="/b"),
    ],
)
def test_json_create_remove_events_are_silent(capsys, event):
    JSONReporterRenderer().handle(event)
    assert capsys.readouterr() == ("", "")


def _notice():
    from conda.notices.types import ChannelNoticeResponse

    return ChannelNoticeResponse(
        "https://example.com/notices.json",
        "example",
        {
            "notices": [
                {
                    "id": "1",
                    "message": "hi",
                    "level": "info",
                    "created_at": "2026-01-01T00:00:00+00:00",
                    "expired_at": "2027-01-01T00:00:00+00:00",
                }
            ]
        },
    ).notices[0]


def test_console_notices(capsys):
    ConsoleReporterRenderer().handle(NoticesEvent((_notice(),), hidden_count=2))
    out = capsys.readouterr().out
    assert 'Channel "example" has the following notices:' in out
    assert "  hi\n" in out
    assert out.endswith(
        "There are 2 more messages. To retrieve them run:\n\nconda notices\n\n"
    )


def test_json_notices(capsys):
    from conda.common.serialize import json

    JSONReporterRenderer().handle(NoticesEvent((_notice(),), hidden_count=2))
    (notice,) = json.loads(capsys.readouterr().out)
    assert notice["message"] == "hi"
