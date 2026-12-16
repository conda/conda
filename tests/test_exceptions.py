# Copyright (C) 2012 Anaconda, Inc
# SPDX-License-Identifier: BSD-3-Clause
import getpass
import json
import sys
from contextlib import nullcontext
from datetime import timedelta

import pytest
import requests
from pytest import CaptureFixture, MonkeyPatch
from pytest_mock import MockerFixture

from conda import CondaError, CondaMultiError, plugins
from conda.auxlib.collection import AttrDict
from conda.base.constants import PathConflict
from conda.base.context import context, reset_context
from conda.exceptions import (
    BasicClobberError,
    BinaryPrefixReplacementError,
    ChecksumMismatchError,
    CommandNotFoundError,
    CondaHTTPError,
    CondaKeyError,
    CondaValueError,
    DirectoryNotFoundError,
    ExceptionHandler,
    InvalidInstaller,
    KnownPackageClobberError,
    LinkError,
    LinkScriptError,
    LinkSourceNotFoundError,
    NoChannelsConfiguredError,
    PackageNotInstalledError,
    PackagesNotFoundError,
    PackagesNotFoundInChannelsError,
    PackagesNotFoundInPrefixError,
    PathNotFoundError,
    PlatformMismatchError,
    ProxyError,
    RemoveError,
    ResolvePackageNotFound,
    SharedLinkPathClobberError,
    TooManyArgumentsError,
    UnavailableInvalidChannel,
    UnknownPackageClobberError,
    UnsatisfiableError,
    conda_exception_handler,
    print_conda_exception,
)
from conda.models.match_spec import MatchSpec
from conda.models.records import PackageRecord


def _raise_helper(exception):
    raise exception


def username_not_in_post_mock(post_mock, username):
    for cal in post_mock.call_args_list:
        for call_part in cal:
            if username in str(call_part):
                return False
    return True


def test_TooManyArgumentsError(
    monkeypatch: MonkeyPatch,
    capsys: CaptureFixture,
) -> None:
    expected = 2
    received = 5
    offending_arguments = "groot"
    exc = TooManyArgumentsError(expected, received, offending_arguments)

    monkeypatch.setenv("CONDA_JSON", "yes")
    reset_context()
    assert context.json

    conda_exception_handler(_raise_helper, exc)
    stdout, stderr = capsys.readouterr()

    json_obj = json.loads(stdout)
    assert not stderr
    assert (
        json_obj["exception_type"] == "<class 'conda.exceptions.TooManyArgumentsError'>"
    )
    assert json_obj["exception_name"] == "TooManyArgumentsError"
    assert json_obj["message"] == str(exc)
    assert json_obj["error"] == repr(exc)
    assert json_obj["expected"] == 2
    assert json_obj["received"] == 5
    assert json_obj["offending_arguments"] == "groot"

    monkeypatch.setenv("CONDA_JSON", "no")
    reset_context()
    assert not context.json

    conda_exception_handler(_raise_helper, exc)
    stdout, stderr = capsys.readouterr()

    assert not stdout
    assert stderr == "\n".join(
        (
            "",
            "TooManyArgumentsError:  Got 5 arguments (g, r, o, o, t) but expected 2.",
            "",
            "",
        )
    )


def test_BasicClobberError(monkeypatch: MonkeyPatch, capsys: CaptureFixture) -> None:
    source_path = "some/path/on/goodwin.ave"
    target_path = "some/path/to/wright.st"
    exc = BasicClobberError(source_path, target_path, context)

    monkeypatch.setenv("CONDA_PATH_CONFLICT", "prevent")
    reset_context()
    assert context.path_conflict == PathConflict.prevent

    conda_exception_handler(_raise_helper, exc)
    stdout, stderr = capsys.readouterr()

    assert not stdout
    assert stderr == "\n".join(
        (
            "",
            "ClobberError: Conda was asked to clobber an existing path.",
            "  source path: some/path/on/goodwin.ave",
            "  target path: some/path/to/wright.st",
            "",
            "",
            "",
            "",
        )
    )


def test_KnownPackageClobberError(
    monkeypatch: MonkeyPatch,
    capsys: CaptureFixture,
) -> None:
    target_path = "some/where/on/goodwin.ave"
    colliding_dist_being_linked = "Groot"
    colliding_linked_dist = "Liquid"
    exc = KnownPackageClobberError(
        target_path, colliding_dist_being_linked, colliding_linked_dist, context
    )

    monkeypatch.setenv("CONDA_PATH_CONFLICT", "prevent")
    reset_context()
    assert context.path_conflict == PathConflict.prevent

    conda_exception_handler(_raise_helper, exc)
    stdout, stderr = capsys.readouterr()

    assert not stdout
    assert stderr == "\n".join(
        (
            "",
            "ClobberError: The package 'Groot' cannot be installed due to a",
            "path collision for 'some/where/on/goodwin.ave'.",
            "This path already exists in the target prefix, and it won't be removed by",
            "an uninstall action in this transaction. The path appears to be coming from",
            "the package 'Liquid', which is already installed in the prefix.",
            "",
            "",
            "",
            "",
        )
    )


def test_UnknownPackageClobberError(
    monkeypatch: MonkeyPatch,
    capsys: CaptureFixture,
) -> None:
    target_path = "siebel/center/for/c.s"
    colliding_dist_being_linked = "Groot"
    exc = UnknownPackageClobberError(target_path, colliding_dist_being_linked, context)

    monkeypatch.setenv("CONDA_PATH_CONFLICT", "prevent")
    reset_context()
    assert context.path_conflict == PathConflict.prevent

    conda_exception_handler(_raise_helper, exc)
    stdout, stderr = capsys.readouterr()

    assert not stdout
    assert stderr == "\n".join(
        (
            "",
            "ClobberError: The package 'Groot' cannot be installed due to a",
            "path collision for 'siebel/center/for/c.s'.",
            "This path already exists in the target prefix, and it won't be removed",
            "by an uninstall action in this transaction. The path is one that conda",
            "doesn't recognize. It may have been created by another package manager.",
            "",
            "",
            "",
            "",
        )
    )


def test_SharedLinkPathClobberError(
    monkeypatch: MonkeyPatch,
    capsys: CaptureFixture,
) -> None:
    target_path = "some/where/in/shampoo/banana"
    incompatible_package_dists = "Groot"
    exc = SharedLinkPathClobberError(target_path, incompatible_package_dists, context)

    monkeypatch.setenv("CONDA_PATH_CONFLICT", "prevent")
    reset_context()
    assert context.path_conflict == PathConflict.prevent

    conda_exception_handler(_raise_helper, exc)
    stdout, stderr = capsys.readouterr()

    assert not stdout
    assert stderr == "\n".join(
        (
            "",
            "ClobberError: This transaction has incompatible packages due to a shared path.",
            "  packages: G, r, o, o, t",
            "  path: 'some/where/in/shampoo/banana'",
            "",
            "",
            "",
            "",
        )
    )


def test_CondaFileNotFoundError(
    monkeypatch: MonkeyPatch,
    capsys: CaptureFixture,
) -> None:
    filename = "Groot"
    exc = PathNotFoundError(filename)

    monkeypatch.setenv("CONDA_JSON", "yes")
    reset_context()
    assert context.json

    conda_exception_handler(_raise_helper, exc)
    stdout, stderr = capsys.readouterr()

    json_obj = json.loads(stdout)
    assert not stderr
    assert json_obj["exception_type"] == "<class 'conda.exceptions.PathNotFoundError'>"
    assert json_obj["exception_name"] == "PathNotFoundError"
    assert json_obj["message"] == str(exc)
    assert json_obj["error"] == repr(exc)

    monkeypatch.setenv("CONDA_JSON", "no")
    reset_context()
    assert not context.json

    conda_exception_handler(_raise_helper, exc)
    stdout, stderr = capsys.readouterr()

    assert not stdout
    assert stderr == "\n".join(("", "PathNotFoundError: Groot", "", ""))


def test_DirectoryNotFoundError(
    monkeypatch: MonkeyPatch,
    capsys: CaptureFixture,
) -> None:
    directory = "Groot"
    exc = DirectoryNotFoundError(directory)

    monkeypatch.setenv("CONDA_JSON", "yes")
    reset_context()
    assert context.json

    conda_exception_handler(_raise_helper, exc)
    stdout, stderr = capsys.readouterr()

    json_obj = json.loads(stdout)
    assert not stderr
    assert (
        json_obj["exception_type"]
        == "<class 'conda.exceptions.DirectoryNotFoundError'>"
    )
    assert json_obj["exception_name"] == "DirectoryNotFoundError"
    assert json_obj["message"] == str(exc)
    assert json_obj["error"] == repr(exc)
    assert json_obj["path"] == "Groot"

    monkeypatch.setenv("CONDA_JSON", "no")
    reset_context()
    assert not context.json

    conda_exception_handler(_raise_helper, exc)
    stdout, stderr = capsys.readouterr()

    assert not stdout
    assert stderr == "\n".join(("", "DirectoryNotFoundError: Groot", "", ""))


def test_MD5MismatchError(monkeypatch: MonkeyPatch, capsys: CaptureFixture) -> None:
    url = "https://download.url/path/to/file.tar.bz2"
    target_full_path = "/some/path/on/disk/another-name.tar.bz2"
    expected_md5sum = "abc123"
    actual_md5sum = "deadbeef"
    exc = ChecksumMismatchError(
        url, target_full_path, "md5", expected_md5sum, actual_md5sum
    )

    monkeypatch.setenv("CONDA_JSON", "yes")
    reset_context()
    assert context.json

    conda_exception_handler(_raise_helper, exc)
    stdout, stderr = capsys.readouterr()

    json_obj = json.loads(stdout)
    assert not stderr
    assert (
        json_obj["exception_type"] == "<class 'conda.exceptions.ChecksumMismatchError'>"
    )
    assert json_obj["exception_name"] == "ChecksumMismatchError"
    assert json_obj["message"] == str(exc)
    assert json_obj["error"] == repr(exc)
    assert json_obj["url"] == url
    assert json_obj["target_full_path"] == target_full_path
    assert json_obj["expected_checksum"] == expected_md5sum
    assert json_obj["actual_checksum"] == actual_md5sum

    monkeypatch.setenv("CONDA_JSON", "no")
    reset_context()
    assert not context.json

    conda_exception_handler(_raise_helper, exc)
    stdout, stderr = capsys.readouterr()

    assert not stdout
    assert stderr == "\n".join(
        (
            "",
            "ChecksumMismatchError: Conda detected a mismatch between the expected content and downloaded content",
            "for url 'https://download.url/path/to/file.tar.bz2'.",
            "  download saved to: /some/path/on/disk/another-name.tar.bz2",
            "  expected md5: abc123",
            "  actual md5: deadbeef",
            "",
            "",
            "",
        )
    )


def test_PackageNotFoundError(monkeypatch: MonkeyPatch, capsys: CaptureFixture) -> None:
    package = "Potato"
    exc = PackagesNotFoundError((package,))

    monkeypatch.setenv("CONDA_JSON", "yes")
    reset_context()
    assert context.json

    conda_exception_handler(_raise_helper, exc)
    stdout, stderr = capsys.readouterr()

    json_obj = json.loads(stdout)
    assert not stderr
    assert (
        json_obj["exception_type"] == "<class 'conda.exceptions.PackagesNotFoundError'>"
    )
    assert json_obj["message"] == str(exc)
    assert json_obj["error"] == repr(exc)

    monkeypatch.setenv("CONDA_JSON", "no")
    reset_context()
    assert not context.json

    conda_exception_handler(_raise_helper, exc)
    stdout, stderr = capsys.readouterr()

    assert not stdout
    assert stderr == "\n".join(
        (
            "",
            "PackagesNotFoundError: The following packages were not found in the searched environments:",
            "",
            "  - Potato",
            "",
            "Cause: This request did not search any channel, so it can only match packages that are already installed.",
            "",
            "Next steps:",
            "  - (check_prefix_contents) Inspect a specific environment for package(s):",
            "      conda list -p <prefix>",
            "  - (check_system_envs) See which environments were searched:",
            "      conda info --envs",
            "  - (check_package_name) Double-check the package name and version.",
            "",
            "",
        )
    )


def test_CondaKeyError(monkeypatch: MonkeyPatch, capsys: CaptureFixture) -> None:
    key = "Potato"
    message = "Potato is not a key."
    exc = CondaKeyError(key, message)

    monkeypatch.setenv("CONDA_JSON", "yes")
    reset_context()
    assert context.json

    conda_exception_handler(_raise_helper, exc)
    stdout, stderr = capsys.readouterr()

    json_obj = json.loads(stdout)
    assert not stderr
    assert json_obj["exception_type"] == "<class 'conda.exceptions.CondaKeyError'>"
    assert json_obj["exception_name"] == "CondaKeyError"
    assert json_obj["message"] == str(exc)
    assert json_obj["error"] == repr(exc)
    assert json_obj["key"] == "Potato"

    monkeypatch.setenv("CONDA_JSON", "no")
    reset_context()
    assert not context.json

    conda_exception_handler(_raise_helper, exc)
    stdout, stderr = capsys.readouterr()

    assert not stdout
    assert stderr == "\n".join(
        ("", "CondaKeyError: 'Potato': Potato is not a key.", "", "")
    )


def test_CondaHTTPError(monkeypatch: MonkeyPatch, capsys: CaptureFixture) -> None:
    msg = "Potato"
    url = "https://download.url/path/to/Potato.tar.gz"
    status_code = "Potato"
    reason = "COULD NOT CONNECT"
    elapsed_time = 1.24
    exc = CondaHTTPError(msg, url, status_code, reason, elapsed_time)

    monkeypatch.setenv("CONDA_JSON", "yes")
    reset_context()
    assert context.json

    conda_exception_handler(_raise_helper, exc)
    stdout, stderr = capsys.readouterr()

    json_obj = json.loads(stdout)
    assert not stderr
    assert json_obj["exception_type"] == "<class 'conda.exceptions.CondaHTTPError'>"
    assert json_obj["exception_name"] == "CondaHTTPError"
    assert json_obj["message"] == str(exc)
    assert json_obj["error"] == repr(exc)
    assert json_obj["url"] == url
    assert json_obj["status_code"] == status_code
    assert json_obj["reason"] == reason
    assert json_obj["elapsed_time"] == elapsed_time

    monkeypatch.setenv("CONDA_JSON", "no")
    reset_context()
    assert not context.json

    conda_exception_handler(_raise_helper, exc)
    stdout, stderr = capsys.readouterr()

    assert not stdout
    assert stderr == "\n".join(
        (
            "",
            "CondaHTTPError: HTTP Potato COULD NOT CONNECT for url <https://download.url/path/to/Potato.tar.gz>",
            "Elapsed: 1.24",
            "",
            "Potato",
            "",
            "",
        )
    )


def test_http_error_custom_reason_code(
    monkeypatch: MonkeyPatch, capsys: CaptureFixture
) -> None:
    msg = ""
    url = "https://download.url/path/to/something.tar.gz"
    status_code = "403"
    reason = "-->>> Requested item is quarantined -->>> FOR DETAILS SEE -->>> https://someurl/foo <<<------"
    elapsed_time = 1.25
    exc = CondaHTTPError(msg, url, status_code, reason, elapsed_time)

    monkeypatch.setenv("CONDA_JSON", "yes")
    reset_context()
    assert context.json

    conda_exception_handler(_raise_helper, exc)
    stdout, stderr = capsys.readouterr()

    json_obj = json.loads(stdout)
    assert not stderr
    assert json_obj["exception_type"] == "<class 'conda.exceptions.CondaHTTPError'>"
    assert json_obj["exception_name"] == "CondaHTTPError"
    assert json_obj["message"] == str(exc)
    assert json_obj["error"] == repr(exc)
    assert json_obj["url"] == url
    assert json_obj["status_code"] == status_code
    assert json_obj["reason"] == reason
    assert json_obj["elapsed_time"] == elapsed_time

    monkeypatch.setenv("CONDA_JSON", "no")
    reset_context()
    assert not context.json

    conda_exception_handler(_raise_helper, exc)
    stdout, stderr = capsys.readouterr()

    assert not stdout
    assert stderr == "\n".join(
        (
            "",
            "CondaHTTPError: HTTP 403 -->>> Requested item is quarantined -->>> FOR DETAILS SEE -->>> https://someurl/foo <<<------ for url <https://download.url/path/to/something.tar.gz>",
            "Elapsed: 1.25",
            "",
            "",
            "",
            "",
        )
    )


def test_http_error_rfc_9457(monkeypatch: MonkeyPatch, capsys: CaptureFixture) -> None:
    msg = ""
    url = "https://download.url/path/to/something.tar.gz"
    status_code = "403"
    # in HTTP/2, reason will be empty
    reason = ""
    # in a RFC 9457 compliant response, the "detail" field is what we want to capture
    detail = "-->>> Requested item is quarantined -->>> FOR DETAILS SEE -->>> https://someurl/foo <<<------"

    # Create a mock Response object
    class MockResponse:
        def __init__(self, json_data):
            self.json_data = json_data
            self.headers = {"content-type": "application/problem+json"}

        def json(self):
            return self.json_data

    # Create the response with a detail field
    response = MockResponse({"detail": detail})

    elapsed_time = 1.26
    exc = CondaHTTPError(
        msg, url, status_code, reason, timedelta(seconds=elapsed_time), response
    )

    monkeypatch.setenv("CONDA_JSON", "yes")
    reset_context()

    conda_exception_handler(_raise_helper, exc)
    stdout, stderr = capsys.readouterr()

    json_obj = json.loads(stdout)
    assert not stderr
    assert json_obj["json"]["detail"] == detail

    monkeypatch.setenv("CONDA_JSON", "no")
    reset_context()
    assert not context.json

    conda_exception_handler(_raise_helper, exc)
    stdout, stderr = capsys.readouterr()

    assert not stdout
    assert stderr == "\n".join(
        (
            "",
            "CondaHTTPError: HTTP 403 CONNECTION FAILED for url <https://download.url/path/to/something.tar.gz>",
            "Elapsed: 00:01.260000",
            "",
            detail,
            "",
            "",
        )
    )


def test_http_error_rfc_9457_non_string_detail(
    monkeypatch: MonkeyPatch, capsys: CaptureFixture
) -> None:
    """
    CondaHTTPError should ignore 'detail' when the response is not an RFC 9457
    application/problem+json response. Frameworks such as FastAPI use 'detail'
    for non-string values (say, a list of validation error objects), so we must
    not read it unless the content type is indicative of an RFC 9457 response.
    """
    msg = ""
    url = "https://example.com/channel/linux-64/repodata.json"
    status_code = "422"
    reason = "Unprocessable Content"
    # FastAPI returns 'detail' as a list of validation error objects, not a string
    detail = [{"loc": ["path", "filename"], "msg": "value is not a valid enum member"}]

    class MockResponse:
        def __init__(self, json_data):
            self.json_data = json_data
            self.headers = {"content-type": "application/json"}

        def json(self):
            return self.json_data

    response = MockResponse({"detail": detail})
    exc = CondaHTTPError(
        msg, url, status_code, reason, timedelta(seconds=0.1), response
    )

    monkeypatch.setenv("CONDA_JSON", "no")
    reset_context()

    conda_exception_handler(_raise_helper, exc)
    stdout, stderr = capsys.readouterr()

    assert not stdout
    assert str(detail) not in stderr


@pytest.mark.parametrize(
    "error_class",
    [
        json.JSONDecodeError,
        ValueError,
        requests.exceptions.JSONDecodeError,
    ],
)
def test_non_json_response_body(error_class: type) -> None:
    """UnavailableInvalidChannel and CondaHTTPError handle non-JSON responses.

    Regression test for #16136: when simplejson is installed,
    response.json() raises requests.exceptions.JSONDecodeError which
    inherits from simplejson.JSONDecodeError (a ValueError), not from
    json.JSONDecodeError (stdlib).
    """

    class MockResponse:
        reason = "Not Found"
        headers = {}

        def json(self):
            raise error_class("bad", "", 0)

    response = MockResponse()

    exc = UnavailableInvalidChannel("test-channel", 404, response=response)
    assert exc.status_code == 404

    CondaHTTPError("msg", "https://x", 404, "Not Found", "0:01", response)


def test_CommandNotFoundError_simple(
    monkeypatch: MonkeyPatch,
    capsys: CaptureFixture,
) -> None:
    cmd = "instate"
    with pytest.deprecated_call():
        exc = CommandNotFoundError(cmd)

    monkeypatch.setenv("CONDA_JSON", "yes")
    reset_context()
    assert context.json

    conda_exception_handler(_raise_helper, exc)
    stdout, stderr = capsys.readouterr()

    json_obj = json.loads(stdout)
    assert not stderr
    assert (
        json_obj["exception_type"] == "<class 'conda.exceptions.CommandNotFoundError'>"
    )
    assert json_obj["message"] == str(exc)
    assert json_obj["error"] == repr(exc)

    monkeypatch.setenv("CONDA_JSON", "no")
    reset_context()
    assert not context.json

    conda_exception_handler(_raise_helper, exc)
    stdout, stderr = capsys.readouterr()

    assert not stdout
    assert stderr == "\n".join(
        (
            "",
            "CommandNotFoundError: No command 'conda instate'.",
            "Did you mean 'conda install'?",
            "",
            "",
        )
    )


def test_CommandNotFoundError_conda_build(
    monkeypatch: MonkeyPatch,
    capsys: CaptureFixture,
) -> None:
    cmd = "build"
    with pytest.deprecated_call():
        exc = CommandNotFoundError(cmd)

    monkeypatch.setenv("CONDA_JSON", "yes")
    reset_context()
    assert context.json

    conda_exception_handler(_raise_helper, exc)
    stdout, stderr = capsys.readouterr()

    json_obj = json.loads(stdout)
    assert not stderr
    assert (
        json_obj["exception_type"] == "<class 'conda.exceptions.CommandNotFoundError'>"
    )
    assert json_obj["message"] == str(exc)
    assert json_obj["error"] == repr(exc)

    monkeypatch.setenv("CONDA_JSON", "no")
    reset_context()
    assert not context.json

    conda_exception_handler(_raise_helper, exc)
    stdout, stderr = capsys.readouterr()

    assert not stdout
    assert stderr == "\n".join(
        (
            "",
            "CommandNotFoundError: To use 'conda build', install conda-build.",
            "",
            "",
        )
    )


def test_print_unexpected_error_message_upload_1(
    mocker: MockerFixture,
    monkeypatch: MonkeyPatch,
    capsys: CaptureFixture,
):
    """
    Test that error reports are not submitted when CONDA_REPORT_ERRORS=true.
    """
    post_mock = mocker.patch(
        "requests.post",
        side_effect=(
            AttrDict(
                headers=AttrDict(Location="somewhere.else"),
                status_code=302,
                raise_for_status=lambda: None,
            ),
            AttrDict(raise_for_status=lambda: None),
        ),
    )

    monkeypatch.setenv("CONDA_REPORT_ERRORS", "true")
    monkeypatch.setenv("CONDA_ALWAYS_YES", "false")
    monkeypatch.setenv("CONDA_JSON", "false")
    reset_context()
    with pytest.deprecated_call():
        assert context.report_errors is True
    assert not context.json
    assert not context.always_yes

    ExceptionHandler()(_raise_helper, AssertionError())
    stdout, stderr = capsys.readouterr()

    assert username_not_in_post_mock(post_mock, getpass.getuser())
    assert post_mock.call_count == 0
    assert not stdout
    assert "conda version" in stderr


def test_print_unexpected_error_message_upload_2(
    mocker: MockerFixture,
    monkeypatch: MonkeyPatch,
    capsys: CaptureFixture,
):
    """
    Test that error reports are not submitted when CONDA_ALWAYS_YES=true. Also
    test that we do not receive the error report in as a JSON when CONDA_JSON=true.
    """
    post_mock = mocker.patch(
        "requests.post",
        side_effect=(
            AttrDict(
                headers=AttrDict(Location="somewhere.else"),
                status_code=302,
                raise_for_status=lambda: None,
            ),
            AttrDict(
                headers=AttrDict(Location="somewhere.again"),
                status_code=301,
                raise_for_status=lambda: None,
            ),
            AttrDict(raise_for_status=lambda: None),
        ),
    )

    monkeypatch.setenv("CONDA_REPORT_ERRORS", "none")
    monkeypatch.setenv("CONDA_ALWAYS_YES", "true")
    monkeypatch.setenv("CONDA_JSON", "true")
    reset_context()
    with pytest.deprecated_call():
        assert context.report_errors is None
    assert context.json
    assert context.always_yes

    ExceptionHandler()(_raise_helper, AssertionError())
    stdout, stderr = capsys.readouterr()

    assert username_not_in_post_mock(post_mock, getpass.getuser())
    assert post_mock.call_count == 0
    assert len(json.loads(stdout)["conda_info"]["channels"]) >= 2
    assert not stderr


def test_print_unexpected_error_message_upload_3(
    mocker: MockerFixture,
    monkeypatch: MonkeyPatch,
    capsys: CaptureFixture,
):
    """
    Test that we no longer prompt for user confirmation since error reporting
    functionality has been removed.
    """
    post_mock = mocker.patch("requests.post")
    input_mock = mocker.patch("builtins.input")
    isatty_mock = mocker.patch("os.isatty")

    monkeypatch.setenv("CONDA_REPORT_ERRORS", "none")
    monkeypatch.setenv("CONDA_ALWAYS_YES", "false")
    monkeypatch.setenv("CONDA_JSON", "false")
    reset_context()
    with pytest.deprecated_call():
        assert context.report_errors is None
    assert not context.json
    assert not context.always_yes

    ExceptionHandler()(_raise_helper, AssertionError())
    stdout, stderr = capsys.readouterr()

    assert username_not_in_post_mock(post_mock, username=getpass.getuser())
    assert isatty_mock.call_count == 0
    assert input_mock.call_count == 0
    assert post_mock.call_count == 0
    assert not stdout
    assert "conda version" in stderr


def test_print_unexpected_error_message_opt_out_1(
    mocker: MockerFixture,
    monkeypatch: MonkeyPatch,
    capsys: CaptureFixture,
) -> None:
    """Test that error reports are not submitted when report_errors is false."""
    input_mock = mocker.patch("builtins.input")
    post_mock = mocker.patch("requests.post")

    monkeypatch.setenv("CONDA_REPORT_ERRORS", "false")
    reset_context()
    with pytest.deprecated_call():
        assert not context.report_errors

    ExceptionHandler()(_raise_helper, AssertionError())
    stdout, stderr = capsys.readouterr()

    assert input_mock.call_count == 0
    assert post_mock.call_count == 0
    assert stdout == ""
    print(stderr, file=sys.stderr)
    assert "conda version" in stderr


def test_print_unexpected_error_message_opt_out_2(
    mocker: MockerFixture,
    capsys: CaptureFixture,
) -> None:
    mocker.patch("os.isatty", return_value=True)
    input_mock = mocker.patch("builtins.input", return_value="n")
    post_mock = mocker.patch("requests.post", return_value=None)

    ExceptionHandler()(_raise_helper, AssertionError())
    stdout, stderr = capsys.readouterr()

    # Since error submission was removed, no prompts should occur
    assert input_mock.call_count == 0
    assert post_mock.call_count == 0
    assert stdout == ""
    assert "conda version" in stderr


def test_BinaryPrefixReplacementError(
    monkeypatch: MonkeyPatch,
    capsys: CaptureFixture,
) -> None:
    new_data_length = 1104
    original_data_length = 1404
    new_prefix = "some/where/on/goodwin.ave"
    path = "some/where/by/boneyard/creek"
    placeholder = "save/my/spot/in/374"
    exc = BinaryPrefixReplacementError(
        path, placeholder, new_prefix, original_data_length, new_data_length
    )

    monkeypatch.setenv("CONDA_JSON", "yes")
    reset_context()
    assert context.json

    conda_exception_handler(_raise_helper, exc)
    stdout, stderr = capsys.readouterr()

    json_obj = json.loads(stdout)
    assert not stderr
    assert (
        json_obj["exception_type"]
        == "<class 'conda.exceptions.BinaryPrefixReplacementError'>"
    )
    assert json_obj["exception_name"] == "BinaryPrefixReplacementError"
    assert json_obj["message"] == str(exc)
    assert json_obj["error"] == repr(exc)
    assert json_obj["new_data_length"] == 1104
    assert json_obj["original_data_length"] == 1404
    assert json_obj["new_prefix"] == new_prefix
    assert json_obj["path"] == path
    assert json_obj["placeholder"] == placeholder

    monkeypatch.setenv("CONDA_JSON", "no")
    reset_context()
    assert not context.json

    conda_exception_handler(_raise_helper, exc)
    stdout, stderr = capsys.readouterr()

    assert not stdout
    assert stderr == "\n".join(
        (
            "",
            "BinaryPrefixReplacementError: Refusing to replace mismatched data length in binary file.",
            "  path: some/where/by/boneyard/creek",
            "  placeholder: save/my/spot/in/374",
            "  new prefix: some/where/on/goodwin.ave",
            "  original data Length: 1404",
            "  new data length: 1104",
            "",
            "",
            "",
        )
    )


def test_RemoveError_with_guidance() -> None:
    exc = RemoveError(
        "legacy message",
        guidance={
            "summary": (summary := "Guidance summary."),
            "cause": (cause := "Root cause."),
            "hints": [
                {
                    "text": (text := "Do the thing."),
                    "hint_code": (hint_code := "do_the_thing"),
                },
            ],
        },
    )
    assert exc.guidance is not None
    assert exc.guidance.summary == summary
    assert exc.guidance.cause == cause
    assert len(exc.guidance.hints) == 1
    assert exc.guidance.hints[0].text == text
    assert exc.guidance.hints[0].hint_code == hint_code


def test_RemoveError_without_guidance() -> None:
    exc = RemoveError("legacy message")
    assert exc.guidance is None


def test_CondaError_when_init_skipped(
    monkeypatch: MonkeyPatch,
    capsys: CaptureFixture,
) -> None:
    """Subclasses that skip CondaError.__init__ must still print and dump."""

    class IncompleteCondaError(CondaError):
        def __init__(self, message: str):
            # Intentionally skip CondaError.__init__ (as some downstream
            # subclasses historically do, e.g. DependencyNeedsBuildingError).
            self.message = message

    exc = IncompleteCondaError("boom")
    assert exc.guidance is None
    assert str(exc) == "boom"
    dumped = exc.dump_map()
    assert dumped["message"] == "boom"
    assert dumped["caused_by"] == "None"
    assert "guidance" not in dumped

    monkeypatch.setenv("CONDA_JSON", "no")
    reset_context()
    print_conda_exception(exc)
    stderr = capsys.readouterr().err
    assert "IncompleteCondaError: boom" in stderr

    monkeypatch.setenv("CONDA_JSON", "yes")
    reset_context()
    print_conda_exception(exc)
    stdout = capsys.readouterr().out
    assert json.loads(stdout)["exception_name"] == "IncompleteCondaError"


def test_RemoveError_guidance_in_dump_map() -> None:
    exc = RemoveError(
        "legacy message",
        guidance={
            "summary": (summary := "Guidance summary."),
            "cause": (cause := "Root cause."),
            "hints": [
                {
                    "text": (text := "Do the thing."),
                    "hint_code": (hint_code := "do_the_thing"),
                },
            ],
        },
    )
    assert exc.dump_map()["guidance"] == {
        "summary": summary,
        "cause": cause,
        "hints": ({"text": text, "hint_code": hint_code},),
        "hint_codes": (hint_code,),
    }


def test_RemoveError_without_guidance_dump_map_no_key() -> None:
    exc = RemoveError("legacy message")
    assert "guidance" not in exc.dump_map()


def test_RemoveError_str_unchanged_with_guidance() -> None:
    """__str__ should remain the legacy message, not the guidance."""
    exc = RemoveError(
        (message := "legacy message"),
        guidance={"summary": "Guidance summary."},
    )
    assert str(exc) == message


def test_print_conda_exception_with_guidance(
    monkeypatch: MonkeyPatch,
    capsys: CaptureFixture,
) -> None:
    monkeypatch.setenv("CONDA_JSON", "no")
    reset_context()
    assert not context.json

    exc = RemoveError(
        "legacy message",
        guidance={
            "summary": (summary := "Guidance summary."),
            "cause": (cause := "Root cause."),
            "hints": [
                {
                    "text": (text := "Do the thing."),
                    "hint_code": (hint_code := "do_the_thing"),
                }
            ],
        },
    )
    print_conda_exception(exc)
    stderr = capsys.readouterr().err
    assert stderr == "\n".join(
        (
            "",
            f"RemoveError: {summary}",
            "",
            f"Cause: {cause}",
            "",
            "Next steps:",
            f"  - ({hint_code}) {text}",
            "",
            "",
        )
    )


def test_print_conda_exception_with_plugin_hints(
    monkeypatch: MonkeyPatch,
    capsys: CaptureFixture,
    plugin_manager,
) -> None:
    class PluginHints:
        @plugins.hookimpl
        def conda_error_hints(self, error):
            if isinstance(error, RemoveError):
                yield plugins.types.CondaErrorHint(
                    text="Duplicate.",
                    hint_code="do_the_thing",
                )
                yield plugins.types.CondaErrorHint(
                    text="Plugin step.",
                    hint_code="plugin_step",
                )

    plugin_manager.register(PluginHints())
    monkeypatch.setenv("CONDA_JSON", "no")
    reset_context()
    assert not context.json

    summary = "Guidance summary."
    cause = "Root cause."
    text = "Do the thing."
    exc = RemoveError(
        "legacy message",
        guidance={
            "summary": summary,
            "cause": cause,
            "hints": [
                {
                    "text": text,
                    "hint_code": "do_the_thing",
                }
            ],
        },
    )
    print_conda_exception(exc)
    stderr = capsys.readouterr().err
    assert stderr == "\n".join(
        (
            "",
            f"RemoveError: {summary}",
            "",
            f"Cause: {cause}",
            "",
            "Next steps:",
            f"  - (do_the_thing) {text}",
            "  - (plugin_step) Plugin step.",
            "",
            "",
        )
    )


def test_print_conda_exception_with_plugin_hints_json(
    monkeypatch: MonkeyPatch,
    capsys: CaptureFixture,
    plugin_manager,
) -> None:
    class PluginHints:
        @plugins.hookimpl
        def conda_error_hints(self, error):
            if isinstance(error, RemoveError):
                yield plugins.types.CondaErrorHint(
                    text="Plugin step.",
                    hint_code="plugin_step",
                )

    plugin_manager.register(PluginHints())
    monkeypatch.setenv("CONDA_JSON", "yes")
    reset_context()
    assert context.json

    exc = RemoveError(
        "legacy message",
        guidance={
            "summary": "Guidance summary.",
            "hints": [
                {
                    "text": "Do the thing.",
                    "hint_code": "do_the_thing",
                }
            ],
        },
    )
    print_conda_exception(exc)
    stdout, stderr = capsys.readouterr()
    json_obj = json.loads(stdout)
    assert not stderr
    assert json_obj["guidance"]["hints"] == [
        {"text": "Do the thing.", "hint_code": "do_the_thing"},
        {"text": "Plugin step.", "hint_code": "plugin_step"},
    ]
    assert json_obj["guidance"]["hint_codes"] == ["do_the_thing", "plugin_step"]


@pytest.mark.parametrize(
    "json_output",
    [pytest.param(False, id="terminal"), pytest.param(True, id="json")],
)
def test_PackagesNotFoundInChannelsError_plugin_hint(
    monkeypatch: MonkeyPatch,
    capsys: CaptureFixture,
    plugin_manager,
    json_output: bool,
) -> None:
    class ChannelGuidePlugin:
        @plugins.hookimpl
        def conda_error_hints(self, error):
            if isinstance(error, PackagesNotFoundInChannelsError):
                assert error.packages == ("missing-pkg",)
                assert error.channel_urls == ("https://repo.example.com",)
                yield plugins.types.CondaErrorHint(
                    text="Try installing from the recommended channel.",
                    hint_code="anaconda_channel_suggestion",
                )

    plugin_manager.register(ChannelGuidePlugin())
    monkeypatch.setenv("CONDA_JSON", "yes" if json_output else "no")
    reset_context()
    assert context.json is json_output

    exc = PackagesNotFoundInChannelsError(
        ["missing-pkg"],
        ["https://repo.example.com"],
    )
    print_conda_exception(exc)
    stdout, stderr = capsys.readouterr()
    if json_output:
        json_obj = json.loads(stdout)
        assert not stderr
        # Core guidance comes first, plugin hints are appended after it
        assert json_obj["guidance"]["hint_codes"] == [
            "check_package_name",
            "check_channel_config",
            "anaconda_channel_suggestion",
        ]
        assert json_obj["guidance"]["hints"][-1] == {
            "text": "Try installing from the recommended channel.",
            "hint_code": "anaconda_channel_suggestion",
        }
    else:
        assert not stdout
        assert "PackagesNotFoundInChannelsError:" in stderr
        assert "Next steps:" in stderr
        assert "(anaconda_channel_suggestion)" in stderr


def test_exception_observers_do_not_contribute_error_hints(
    monkeypatch: MonkeyPatch,
    capsys: CaptureFixture,
    plugin_manager,
) -> None:
    class HintReturningObserver:
        @plugins.hookimpl
        def conda_exception_observers(self):
            def observer(event):
                return plugins.types.CondaErrorHint(
                    text="Observer hint.",
                    hint_code="observer_hint",
                )

            yield plugins.types.CondaExceptionObserver(
                name="hint-returning-observer",
                hook=observer,
                watch_for={"RemoveError"},
            )

    plugin_manager.register(HintReturningObserver())
    monkeypatch.setenv("CONDA_JSON", "no")
    reset_context()
    assert not context.json

    conda_exception_handler(_raise_helper, RemoveError("legacy message"))
    stdout, stderr = capsys.readouterr()
    assert not stdout
    assert "observer_hint" not in stderr
    assert stderr == "\n".join(("", "RemoveError: legacy message", "", ""))


def test_print_conda_exception_without_guidance(
    monkeypatch: MonkeyPatch,
    capsys: CaptureFixture,
) -> None:
    monkeypatch.setenv("CONDA_JSON", "no")
    reset_context()
    assert not context.json

    exc = RemoveError(message := "legacy message")
    # Use a context manager to avoid issues with the exception_handler
    print_conda_exception(exc)
    stderr = capsys.readouterr().err
    assert stderr == "\n".join(
        (
            "",
            f"RemoveError: {message}",
            "",
            "",
        )
    )


def test_print_conda_multi_error_with_nested_guidance(
    monkeypatch: MonkeyPatch,
    capsys: CaptureFixture,
) -> None:
    """Guided nested errors must render even when wrapped in CondaMultiError."""
    monkeypatch.setenv("CONDA_JSON", "no")
    reset_context()

    exc = CondaMultiError(
        [
            RemoveError(
                "legacy message",
                guidance={
                    "summary": (summary := "Conda cannot remove itself."),
                    "cause": (cause := "Would uninstall conda with no replacement."),
                    "hints": [
                        {
                            "text": (text := "Install a specific conda version first."),
                            "hint_code": (hint_code := "install_conda_version"),
                        },
                    ],
                },
            )
        ]
    )
    assert exc.guidance is None

    print_conda_exception(exc)
    stderr = capsys.readouterr().err
    assert stderr == "\n".join(
        (
            "",
            f"RemoveError: {summary}",
            "",
            f"Cause: {cause}",
            "",
            "Next steps:",
            f"  - ({hint_code}) {text}",
            "",
            "",
        )
    )


def test_print_conda_multi_error_renders_each_nested_guidance(
    monkeypatch: MonkeyPatch,
    capsys: CaptureFixture,
) -> None:
    monkeypatch.setenv("CONDA_JSON", "no")
    reset_context()

    shared = {"text": "Use a non-base env.", "hint_code": "use_non_base_env"}
    exc = CondaMultiError(
        [
            RemoveError(
                "remove conda",
                guidance={
                    "summary": "Cannot remove conda.",
                    "hints": [
                        shared,
                        {
                            "text": "Pin a conda version.",
                            "hint_code": "install_conda_version",
                        },
                    ],
                },
            ),
            RemoveError(
                "remove python",
                guidance={
                    "summary": "Cannot remove python.",
                    "hints": [
                        shared,
                        {
                            "text": "Avoid mixing pip and conda.",
                            "hint_code": "pip_conda_mix",
                        },
                    ],
                },
            ),
        ]
    )

    print_conda_exception(exc)
    stderr = capsys.readouterr().err
    assert stderr == "\n".join(
        (
            "",
            "RemoveError: Cannot remove conda.",
            "",
            "Next steps:",
            "  - (use_non_base_env) Use a non-base env.",
            "  - (install_conda_version) Pin a conda version.",
            "",
            "RemoveError: Cannot remove python.",
            "",
            "Next steps:",
            "  - (use_non_base_env) Use a non-base env.",
            "  - (pip_conda_mix) Avoid mixing pip and conda.",
            "",
            "",
        )
    )


def test_print_conda_multi_error_json_keeps_nested_guidance_only(
    monkeypatch: MonkeyPatch,
    capsys: CaptureFixture,
) -> None:
    monkeypatch.setenv("CONDA_JSON", "yes")
    reset_context()
    assert context.json

    exc = CondaMultiError(
        [
            RemoveError(
                "legacy message",
                guidance={
                    "summary": "Conda cannot remove itself.",
                    "hints": [
                        {
                            "text": "Install a specific conda version first.",
                            "hint_code": "install_conda_version",
                        },
                    ],
                },
            )
        ]
    )
    print_conda_exception(exc)
    stdout, stderr = capsys.readouterr()
    assert not stderr
    json_obj = json.loads(stdout)
    assert json_obj["exception_name"] == "CondaMultiError"
    assert "guidance" not in json_obj
    assert json_obj["errors"][0]["guidance"]["summary"] == "Conda cannot remove itself."


def test_print_conda_multi_error_applies_plugin_hints_to_leaves(
    monkeypatch: MonkeyPatch,
    capsys: CaptureFixture,
    plugin_manager,
) -> None:
    class PluginHints:
        @plugins.hookimpl
        def conda_error_hints(self, error):
            if isinstance(error, RemoveError):
                yield plugins.types.CondaErrorHint(
                    text="Plugin step.",
                    hint_code="plugin_step",
                )
            if isinstance(error, CondaMultiError):
                yield plugins.types.CondaErrorHint(
                    text="Should not appear.",
                    hint_code="multi_hint",
                )

    plugin_manager.register(PluginHints())
    monkeypatch.setenv("CONDA_JSON", "no")
    reset_context()

    exc = CondaMultiError(
        [
            RemoveError(
                "legacy message",
                guidance={
                    "summary": "Conda cannot remove itself.",
                    "hints": [
                        {
                            "text": "Install a specific conda version first.",
                            "hint_code": "install_conda_version",
                        },
                    ],
                },
            )
        ]
    )
    print_conda_exception(exc)
    stderr = capsys.readouterr().err
    assert stderr == "\n".join(
        (
            "",
            "RemoveError: Conda cannot remove itself.",
            "",
            "Next steps:",
            "  - (install_conda_version) Install a specific conda version first.",
            "  - (plugin_step) Plugin step.",
            "",
            "",
        )
    )


def test_print_conda_multi_error_json_applies_plugin_hints_to_leaves(
    monkeypatch: MonkeyPatch,
    capsys: CaptureFixture,
    plugin_manager,
) -> None:
    class PluginHints:
        @plugins.hookimpl
        def conda_error_hints(self, error):
            if isinstance(error, RemoveError):
                yield plugins.types.CondaErrorHint(
                    text="Plugin step.",
                    hint_code="plugin_step",
                )

    plugin_manager.register(PluginHints())
    monkeypatch.setenv("CONDA_JSON", "yes")
    reset_context()

    exc = CondaMultiError(
        [
            RemoveError(
                "legacy message",
                guidance={
                    "summary": "Conda cannot remove itself.",
                    "hints": [
                        {
                            "text": "Install a specific conda version first.",
                            "hint_code": "install_conda_version",
                        },
                    ],
                },
            )
        ]
    )
    print_conda_exception(exc)
    stdout, stderr = capsys.readouterr()
    assert not stderr
    json_obj = json.loads(stdout)
    assert "guidance" not in json_obj
    assert json_obj["errors"][0]["guidance"]["hints"] == [
        {
            "text": "Install a specific conda version first.",
            "hint_code": "install_conda_version",
        },
        {"text": "Plugin step.", "hint_code": "plugin_step"},
    ]
    assert json_obj["errors"][0]["guidance"]["hint_codes"] == [
        "install_conda_version",
        "plugin_step",
    ]


def test_InvalidInstaller_with_file_guidance(
    monkeypatch: MonkeyPatch,
    capsys: CaptureFixture,
) -> None:
    monkeypatch.setenv("CONDA_JSON", "no")
    reset_context()

    exc = InvalidInstaller("pip", file="/tmp/environment.yml")
    print_conda_exception(exc)
    stderr = capsys.readouterr().err
    assert stderr == "\n".join(
        (
            "",
            "InvalidInstaller: Unable to install package for pip from environment file /tmp/environment.yml.",
            "",
            "Next steps:",
            "  - (check_available_installer) Please ensure you are requesting an available installer.",
            "",
            "",
        )
    )


def test_InvalidInstaller_without_file_guidance(
    monkeypatch: MonkeyPatch,
    capsys: CaptureFixture,
) -> None:
    monkeypatch.setenv("CONDA_JSON", "no")
    reset_context()

    exc = InvalidInstaller("npm")
    print_conda_exception(exc)
    stderr = capsys.readouterr().err
    assert stderr == "\n".join(
        (
            "",
            "InvalidInstaller: Unable to install package for npm.",
            "",
            "Next steps:",
            "  - (check_available_installer) Please ensure you are requesting an available installer.",
            "",
            "",
        )
    )


def test_PackagesNotFoundError_guidance_for_bulk_missing(
    monkeypatch: MonkeyPatch,
) -> None:
    monkeypatch.setenv("CONDA_USE_ONLY_TAR_BZ2", "false")
    reset_context()
    assert not context.use_only_tar_bz2

    pkgs = [f"pkg{i}" for i in range(5)]
    exc = PackagesNotFoundError(
        pkgs,
        channel_urls=["https://repo.anaconda.org/pkgs/main"],
    )
    assert exc.guidance is not None
    assert exc.guidance.summary == "Many packages are unavailable. Nothing was changed."
    assert exc.guidance.hints[0].hint_code == "check_package_name"
    assert exc.guidance.hints[1].hint_code == "check_channel_config"


def test_PackagesNotFoundError_guidance_for_few_packages(
    monkeypatch: MonkeyPatch,
) -> None:
    monkeypatch.setenv("CONDA_USE_ONLY_TAR_BZ2", "false")
    reset_context()
    assert not context.use_only_tar_bz2

    exc = PackagesNotFoundError(
        ["single-pkg"],
        channel_urls=["https://repo.anaconda.org/pkgs/main"],
    )
    assert exc.guidance is not None
    # No summary on purpose: the message stays the headline
    assert exc.guidance.summary is None
    assert exc.guidance.cause == (
        "conda can only find packages that a configured channel provides "
        "for your platform."
    )
    assert exc.dump_map()["guidance"]["hint_codes"] == (
        "check_package_name",
        "check_channel_config",
    )


def test_PackagesNotFoundError_few_packages_printed_output(
    monkeypatch: MonkeyPatch,
    capsys: CaptureFixture,
) -> None:
    monkeypatch.setenv("CONDA_JSON", "no")
    monkeypatch.setenv("CONDA_USE_ONLY_TAR_BZ2", "false")
    reset_context()

    exc = PackagesNotFoundError(
        ["single-pkg"],
        channel_urls=["https://repo.anaconda.org/pkgs/main"],
    )
    print_conda_exception(exc)
    stderr = capsys.readouterr().err
    # Headline is the original message, so packages and channels stay visible
    assert "single-pkg" in stderr
    assert "https://repo.anaconda.org/pkgs/main" in stderr
    assert (
        "To search for alternate channels that may provide the conda package you're "
        "looking for, navigate to https://anaconda.org and use the search bar "
        "at the top of the page.\n\n"
    ) in stderr
    assert (
        "Cause: conda can only find packages that a configured channel provides "
        "for your platform."
    ) in stderr
    assert "(check_package_name)" in stderr
    assert "(check_channel_config)" in stderr
    assert "conda config --show channels" in stderr
    assert "Traceback" not in stderr


def test_PackagesNotFoundError_guidance_without_channels() -> None:
    exc = PackagesNotFoundError(["single-pkg"])
    assert exc.guidance is not None
    # No summary on purpose: the message stays the headline
    assert exc.guidance.summary is None
    assert exc.guidance.cause == (
        "This request did not search any channel, so it can only match packages "
        "that are already installed."
    )
    assert exc.dump_map()["guidance"]["hint_codes"] == (
        "check_prefix_contents",
        "check_system_envs",
        "check_package_name",
    )


@pytest.mark.parametrize(
    "packages,expected_summary",
    [
        (
            ["single-pkg"],
            (
                "single-pkg is not available from the configured channels. "
                "Nothing was changed."
            ),
        ),
        (
            ["pkg-a", "pkg-b"],
            (
                "pkg-a, pkg-b are not available from the configured channels. "
                "Nothing was changed."
            ),
        ),
        (
            [f"pkg{i}" for i in range(5)],
            "Many packages are unavailable. Nothing was changed.",
        ),
    ],
)
def test_PackagesNotFoundInChannelsError_guidance_summary(
    packages: list[str],
    expected_summary: str,
) -> None:
    exc = PackagesNotFoundInChannelsError(
        packages,
        ["https://repo.anaconda.org/pkgs/main"],
    )
    assert exc.guidance is not None
    assert exc.guidance.summary is not None
    assert exc.guidance.summary.startswith(expected_summary)
    assert exc.dump_map()["guidance"]["summary"] == exc.guidance.summary


@pytest.mark.parametrize("count", [1, 5])
def test_PackagesNotFoundInChannelsError_dependency_chains_keep_message_headline(
    count: int,
) -> None:
    chains = ResolvePackageNotFound(
        [
            (
                MatchSpec(f"pkg{i}"),
                MatchSpec("python >=3.11,<3.12"),
                MatchSpec("libfoo"),
            )
            for i in range(count)
        ]
    )._formatted_chains

    exc = PackagesNotFoundInChannelsError(
        chains,
        ["https://repo.anaconda.org/pkgs/main"],
    )

    assert exc.guidance is not None
    assert exc.guidance.summary is None
    assert "pkg0 -> " in str(exc)


@pytest.mark.parametrize("count", [1, 5])
@pytest.mark.parametrize("use_only_tar_bz2", [True, False])
def test_PackagesNotFoundInChannelsError_terminal_and_json(
    monkeypatch: MonkeyPatch,
    capsys: CaptureFixture,
    count: int,
    use_only_tar_bz2: bool,
) -> None:
    monkeypatch.setenv("CONDA_JSON", "no")
    monkeypatch.setenv("CONDA_USE_ONLY_TAR_BZ2", str(use_only_tar_bz2))
    reset_context()

    exc = PackagesNotFoundInChannelsError(
        [f"pkg{i}" for i in range(count)],
        [
            "https://repo.anaconda.org/pkgs/main/osx-arm64",
            "https://repo.anaconda.org/pkgs/main/noarch",
        ],
    )
    print_conda_exception(exc)
    stderr = capsys.readouterr().err
    if count < 5:
        assert "pkg0 is not available from the configured channels." in stderr
    else:
        assert "Many packages are unavailable." in stderr
    assert "Nothing was changed." in stderr
    assert "Searched channels:" not in stderr
    assert "https://repo.anaconda.org/pkgs/main/osx-arm64" not in stderr
    if use_only_tar_bz2:
        assert "(disable_use_only_tar_bz2)" in stderr
        assert "conda config --set use_only_tar_bz2 false" in stderr
    else:
        assert "use_only_tar_bz2" not in stderr
    assert "Traceback" not in stderr

    monkeypatch.setenv("CONDA_JSON", "yes")
    reset_context()
    print_conda_exception(exc)
    stdout, stderr = capsys.readouterr()
    assert not stderr
    data = json.loads(stdout)
    assert data["channel_urls"] == [
        "https://repo.anaconda.org/pkgs/main/osx-arm64",
        "https://repo.anaconda.org/pkgs/main/noarch",
    ]
    assert "Current channels:" in data["message"]
    assert "https://repo.anaconda.org/pkgs/main/osx-arm64" in data["message"]
    assert data["guidance"]["cause"] == (
        "conda can only find packages that a configured channel provides "
        "for your platform."
    )
    assert "Searched channels:" not in data["guidance"]["cause"]
    assert (
        "Note: 'use_only_tar_bz2' is enabled" in data["message"]
    ) is use_only_tar_bz2
    assert "'use_only_tar_bz2' is enabled" not in data["guidance"]["cause"]
    assert (
        "disable_use_only_tar_bz2" in data["guidance"]["hint_codes"]
    ) is use_only_tar_bz2


@pytest.mark.parametrize("use_only_tar_bz2", [True, False])
def test_PackagesNotFoundInChannelsError_use_only_tar_bz2_note_stays_in_message(
    monkeypatch: MonkeyPatch,
    use_only_tar_bz2: bool,
) -> None:
    monkeypatch.setenv("CONDA_USE_ONLY_TAR_BZ2", str(use_only_tar_bz2))
    reset_context()
    assert context.use_only_tar_bz2 is use_only_tar_bz2

    exc = PackagesNotFoundInChannelsError(
        ["single-pkg"],
        ["https://repo.anaconda.org/pkgs/main"],
    )
    assert exc.guidance is not None
    assert exc.guidance.cause is not None
    assert "'use_only_tar_bz2' is enabled" not in exc.guidance.cause
    assert ("'use_only_tar_bz2' is enabled" in str(exc)) is use_only_tar_bz2


def test_PackagesNotFoundInChannelsError_no_channels_uses_parent_guidance() -> None:
    # With no channels searched, the channel-specific summary must not appear
    exc = PackagesNotFoundInChannelsError(["single-pkg"], [])
    assert exc.guidance is not None
    assert exc.guidance.summary is None
    assert exc.guidance.cause == (
        "This request did not search any channel, so it can only match packages "
        "that are already installed."
    )


def test_PackageNotInstalledError_guidance() -> None:
    exc = PackageNotInstalledError("/tmp/env", "numpy")
    assert exc.guidance is not None
    assert (
        exc.guidance.summary
        == "numpy isn't installed in /tmp/env. Nothing was changed."
    )
    assert exc.guidance.cause == (
        "conda can only act on packages that are already installed "
        "in the target environment."
    )
    assert exc.dump_map()["guidance"]["hint_codes"] == (
        "check_prefix_contents",
        "check_target_prefix",
        "check_package_name",
    )
    assert exc.guidance.hints[-1].text == "Double-check the package name and version."


@pytest.mark.parametrize(
    "packages,expected_summary",
    [
        (
            ["numpy", "scipy"],
            "numpy, scipy aren't installed in /tmp/env. Nothing was changed.",
        ),
        (
            [f"pkg{i}" for i in range(5)],
            "Many packages aren't installed in /tmp/env. Nothing was changed.",
        ),
    ],
)
def test_PackageNotInstalledError_guidance_for_multiple_packages(
    packages: list[str],
    expected_summary: str,
) -> None:
    exc = PackageNotInstalledError("/tmp/env", packages)
    assert exc.guidance is not None
    assert exc.guidance.summary == expected_summary
    for package in packages:
        assert package in str(exc)


def test_package_summaries_use_original_spec_str() -> None:
    spec = MatchSpec("numpy >=1.26,<2")
    channels = PackagesNotFoundInChannelsError([spec], ["https://example.com"])
    prefix = PackageNotInstalledError("/tmp/env", [spec])
    assert channels.guidance is not None
    assert prefix.guidance is not None
    assert channels.guidance.summary.startswith("numpy >=1.26,<2 ")
    assert prefix.guidance.summary.startswith("numpy >=1.26,<2 ")
    assert str(spec) not in channels.guidance.summary


def test_package_summaries_use_record_name() -> None:
    record = PackageRecord(
        name="numpy",
        version="1.26.0",
        build="py311_0",
        build_number=0,
        channel="conda-forge",
        subdir="win-64",
    )
    channels = PackagesNotFoundInChannelsError([record], ["https://example.com"])
    prefix = PackageNotInstalledError("/tmp/env", [record])
    assert channels.guidance is not None
    assert prefix.guidance is not None
    assert channels.guidance.summary.startswith("numpy is not available")
    assert prefix.guidance.summary.startswith("numpy isn't installed")
    assert str(record) not in channels.guidance.summary
    assert str(record) not in prefix.guidance.summary


def test_package_summary_falls_back_to_normalized_spec() -> None:
    spec = MatchSpec(name="numpy", version=">=1.26,<2")
    assert spec.original_spec_str is None
    exc = PackagesNotFoundInChannelsError([spec], ["https://example.com"])
    assert exc.guidance is not None
    assert exc.guidance.summary.startswith(str(spec))


def test_PackageNotInstalledError_guidance_quotes_prefix_with_spaces() -> None:
    from conda.utils import quote_for_shell

    exc = PackageNotInstalledError("/tmp/env with spaces", "numpy")
    assert exc.guidance is not None
    assert (
        f"conda list -p {quote_for_shell('/tmp/env with spaces')}"
        in exc.guidance.hints[0].text
    )
    assert "conda list -p /tmp/env with spaces" not in exc.guidance.hints[0].text


def test_PackagesNotFoundInPrefixError_inherits_guidance() -> None:
    # Alias of PackageNotInstalledError: same guidance, no duplicate copy
    exc = PackagesNotFoundInPrefixError(["numpy", "scipy"], prefix="/tmp/env")
    parent = PackageNotInstalledError("/tmp/env", ["numpy", "scipy"])
    assert exc.guidance is not None and parent.guidance is not None
    assert (
        exc.guidance.summary
        == "numpy, scipy aren't installed in /tmp/env. Nothing was changed."
    )
    assert exc.guidance.hint_codes == parent.guidance.hint_codes


def test_NoChannelsConfiguredError_guidance() -> None:
    exc = NoChannelsConfiguredError(["numpy"])
    assert exc.guidance is not None
    assert (
        exc.guidance.summary
        == "conda needs at least one channel for numpy, and none are configured."
    )
    assert exc.guidance.cause == "A channel tells conda where to find package metadata."
    assert exc.dump_map()["guidance"]["hint_codes"] == (
        "configure_channels_permanently",
        "add_channel_for_command",
    )
    # The per-command hint carries the requested packages
    assert "conda install -c <channel> numpy" in exc.guidance.hints[1].text


def test_NoChannelsConfiguredError_guidance_accepts_generator() -> None:
    exc = NoChannelsConfiguredError(pkg for pkg in ("numpy", "scipy"))
    assert exc.guidance is not None
    assert exc.guidance.summary == (
        "conda needs at least one channel for numpy, scipy, and none are configured."
    )
    assert "conda install -c <channel> numpy scipy" in exc.guidance.hints[1].text


def test_NoChannelsConfiguredError_guidance_without_packages() -> None:
    exc = NoChannelsConfiguredError()
    assert exc.guidance is not None
    assert (
        exc.guidance.summary
        == "conda needs at least one channel, and none are configured."
    )


@pytest.mark.parametrize(
    "packages,expected_command",
    [
        (["numpy", "scipy"], "conda install -c <your-channel> numpy scipy"),
        ((), "conda install -c <your-channel> <package>"),
    ],
)
def test_NoChannelsConfiguredError_message_uses_space_separated_packages(
    packages: list[str] | tuple[str, ...],
    expected_command: str,
) -> None:
    exc = NoChannelsConfiguredError(packages)
    assert expected_command in str(exc)
    assert "conda install -c <your-channel> numpy, scipy" not in str(exc)


@pytest.mark.parametrize(
    "exc,expected",
    [
        (
            PackagesNotFoundInChannelsError(["pkg-a"], ["https://example.com"]),
            "pkg-a is not available from the configured channels.",
        ),
        (
            PackageNotInstalledError("/tmp/env", "numpy"),
            "numpy isn't installed in /tmp/env. Nothing was changed.",
        ),
        (
            PackagesNotFoundInPrefixError(["numpy"], prefix="/tmp/env"),
            "numpy isn't installed in /tmp/env. Nothing was changed.",
        ),
        (
            NoChannelsConfiguredError(["numpy"]),
            "conda needs at least one channel for numpy, and none are configured.",
        ),
    ],
)
def test_packages_not_found_family_printed_output(
    monkeypatch: MonkeyPatch,
    capsys: CaptureFixture,
    exc: Exception,
    expected: str,
) -> None:
    monkeypatch.setenv("CONDA_JSON", "no")
    reset_context()

    print_conda_exception(exc)
    stderr = capsys.readouterr().err
    assert expected in stderr
    assert "Next steps:" in stderr
    assert "Traceback" not in stderr


def test_UnsatisfiableError_guidance() -> None:
    exc = UnsatisfiableError({})
    assert exc.guidance is not None
    assert "could not find a compatible set" in exc.guidance.summary


def test_UnsatisfiableError_bad_deps_requires_conflict_map() -> None:
    from conda.models.match_spec import MatchSpec

    with pytest.raises(AttributeError, match="items"):
        UnsatisfiableError([[MatchSpec("foo=99")]])


def test_UnsatisfiableError_bad_deps_accepts_conflict_map() -> None:
    UnsatisfiableError(
        {
            "python": set(),
            "request_conflict_with_history": set(),
            "direct": set(),
            "virtual_package": set(),
        }
    )


@pytest.mark.parametrize("use_only_tar_bz2", [True, False])
def test_PackagesNotFoundError_use_only_tar_bz2(
    monkeypatch: MonkeyPatch,
    use_only_tar_bz2: bool,
) -> None:
    monkeypatch.setenv("CONDA_USE_ONLY_TAR_BZ2", str(use_only_tar_bz2))
    reset_context()
    assert context.use_only_tar_bz2 is use_only_tar_bz2

    with pytest.raises(
        PackagesNotFoundError,
        match="use_only_tar_bz2" if use_only_tar_bz2 else None,
    ) as error:
        raise PackagesNotFoundError(
            packages=["does-not-exist"],
            channel_urls=["https://repo.anaconda.org/pkgs/main"],
        )
    note = (
        "\n\nNote: 'use_only_tar_bz2' is enabled. This might be omitting some "
        "packages from the index. Set this option to 'false' and retry."
    )
    assert (note in str(error.value)) is use_only_tar_bz2
    assert (note in error.value.dump_map()["message"]) is use_only_tar_bz2


def test_proxy_error_default_message() -> None:
    """Test ProxyError with default and custom messages."""
    # Test default message
    exc_default = ProxyError()
    default_message = str(exc_default)
    assert "proxy configuration" in default_message
    assert ".netrc" in default_message
    assert "_PROXY" in default_message


def test_proxy_error_custom_message() -> None:
    """Test ProxyError with custom message."""
    custom_message = "Could not find a proxy for 'https'. Custom error message."
    exc_custom = ProxyError(custom_message)
    assert str(exc_custom) == custom_message

    assert str(ProxyError()) != str(exc_custom)


@pytest.mark.parametrize(
    "function,raises",
    [("error_upload_url", TypeError)],
)
def test_ExceptionHandler_deprecations(
    function: str, raises: type[Exception] | None
) -> None:
    raises_context = pytest.raises(raises) if raises else nullcontext()
    with pytest.deprecated_call(), raises_context:
        getattr(ExceptionHandler(), function)()


def test_platform_mismatch_error_is_conda_value_error() -> None:
    """`PlatformMismatchError` is a `CondaValueError` so existing handlers keep working."""
    exc = PlatformMismatchError([("env.yml", ("osx-64",))], "linux-64")
    assert isinstance(exc, CondaValueError)


@pytest.mark.parametrize(
    "sources,subdir,expected_fragments",
    [
        pytest.param(
            [("env.yml", ("osx-64", "osx-arm64"))],
            "linux-64",
            (
                "Environment file 'env.yml' does not include packages for linux-64",
                "Available platforms: osx-64, osx-arm64",
                "regenerate the environment file with linux-64",
                (
                    "    conda export --file env.yml "
                    "--platform osx-64 --platform osx-arm64 --platform linux-64"
                ),
            ),
            id="single-source",
        ),
        pytest.param(
            [("a.yml", ("osx-64",)), ("b.yml", ("win-64", "linux-aarch64"))],
            "linux-64",
            (
                "The following environment files do not include packages for linux-64",
                "'a.yml': osx-64",
                "'b.yml': win-64, linux-aarch64",
                "Regenerate each file with linux-64",
                "--platform linux-64",
            ),
            id="multiple-sources",
        ),
    ],
)
def test_platform_mismatch_error_message(
    sources: list[tuple[str, tuple[str, ...]]],
    subdir: str,
    expected_fragments: tuple[str, ...],
) -> None:
    """Error message names every incompatible source and advises regenerating it."""
    message = str(PlatformMismatchError(sources, subdir))
    for fragment in expected_fragments:
        assert fragment in message


def test_CondaError_interpolation_no_kwargs() -> None:
    """__str__ should not raise if trying to interpolate a string with no kwargs."""
    message = "a message with %T"
    exc = CondaError(message=message)
    assert str(exc) == message
    assert repr(exc) == "CondaError: " + message


def test_CondaError_caused_by_keyword() -> None:
    cause = ValueError("root")
    exc = CondaError("boom", caused_by=cause)
    assert exc.dump_map()["caused_by"] == repr(cause)


def test_CondaError_caused_by_positional_pending_deprecation() -> None:
    cause = ValueError("root")
    with pytest.deprecated_call(match=r"caused_by.*positional.*27\.9"):
        exc = CondaError("boom", cause)
    assert exc.dump_map()["caused_by"] == repr(cause)


def test_CondaError_caused_by_positional_and_keyword_rejected() -> None:
    with (
        pytest.deprecated_call(),
        pytest.raises(TypeError, match="multiple values for argument 'caused_by'"),
    ):
        CondaError("boom", ValueError("a"), caused_by=ValueError("b"))


def test_CondaError_too_many_positionals_rejected() -> None:
    with pytest.raises(TypeError, match="positional arguments"):
        CondaError("boom", ValueError("a"), ValueError("b"))


def test_link_source_not_found_error():
    src = "/prefix/pkgs/cache/python-3.11.0-h1234_0"
    exc = LinkSourceNotFoundError(src)

    # message must stay byte-identical to the historical CondaError text;
    # third-party tools (e.g. conda-build) may match on it
    assert str(exc) == (
        f"Cannot link a source that does not exist. {src}\n"
        "Running `conda clean --packages` may resolve your problem."
    )
    assert exc.src == src
    assert isinstance(exc, CondaError)


def test_link_script_error():
    prec = AttrDict(dist_str="openssl-3.0.0-h7f8727e_0")
    message = "post-link failed for: openssl-3.0.0-h7f8727e_0"
    exc = LinkScriptError(
        message,
        action="post-link",
        prec=prec,
        path="/prefix/pkgs/cache/openssl/bin/.post-link.sh",
    )

    # LinkScriptError must remain catchable as LinkError / CondaError
    assert isinstance(exc, LinkError)
    assert isinstance(exc, CondaError)
    assert str(exc) == message
    assert exc.action == "post-link"
    assert exc.prec is prec
    assert exc.path == "/prefix/pkgs/cache/openssl/bin/.post-link.sh"


def test_link_errors_forward_conda_error_kwargs():
    # guidance/caused_by must reach CondaError like for every other error type
    guidance = {"hints": [{"text": "try again", "hint_code": "retry"}]}

    for exc in (
        LinkError("boom", guidance=guidance),
        LinkScriptError(
            "boom",
            action="post-link",
            prec=AttrDict(),
            path="/tmp/.post-link.sh",
            guidance=guidance,
        ),
    ):
        assert exc.guidance is not None
        assert exc.guidance.hints[0].hint_code == "retry"
