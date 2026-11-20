# Copyright 2026 The MathWorks, Inc.
"""This file tests methods present in matlab_proxy/util/mwi/exceptions.py"""

import logging

import pytest

from matlab_proxy.util.mwi.exceptions import AppError, log_error


@pytest.mark.parametrize(
    "message, expected",
    [
        ("Something failed.", "Something failed.\nline 1\nline 2"),
        (None, "An Exception was raised:\nline 1\nline 2"),
    ],
    ids=["with message", "without message"],
)
def test_log_error_includes_logs(caplog, message, expected):
    """Test that log_error logs the error logs along with the message."""
    logger = logging.getLogger("test_log_error")

    with caplog.at_level(logging.ERROR, logger="test_log_error"):
        log_error(logger, AppError(message, logs=["line 1", "line 2"]))

    assert caplog.records[-1].getMessage() == expected
