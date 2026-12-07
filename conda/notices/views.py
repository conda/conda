# Copyright (C) 2012 Anaconda, Inc
# SPDX-License-Identifier: BSD-3-Clause
"""Handles all display/view logic."""

from __future__ import annotations

import shutil
import textwrap
from typing import TYPE_CHECKING

from ..deprecations import deprecated

if TYPE_CHECKING:
    from collections.abc import Sequence

    from .types import ChannelNotice


def format_notices(channel_notices: Sequence[ChannelNotice]) -> str:
    """
    Format channel notices grouped by channel.

    Args:
        channel_notices: A sequence of ChannelNotice objects.
    """
    parts = []
    current_channel = None
    for channel_notice in channel_notices:
        if current_channel != channel_notice.channel_name:
            parts.append("\n")
            parts.append(
                f'Channel "{channel_notice.channel_name}" has the following notices:\n'
            )
            current_channel = channel_notice.channel_name
        parts.append(format_notice_message(channel_notice))
        parts.append("\n")
    return "".join(parts)


def format_notice_message(notice: ChannelNotice, indent: str = "  ") -> str:
    """Format a single channel notice, including a trailing newline."""
    timestamp = f"{notice.created_at:%c}" if notice.created_at else ""

    level = f"[{notice.level}] -- {timestamp}"

    terminal_width = shutil.get_terminal_size().columns
    if terminal_width <= 0:
        terminal_width = 80

    message = str(notice.message)
    wrapped_message = "\n".join(
        textwrap.fill(
            line,
            width=terminal_width,
            initial_indent=indent,
            subsequent_indent=indent,
            break_on_hyphens=False,
        )
        for line in message.split("\n")
    )

    return f"{indent}{level}\n{wrapped_message}\n"


def format_more_notices_message(notices_not_shown: int) -> str:
    """Format the "more messages" hint, or an empty string if nothing is hidden."""
    if notices_not_shown <= 0:
        return ""
    if notices_not_shown > 1:
        msg = f"There are {notices_not_shown} more messages. To retrieve them run:\n\n"
    else:
        msg = f"There is {notices_not_shown} more message. To retrieve it run:\n\n"
    return f"{msg}conda notices\n\n"


@deprecated(
    "27.3",
    "27.9",
    addendum="Send a `NoticesEvent` with `conda.reporters.get_reporter().send()` instead.",
)
def print_notices(channel_notices: Sequence[ChannelNotice]):
    """
    Accepts a list of channel notice responses and prints a display.

    Args:
        channel_notices: A sequence of ChannelNotice objects.
    """
    from ..plugins.reporter_backends.events import NoticesEvent
    from ..reporters import get_reporter

    get_reporter().send(NoticesEvent(channel_notices=tuple(channel_notices)))


@deprecated(
    "27.3",
    "27.9",
    addendum="Use `conda.notices.views.format_notice_message` instead.",
)
def print_notice_message(notice: ChannelNotice, indent: str = "  ") -> None:
    """Prints a single channel notice."""
    print(format_notice_message(notice, indent), end="")


@deprecated(
    "27.3",
    "27.9",
    addendum="Send a `NoticesEvent` with `conda.reporters.get_reporter().send()` instead.",
)
def print_more_notices_message(
    total_notices: int, displayed_notices: int, viewed_notices: int
) -> None:
    """Conditionally shows a message informing users how many more message there are."""
    print(
        format_more_notices_message(total_notices - viewed_notices - displayed_notices),
        end="",
    )
