# Copyright (C) 2012 Anaconda, Inc
# SPDX-License-Identifier: BSD-3-Clause
from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from ruamel.yaml import YAML

from conda.base.constants import CONDA_PACKAGE_EXTENSION_V1, CONDA_PACKAGE_EXTENSION_V2
from conda.base.context import context
from conda.cli.common import spec_from_line
from conda.common.compat import on_win
from conda.exceptions import InvalidMatchSpec, InvalidSpec
from conda.models.channel import Channel
from conda.models.dist import Dist
from conda.models.match_spec import (
    _BRACKETS_KV_RE,
    _PARSE_CACHE,
    ChannelMatch,
    MatchSpec,
    _parse_spec_str_v3,
)
from conda.models.records import PackageRecord
from conda.models.version import VersionSpec

if TYPE_CHECKING:
    from pytest_benchmark.fixture import BenchmarkFixture

blas_value = "accelerate" if context.subdir == "osx-64" else "openblas"


@pytest.fixture
def match_spec_v3(solver_rattler):
    """Activate the v3 MatchSpec parser by setting the solver to rattler."""
    _PARSE_CACHE.clear()
    yield
    _PARSE_CACHE.clear()


def m(string) -> str:
    return str(MatchSpec(string))


def DPkg(s, **kwargs):
    d = Dist(s)
    return PackageRecord(
        fn=d.to_filename(),
        name=d.name,
        version=d.version,
        build=d.build_string,
        build_number=int(d.build_string.rsplit("_", 1)[-1]),
        channel=d.channel,
        subdir=context.subdir,
        md5="012345789",
        **kwargs,
    )


@pytest.mark.benchmark
def test_match_1(benchmark: BenchmarkFixture):
    def run():
        for spec, result in (
            ("numpy 1.7*", True),
            ("numpy 1.7.1", True),
            ("numpy 1.7", False),
            ("numpy 1.5*", False),
            ("numpy >=1.5", True),
            ("numpy >=1.5,<2", True),
            ("numpy >=1.8,<1.9", False),
            ("numpy >1.5,<2,!=1.7.1", False),
            ("numpy >1.8,<2|==1.7", False),
            ("numpy >1.8,<2|>=1.7.1", True),
            ("numpy >=1.8|1.7*", True),
            ("numpy ==1.7", False),
            ("numpy >=1.5,>1.6", True),
            ("numpy ==1.7.1", True),
            ("numpy ==1.7.1.0", True),
            ("numpy==1.7.1.0.0", True),
            ("numpy >=1,*.7.*", True),
            ("numpy *.7.*,>=1", True),
            ("numpy >=1,*.8.*", False),
            ("numpy >=2,*.7.*", False),
            ("numpy 1.6*|1.7*", True),
            ("numpy 1.6*|1.8*", False),
            ("numpy 1.6.2|1.7*", True),
            ("numpy 1.6.2|1.7.1", True),
            ("numpy 1.6.2|1.7.0", False),
            ("numpy 1.7.1 py27_0", True),
            ("numpy 1.7.1 py26_0", False),
            ("numpy >1.7.1a", True),
            ("python", False),
        ):
            m = MatchSpec(spec)
            assert m.match(DPkg("numpy-1.7.1-py27_0.tar.bz2")) == result
            assert "name" in m
            assert m.name == "python" or "version" in m

        # both version numbers conforming to PEP 440
        assert not MatchSpec("numpy >=1.0.1").match(DPkg("numpy-1.0.1a-0.tar.bz2"))
        # both version numbers non-conforming to PEP 440
        assert not MatchSpec("numpy >=1.0.1.vc11").match(
            DPkg("numpy-1.0.1a.vc11-0.tar.bz2")
        )
        assert MatchSpec("numpy >=1.0.1*.vc11").match(
            DPkg("numpy-1.0.1a.vc11-0.tar.bz2")
        )

    benchmark(run)
    # one conforming, other non-conforming to PEP 440
    assert MatchSpec("numpy <1.0.1").match(DPkg("numpy-1.0.1.vc11-0.tar.bz2"))
    assert MatchSpec("numpy <1.0.1").match(DPkg("numpy-1.0.1a.vc11-0.tar.bz2"))
    assert not MatchSpec("numpy >=1.0.1.vc11").match(DPkg("numpy-1.0.1a-0.tar.bz2"))
    assert MatchSpec("numpy >=1.0.1a").match(DPkg("numpy-1.0.1z-0.tar.bz2"))
    assert MatchSpec("numpy >=1.0.1a py27*").match(DPkg("numpy-1.0.1z-py27_1.tar.bz2"))
    assert MatchSpec("blas * openblas_0").match(DPkg("blas-1.0-openblas_0.tar.bz2"))

    assert MatchSpec("blas")._is_simple()
    assert not MatchSpec("blas 1.0")._is_simple()
    assert not MatchSpec("blas 1.0 1")._is_simple()

    m = MatchSpec("blas 1.0", optional=True)
    m2 = MatchSpec(m, optional=False)
    m3 = MatchSpec(m2, target="blas-1.0-0.tar.bz2")
    m4 = MatchSpec(m3, target=None, optional=True)
    assert m.spec == m2.spec and m.optional != m2.optional
    assert m2.spec == m3.spec and m2.optional == m3.optional and m2.target != m3.target
    assert m == m4

    with pytest.raises(ValueError):
        MatchSpec((1, 2, 3))


def test_no_name_match_spec():
    ms = MatchSpec(track_features="mkl")
    assert str(ms) == "*[track_features=mkl]"


def test_to_filename():
    m1 = MatchSpec(fn="foo-1.7-52.tar.bz2")
    m2 = MatchSpec(name="foo", version="1.7", build="52")
    m3 = MatchSpec(Dist("defaults::foo-1.7-52"))
    assert m1._to_filename_do_not_use() == "foo-1.7-52.tar.bz2"
    assert m2._to_filename_do_not_use() == "foo-1.7-52.tar.bz2"
    assert m3._to_filename_do_not_use() == "foo-1.7-52.tar.bz2"

    for spec in "bitarray", "pycosat 0.6.0", "numpy 1.6*":
        ms = MatchSpec(spec)
        assert ms._to_filename_do_not_use() is None


def test_hash():
    a = MatchSpec("numpy 1.7*")
    b = MatchSpec("numpy 1.7*")
    c = MatchSpec(name="numpy", version="1.7*")
    # optional should not change the hash
    d = MatchSpec(c, optional=True)
    assert d.optional
    assert not c.optional
    assert a is not b
    assert a is not c
    assert a is not d
    assert a == b
    assert a == c
    assert a != d
    assert hash(a) == hash(b)
    assert hash(a) == hash(c)
    assert hash(a) != hash(d)
    c = MatchSpec("python")
    d = MatchSpec("python 2.7.4")
    e = MatchSpec("python", version="2.7.4")
    f = MatchSpec("* 2.7.4", name="python")
    assert d == e
    assert d == f
    assert a != c
    assert hash(a) != hash(c)
    assert c != d
    assert hash(c) != hash(d)


def test_canonical_string_forms():
    assert m("numpy") == "numpy"

    assert m("numpy=1.7") == "numpy=1.7"
    assert m("numpy 1.7*") == "numpy=1.7"
    assert m("numpy 1.7.*") == "numpy=1.7"
    assert m("numpy[version='1.7*']") == "numpy=1.7"
    assert m("numpy[version='1.7.*']") == "numpy=1.7"
    assert m("numpy[version=1.7.*]") == "numpy=1.7"

    assert m("numpy==1.7") == "numpy==1.7"
    assert m("numpy[version='1.7']") == "numpy==1.7"
    assert m("numpy[version=1.7]") == "numpy==1.7"
    assert m("numpy 1.7") == "numpy==1.7"

    assert m("numpy[version='1.7|1.8']") == "numpy[version='1.7|1.8']"
    assert m('numpy[version="1.7,1.8"]') == "numpy[version='1.7,1.8']"
    assert m("numpy >1.7") == "numpy[version='>1.7']"
    assert m("numpy>=1.7") == "numpy[version='>=1.7']"

    assert m("numpy=1.7=py3*_2") == "numpy==1.7[build=py3*_2]"
    assert m("numpy=1.7.*=py3*_2") == "numpy=1.7[build=py3*_2]"

    assert (
        m("https://repo.anaconda.com/pkgs/free::numpy")
        == "https://repo.anaconda.com/pkgs/free::numpy"
    )
    assert (
        m("numpy[channel=https://repo.anaconda.com/pkgs/free]")
        == "https://repo.anaconda.com/pkgs/free::numpy"
    )
    assert m("defaults::numpy") == "defaults::numpy"
    assert m("numpy[channel=defaults]") == "defaults::numpy"
    assert m("conda-forge::numpy") == "conda-forge::numpy"
    assert m("numpy[channel=conda-forge]") == "conda-forge::numpy"

    assert m("numpy[channel=defaults,subdir=osx-64]") == "defaults/osx-64::numpy"
    assert (
        m("numpy[channel=https://repo.anaconda.com/pkgs/free/osx-64, subdir=linux-64]")
        == "https://repo.anaconda.com/pkgs/free/linux-64::numpy"
    )
    assert (
        m("https://repo.anaconda.com/pkgs/free/win-32::numpy")
        == "https://repo.anaconda.com/pkgs/free/win-32::numpy"
    )
    assert (
        m("numpy[channel=https://repo.anaconda.com/pkgs/free/osx-64]")
        == "https://repo.anaconda.com/pkgs/free/osx-64::numpy"
    )
    assert m("defaults/win-32::numpy") == "defaults/win-32::numpy"
    assert m("conda-forge/linux-64::numpy") == "conda-forge/linux-64::numpy"
    assert m("numpy[channel=conda-forge,subdir=noarch]") == "conda-forge/noarch::numpy"

    assert m("numpy[subdir=win-32]") == "numpy[subdir=win-32]"
    assert m("*/win-32::numpy") == "numpy[subdir=win-32]"
    assert m('*/win-32::numpy[subdir="osx-64"]') == "numpy[subdir=osx-64]"

    # TODO: should the result in these example pull out subdir?
    assert (
        m("https://repo.anaconda.com/pkgs/free/linux-32::numpy")
        == "https://repo.anaconda.com/pkgs/free/linux-32::numpy"
    )
    assert (
        m("numpy[channel=https://repo.anaconda.com/pkgs/free/linux-32]")
        == "https://repo.anaconda.com/pkgs/free/linux-32::numpy"
    )

    assert m("numpy=1.10=py38_0") == "numpy==1.10=py38_0"
    assert m("numpy==1.10=py38_0") == "numpy==1.10=py38_0"
    assert m("numpy[version=1.10 build=py38_0]") == "numpy==1.10=py38_0"

    assert m("numpy!=1.10") == "numpy!=1.10"
    assert m("numpy !=1.10") == "numpy!=1.10"
    assert m("numpy!=1.10 py38_0") == "numpy[version='!=1.10',build=py38_0]"
    assert m("numpy !=1.10 py38_0") == "numpy[version='!=1.10',build=py38_0]"
    assert m("numpy!=1.10=py38_0") == "numpy[version='!=1.10',build=py38_0]"
    assert m("numpy !=1.10=py38_0") == "numpy[version='!=1.10',build=py38_0]"
    assert m("numpy >1.7,!=1.10 py38_0") == "numpy[version='>1.7,!=1.10',build=py38_0]"
    assert m("numpy!=1.10.*") == "numpy!=1.10.*"
    assert m("numpy!=1.10,!=1.11") == "numpy[version='!=1.10,!=1.11']"
    assert m("numpy=1.10.*,!=1.10.2") == "numpy[version='=1.10.*,!=1.10.2']"

    assert m("numpy ~=1.10.1") == "numpy~=1.10.1"
    assert m("numpy~=1.10.1") == "numpy~=1.10.1"
    assert m("numpy ~=1.10.1 py38_0") == "numpy[version='~=1.10.1',build=py38_0]"

    assert m("openssl=1.1.1_") == "openssl=1.1.1_"
    assert m("openssl>=1.1.1_,!=1.1.1c") == "openssl[version='>=1.1.1_,!=1.1.1c']"

    # # a full, exact spec looks like 'defaults/linux-64::numpy==1.8=py26_0'
    # # can we take an old dist str and reliably parse it with MatchSpec?
    # assert m("numpy-1.10-py38_0") == "numpy==1.10=py38_0"
    # assert m("numpy-1.10-py38_0[channel=defaults]") == "defaults::numpy==1.10=py38_0"
    # assert m("*/win-32::numpy-1.10-py38_0[channel=defaults]") == "defaults/win-32::numpy==1.10=py38_0"


def test_version_wildcard_serialization():
    """
    Regression test for https://github.com/conda/conda/issues/14357
    """
    assert m("name[version=*,build=*py27*]") == "name[build=*py27*]"

    spec = MatchSpec(name="name", version="*", build="*py27*")

    assert str(spec) == "name[build=*py27*]"

    assert m("name[version=*]") == "name"

    assert m("conda-forge::name[version=*]") == "conda-forge::name"

    assert m("name[version=1.2.*,build=*py27*]") == "name=1.2[build=*py27*]"
    assert m("name[version=1.*]") == "name=1"

    assert m("name[version=*,build_number=3]") == "name[build_number=3]"


@pytest.mark.skip(reason="key-value features interface has been disabled in conda 4.4")
def test_key_value_features_canonical_string_forms():
    assert (
        m("numpy[build=py3*_2, track_features=mkl]")
        == "numpy[build=py3*_2,provides_features='blas=mkl']"
    )
    assert (
        m("numpy[build=py3*_2, track_features='mkl debug']")
        == "numpy[build=py3*_2,provides_features='blas=mkl debug=true']"
    )
    assert (
        m("numpy[track_features='mkl,debug', build=py3*_2]")
        == "numpy[build=py3*_2,provides_features='blas=mkl debug=true']"
    )
    assert (
        m("numpy[track_features='mkl,debug' build=py3*_2]")
        == "numpy[build=py3*_2,provides_features='blas=mkl debug=true']"
    )

    assert (
        m('numpy[features="mkl debug" build_number=2]')
        == "numpy[build_number=2,provides_features='blas=mkl debug=true']"
    )


def test_legacy_features_canonical_string_forms():
    assert m("mkl@") == "*[track_features=mkl]"

    # assert m("@mkl") == "*[features=mkl]"
    assert str(MatchSpec(features="mkl")) == "*[features=mkl]"


def test_tarball_match_specs():
    url = "https://conda.anaconda.org/conda-canary/linux-64/conda-4.3.21.post699+1dab973-py36h4a561cd_0.tar.bz2"
    assert (
        m(url) == "conda-canary/linux-64::conda==4.3.21.post699+1dab973=py36h4a561cd_0"
    )
    assert (
        m("conda-canary/linux-64::conda==4.3.21.post699+1dab973=py36h4a561cd_0")
        == "conda-canary/linux-64::conda==4.3.21.post699+1dab973=py36h4a561cd_0"
    )

    url = "https://conda.anaconda.org/conda-canary/conda-4.3.21.post699+1dab973-py36h4a561cd_0.tar.bz2"
    assert m(url) == f"*[url={url}]"

    pref1 = PackageRecord(
        channel=Channel(None),
        name="conda",
        version="4.3.21.post699+1dab973",
        build="py36h4a561cd_0",
        build_number=0,
        fn="conda-4.3.21.post699+1dab973-py36h4a561cd_0.tar.bz2",
        url=url,
    )
    pref2 = PackageRecord.from_objects(pref1, md5="1234")
    assert MatchSpec(url=url).match(pref1)
    assert MatchSpec(m(url)).match(pref1)
    assert MatchSpec(m(url)).match(pref1.dump())
    assert not MatchSpec(url=url, md5="1234").match(pref1)
    assert not MatchSpec(url=url, md5="1234").match(pref1.dump())
    assert MatchSpec(url=url, md5="1234").match(pref2)
    assert MatchSpec(url=url, md5="1234").get("md5") == "1234"

    url = "file:///var/folders/cp/7r2s_s593j7_cpdtxxsmct880000gp/T/edfc ñçêáôß/flask-0.10.1-py35_2.tar.bz2"
    assert m(url) == f"*[url='{url}']"
    # url = '*[url="file:///var/folders/cp/7r2s_s593j7_cpdtxxsmct880000gp/T/edfc ñçêáôß/flask-0.10.1-py35_2.tar.bz2"]'

    # TODO: we need this working correctly with both channel and subdir
    # especially for usages around PrefixData.all_subdir_urls() and Solver._prepare()
    # assert MatchSpec('defaults/zos::python').get_exact_value('channel').urls() == ()


def test_url_percent_encoding():
    """
    More info here: https://github.com/mamba-org/mamba/issues/3737
    """
    # x264 version has an epoch "1!164"; ! is encoded as %21
    url_with = (
        "https://anaconda.org/conda-forge/linux-64/x264-1%21164.3095-h166bdaf_2.tar.bz2"
    )
    url_without = (
        "https://anaconda.org/conda-forge/linux-64/x264-1!164.3095-h166bdaf_2.tar.bz2"
    )

    assert MatchSpec(url_with).version == MatchSpec(url_without).version

    # Ficticious channel that yells at you
    url_with = "https://anaconda.org/conda-forge%21/linux-64/x264-1%21164.3095-h166bdaf_2.tar.bz2"
    url_without = (
        "https://anaconda.org/conda-forge!/linux-64/x264-1!164.3095-h166bdaf_2.tar.bz2"
    )

    assert (
        MatchSpec(url_with).get("channel").name
        == MatchSpec(url_without).get("channel").name
    )


def test_exact_values():
    assert MatchSpec("*").get_exact_value("name") is None
    assert MatchSpec("numpy").get_exact_value("name") == "numpy"

    assert MatchSpec("numpy=1.7").get_exact_value("version") is None
    assert MatchSpec("numpy==1.7").get_exact_value("version") == "1.7"
    assert MatchSpec("numpy[version=1.7]").get_exact_value("version") == "1.7"

    assert MatchSpec("numpy=1.7=py3*_2").get_exact_value("version") == "1.7"
    assert MatchSpec("numpy=1.7=py3*_2").get_exact_value("build") is None
    assert MatchSpec("numpy=1.7=py3*_2").get_exact_value("version") == "1.7"
    assert MatchSpec("numpy=1.7=py3*_2").get_exact_value("build") is None
    assert MatchSpec("numpy=1.7.*=py37_2").get_exact_value("version") is None
    assert MatchSpec("numpy=1.7.*=py37_2").get_exact_value("build") == "py37_2"


def test_channel_matching():
    assert not ChannelMatch("pkgs/main").match("defaults")
    assert ChannelMatch("defaults").match("pkgs/main")

    assert not ChannelMatch("https://repo.anaconda.com/pkgs/main").match("defaults")
    assert ChannelMatch("defaults").match("https://repo.anaconda.com/pkgs/main")

    assert ChannelMatch("https://conda.anaconda.org/conda-forge").match("conda-forge")
    assert ChannelMatch("conda-forge").match("https://conda.anaconda.org/conda-forge")

    assert not ChannelMatch("https://repo.anaconda.com/pkgs/main").match("conda-forge")

    assert str(MatchSpec("pkgs/main::*")) == "defaults::*"
    assert str(MatchSpec("defaults::*")) == "defaults::*"


def test_channel_matching_strict_for_non_alias_urls(tmp_path):
    """
    ChannelMatch.match uses strict Channel equality, matching the
    location, name, and the platform, when the spec's channel was
    constructed from a URL whose location is not channel_alias or
    a migrated alias. This stops URL-form specs from cross-matching
    same-named channels at different locations. For example, a local
    "file:///path/to/distr" does not match the remote "distr" channel
    via "Channel.name".
    """
    distr_url = (tmp_path / "a" / "distr").as_uri()
    sibling_distr_url = (tmp_path / "b" / "distr").as_uri()

    # same URL: matches
    assert ChannelMatch(distr_url).match(distr_url)
    # different URL, same basename: does not match
    assert not ChannelMatch(distr_url).match(sibling_distr_url)
    # URL-form distr does not match the bare name one (remote via alias)
    assert not ChannelMatch(distr_url).match("distr")

    # The short-form distr still uses the lossy name-based match, in
    # light of patterns like `conda install -c /path/to/distr distr::pkg`
    # See https://anaconda.org/distr.
    assert ChannelMatch("distr").match(distr_url)

    # A URL-form member of a multichannel such as pkgs/main matches itself
    # exactly. Channel("pkgs/main") resolves to the same `location` as
    # the URL form, so it also matches as they are the same channel under
    # the hood). However, Channel("defaults") is the multichannel name with
    # a different identity, so strict equality rejects it.
    pkgs_main_url = "https://repo.anaconda.com/pkgs/main"
    assert ChannelMatch(pkgs_main_url).match(pkgs_main_url)
    assert ChannelMatch(pkgs_main_url).match("pkgs/main")
    assert not ChannelMatch(pkgs_main_url).match("defaults")
    assert not ChannelMatch(pkgs_main_url).match("conda-forge")

    # Same path on different hosts must not cross-match.
    host_a_url = "https://software.repos.intel.com/python/conda"
    host_b_url = "https://other.example.com/python/conda"
    assert not ChannelMatch(host_a_url).match(host_b_url)
    assert not ChannelMatch(host_b_url).match(host_a_url)


def test_channel_matching_preserves_full_url_for_local_channel(tmp_path):
    distr = (tmp_path / "distr").as_uri()
    spec = MatchSpec(f"{distr}::test-package")
    assert str(spec) == f"{distr}::test-package"
    assert spec.get("channel").canonical_name == distr

    # channel_alias channels still stringify to their short name.
    assert str(MatchSpec("conda-forge::python")) == "conda-forge::python"


def test_parse_channel_preserves_url_for_multichannel_members():
    """
    Non-alias URL-form channels are stored as their base_url rather
    than collapsing into the multichannel canonical_name. So, for example,
    "https://repo.anaconda.com/pkgs/main" is preserved as the full URL in
    the parsed spec, and not flattened to "defaults".
    """
    parsed = _parse_spec_str_v3("https://repo.anaconda.com/pkgs/main::numpy")
    assert parsed == {
        "_original_spec_str": "https://repo.anaconda.com/pkgs/main::numpy",
        "channel": "https://repo.anaconda.com/pkgs/main",
        "name": "numpy",
    }
    # The short form still collapses, since "pkgs/main" resolves via
    # channel_alias and its canonical_name is "defaults".
    parsed = _parse_spec_str_v3("pkgs/main::numpy")
    assert parsed["channel"] == "defaults"

    # An unrelated host that happens to share a multichannel member's path
    # must not collapse: "https://example.com/pkgs/main" has nothing to do
    # with defaults and must stay as the full URL.
    parsed = _parse_spec_str_v3("https://example.com/pkgs/main::numpy")
    assert parsed["channel"] == "https://example.com/pkgs/main"


def test_matchspec_str_preserves_url_for_multichannel_members():
    url = "https://repo.anaconda.com/pkgs/main"
    assert str(MatchSpec(f"{url}::numpy")) == f"{url}::numpy"
    assert str(MatchSpec("pkgs/main::numpy")) == "defaults::numpy"


def test_matchspec_errors():
    with pytest.raises(InvalidSpec):
        MatchSpec("blas [optional")

    with pytest.raises(InvalidSpec):
        MatchSpec("blas [test=]")

    with pytest.raises(InvalidSpec):
        MatchSpec('blas[invalid="1"]')

    if not on_win:
        # skipping on Windows for now.  don't feel like dealing with the windows url path crud
        assert (
            str(MatchSpec("/some/file/on/disk/package-1.2.3-2.tar.bz2"))
            == "*[url=file:///some/file/on/disk/package-1.2.3-2.tar.bz2]"
        )


def test_dist():
    dst = Dist("defaults::foo-1.2.3-4.tar.bz2")
    a = MatchSpec(dst)
    b = MatchSpec(a)
    c = MatchSpec(dst, optional=True, target="burg")
    d = MatchSpec(a, build="5")

    assert a == b
    assert hash(a) == hash(b)
    assert a is b

    assert a != c
    assert hash(a) != hash(c)

    assert a != d
    assert hash(a) != hash(d)

    p = MatchSpec(channel="defaults", name="python", version=VersionSpec("3.5*"))
    assert p.match(
        Dist(
            channel="defaults",
            dist_name="python-3.5.3-1",
            name="python",
            version="3.5.3",
            build_string="1",
            build_number=1,
            base_url=None,
            platform=None,
        )
    )

    assert not p.match(
        Dist(
            channel="defaults",
            dist_name="python-3.6.0-0",
            name="python",
            version="3.6.0",
            build_string="0",
            build_number=0,
            base_url=None,
            platform=None,
        )
    )

    assert p.match(
        Dist(
            channel="defaults",
            dist_name="python-3.5.1-0",
            name="python",
            version="3.5.1",
            build_string="0",
            build_number=0,
            base_url=None,
            platform=None,
        )
    )
    assert p.match(
        PackageRecord(
            name="python",
            version="3.5.1",
            build="0",
            build_number=0,
            depends=(
                "openssl 1.0.2*",
                "readline 6.2*",
                "sqlite",
                "tk 8.5*",
                "xz 5.0.5",
                "zlib 1.2*",
                "pip",
            ),
            channel=Channel(
                scheme="https",
                auth=None,
                location="repo.anaconda.com",
                token=None,
                name="pkgs/main",
                platform="osx-64",
                package_filename=None,
            ),
            subdir="osx-64",
            fn="python-3.5.1-0.tar.bz2",
            md5="a813bc0a32691ab3331ac9f37125164c",
            size=14678857,
            priority=0,
            url="https://repo.anaconda.com/pkgs/main/osx-64/python-3.5.1-0.tar.bz2",
        )
    )


def test_index_record():
    dst = Dist("defaults::foo-1.2.3-4.tar.bz2")
    rec = DPkg(dst)
    a = MatchSpec(dst)
    b = MatchSpec(rec)
    assert b.match(rec.dump())
    assert b.match(rec)
    assert a.match(rec)


def test_strictness():
    assert MatchSpec("foo").strictness == 1
    assert MatchSpec("foo 1.2").strictness == 2
    assert MatchSpec("foo 1.2 3").strictness == 3
    assert MatchSpec("foo 1.2 3 [channel=burg]").strictness == 3
    # Seems odd, but this is needed for compatibility
    assert MatchSpec("test* 1.2").strictness == 3
    assert MatchSpec("foo", build_number=2).strictness == 3


def test_build_number_and_filename():
    ms = MatchSpec("zlib 1.2.7 0")
    assert ms.get_exact_value("name") == "zlib"
    assert ms.get_exact_value("version") == "1.2.7"
    assert ms.get_exact_value("build") == "0"
    assert ms._to_filename_do_not_use() == "zlib-1.2.7-0.tar.bz2"


def test_openssl_match():
    dst = Dist("defaults::openssl-1.0.1_-4")
    assert MatchSpec("openssl>=1.0.1_").match(DPkg(dst))
    assert not MatchSpec("openssl>=1.0.1").match(DPkg(dst))


def test_track_features_match():
    dst = Dist("defaults::foo-1.2.3-4.tar.bz2")
    a = MatchSpec(features="test")
    assert str(a) == "*[features=test]"
    assert not a.match(DPkg(dst))
    assert not a.match(DPkg(dst, track_features=""))

    a = MatchSpec(track_features="test")
    assert a.match(DPkg(dst, track_features="test"))
    assert not a.match(DPkg(dst, track_features="test2"))
    assert not a.match(DPkg(dst, track_features="test me"))
    assert not a.match(DPkg(dst, track_features="you test"))
    assert not a.match(DPkg(dst, track_features="you test me"))
    assert a.get_exact_value("track_features") == frozenset(("test",))

    b = MatchSpec(track_features="mkl")
    assert not b.match(DPkg(dst))
    assert b.match(DPkg(dst, track_features="mkl"))
    assert b.match(DPkg(dst, track_features="mkl"))
    assert not b.match(DPkg(dst, track_features="mkl debug"))
    assert not b.match(DPkg(dst, track_features="debug"))

    c = MatchSpec(track_features="nomkl")
    assert not c.match(DPkg(dst))
    assert not c.match(DPkg(dst, track_features="mkl"))
    assert c.match(DPkg(dst, track_features="nomkl"))
    assert not c.match(DPkg(dst, track_features="nomkl debug"))

    # regression test for #6860
    d = MatchSpec(track_features="")
    assert d.get_exact_value("track_features") == frozenset()
    d = MatchSpec(track_features=" ")
    assert d.get_exact_value("track_features") == frozenset()
    d = MatchSpec(track_features=("", ""))
    assert d.get_exact_value("track_features") == frozenset()
    d = MatchSpec(track_features=("", "", "test"))
    assert d.get_exact_value("track_features") == frozenset(("test",))


def test_bracket_matches():
    record = {
        "name": "numpy",
        "version": "1.11.0",
        "build": "py34_7",
        "build_number": 7,
    }

    assert MatchSpec("numpy<2").match(record)
    assert MatchSpec("numpy[version=<2]").match(record)
    assert not MatchSpec("numpy>2").match(record)
    assert not MatchSpec("numpy[version='>2']").match(record)

    assert MatchSpec("numpy[build_number='7']").match(record)
    assert MatchSpec("numpy[build_number='<8']").match(record)
    assert not MatchSpec("numpy[build_number='>7']").match(record)
    assert MatchSpec("numpy[build_number='>=7']").match(record)

    assert MatchSpec("numpy ~=1.10").match(record)
    assert MatchSpec("numpy~=1.10").match(record)


def test_bracket_version_without_equals_v3(match_spec_v3):
    """The v3 parser (rattler solver) handles numpy[version<2] with a deprecation warning."""
    record = {
        "name": "numpy",
        "version": "1.11.0",
        "build": "py34_7",
        "build_number": 7,
    }

    with pytest.deprecated_call(match="Please use `version='<2'`"):
        badspec = MatchSpec("numpy[version<2]")
        assert badspec.version
        assert badspec.match(record)


def test_license_match():
    record = {
        "name": "numpy",
        "version": "1.11.0",
        "build": "py34_7",
        "build_number": 7,
        "license": "LGPLv3+",
        "license_family": "LGPL",
    }
    assert MatchSpec("*[license_family='LGPL']").match(record)
    assert MatchSpec("*[license_family='lgpl']").match(record)
    assert MatchSpec("*[license_family='*GP*']").match(record)
    assert MatchSpec("*[license_family='*gp*']").match(record)
    assert MatchSpec("*[license_family='*GPL*']").match(record)
    assert MatchSpec("*[license_family='*gpl*']").match(record)

    assert MatchSpec("*[license='*gpl*']").match(record)
    assert MatchSpec("*[license='*v3+']").match(record)


@pytest.mark.parametrize(
    "spec,expected_result",
    [
        ("python", "python"),
        ("python=2.6", "python=2.6"),
        ("python=2.6*", "python=2.6"),
        ("ipython=0.13.2", "ipython=0.13.2"),
        ("ipython=0.13.0", "ipython=0.13.0"),
        ("ipython==0.13.0", "ipython==0.13.0"),
        ("foo=1.3.0=3", "foo==1.3.0=3"),
    ],
)
def test_simple(spec, expected_result):
    assert str(MatchSpec(spec)) == expected_result


@pytest.mark.parametrize(
    "spec,expected_result",
    [
        ("foo>=1.3", "foo[version='>=1.3']"),
        ("zope.int>=1.3,<3.0", "zope.int[version='>=1.3,<3.0']"),
        ("numpy >=1.9", "numpy[version='>=1.9']"),
    ],
)
def test_pip_style(spec, expected_result):
    assert str(MatchSpec(spec)) == expected_result


def test_invalid_match_spec():
    with pytest.raises(InvalidMatchSpec):
        str(MatchSpec("!xyz 1.3"))


@pytest.mark.parametrize(
    "spec,match",
    [
        ("'package'", "invalid characters"),
        ('"package"', "invalid characters"),
        ("pack@ge", "invalid characters"),
        ("pkg..name", "invalid package name"),
        ("pkg--name", "invalid package name"),
        (".pkg", "invalid package name"),
        ("-pkg", "invalid package name"),
    ],
)
def test_invalid_package_name_rejected(spec, match):
    """Invalid package names must raise InvalidMatchSpec (CEP-26)."""
    with pytest.raises(InvalidMatchSpec, match=match):
        MatchSpec(spec)


@pytest.mark.parametrize(
    "spec",
    [
        "numpy",
        "my-package",
        "my_package",
        "my.package",
        "r-base",
        "python-dateutil",
        "_openmp_mutex",
        "_pkg",
        "__glibc",
        "__unix",
    ],
)
def test_valid_package_names(spec):
    """Valid CEP-26 package names must be accepted."""
    ms = MatchSpec(spec)
    assert ms.name == spec


def cb_form(spec_str):
    return MatchSpec(spec_str).conda_build_form()


def test_invalid():
    assert spec_from_line("=") is None
    assert spec_from_line("foo 1.0") is None


def test_comment():
    assert spec_from_line("foo # comment") == "foo" == cb_form("foo # comment")
    assert spec_from_line("foo ## comment") == "foo" == cb_form("foo ## comment")


def test_conda_style():
    assert spec_from_line("foo") == "foo" == cb_form("foo")
    assert spec_from_line("foo=1.0=2") == "foo 1.0 2" == cb_form("foo=1.0=2")

    # assert spec_from_line('foo=1.0*') == 'foo 1.0.*' == cb_form('foo=1.0*')
    # assert spec_from_line('foo=1.0|1.2') == 'foo 1.0|1.2' == cb_form('foo=1.0|1.2')
    # assert spec_from_line('foo=1.0') == 'foo 1.0' == cb_form('foo=1.0')


def test_pip_style2():
    assert spec_from_line("foo>=1.0") == "foo >=1.0" == cb_form("foo>=1.0")
    assert spec_from_line("foo >=1.0") == "foo >=1.0" == cb_form("foo >=1.0")
    assert (
        spec_from_line("FOO-Bar >=1.0") == "foo-bar >=1.0" == cb_form("FOO-Bar >=1.0")
    )
    assert spec_from_line("foo >= 1.0") == "foo >=1.0" == cb_form("foo >= 1.0")
    assert spec_from_line("foo > 1.0") == "foo >1.0" == cb_form("foo > 1.0")
    assert spec_from_line("foo != 1.0") == "foo !=1.0" == cb_form("foo != 1.0")
    assert spec_from_line("foo <1.0") == "foo <1.0" == cb_form("foo <1.0")
    assert (
        spec_from_line("foo >=1.0 , < 2.0")
        == "foo >=1.0,<2.0"
        == cb_form("foo >=1.0 , < 2.0")
    )


def test_parse_spec_str_tarball_url():
    url = "https://repo.anaconda.com/pkgs/main/linux-64/_license-1.1-py27_1.tar.bz2"
    assert _parse_spec_str_v3(url) == {
        "channel": "defaults",
        "subdir": "linux-64",
        "name": "_license",
        "version": "1.1",
        "build": "py27_1",
        "fn": "_license-1.1-py27_1.tar.bz2",
        "url": url,
    }

    url = "https://conda.anaconda.org/conda-canary/linux-64/conda-4.3.21.post699+1dab973-py36h4a561cd_0.tar.bz2"
    assert _parse_spec_str_v3(url) == {
        "channel": "conda-canary",
        "subdir": "linux-64",
        "name": "conda",
        "version": "4.3.21.post699+1dab973",
        "build": "py36h4a561cd_0",
        "fn": "conda-4.3.21.post699+1dab973-py36h4a561cd_0.tar.bz2",
        "url": url,
    }

    url = "https://conda.anaconda.org/conda-canary/linux-64/conda-4.3.21.post699+1dab973-py36h4a561cd_0.conda"
    assert _parse_spec_str_v3(url) == {
        "channel": "conda-canary",
        "subdir": "linux-64",
        "name": "conda",
        "version": "4.3.21.post699+1dab973",
        "build": "py36h4a561cd_0",
        "fn": "conda-4.3.21.post699+1dab973-py36h4a561cd_0.conda",
        "url": url,
    }


def test_parse_spec_str_no_brackets():
    assert _parse_spec_str_v3("numpy") == {
        "_original_spec_str": "numpy",
        "name": "numpy",
    }
    # For whatever reason "numpy=" is allowed and will be interpreted as "numpy"
    assert _parse_spec_str_v3("numpy=") == {
        "_original_spec_str": "numpy=",
        "name": "numpy",
    }
    assert _parse_spec_str_v3("defaults::numpy") == {
        "_original_spec_str": "defaults::numpy",
        "channel": "defaults",
        "name": "numpy",
    }
    assert _parse_spec_str_v3("https://repo.anaconda.com/pkgs/free::numpy") == {
        "_original_spec_str": "https://repo.anaconda.com/pkgs/free::numpy",
        "channel": "https://repo.anaconda.com/pkgs/free",
        "name": "numpy",
    }
    assert _parse_spec_str_v3("defaults::numpy=1.8") == {
        "_original_spec_str": "defaults::numpy=1.8",
        "channel": "defaults",
        "name": "numpy",
        "version": "1.8*",
    }
    assert _parse_spec_str_v3("defaults::numpy =1.8") == {
        "_original_spec_str": "defaults::numpy =1.8",
        "channel": "defaults",
        "name": "numpy",
        "version": "1.8*",
    }
    assert _parse_spec_str_v3("defaults::numpy=1.8=py27_0") == {
        "_original_spec_str": "defaults::numpy=1.8=py27_0",
        "channel": "defaults",
        "name": "numpy",
        "version": "1.8",
        "build": "py27_0",
    }
    assert _parse_spec_str_v3("defaults::numpy 1.8 py27_0") == {
        "_original_spec_str": "defaults::numpy 1.8 py27_0",
        "channel": "defaults",
        "name": "numpy",
        "version": "1.8",
        "build": "py27_0",
    }


def test_parse_spec_str_with_brackets():
    assert _parse_spec_str_v3("defaults::numpy[channel=anaconda]") == {
        "_original_spec_str": "defaults::numpy[channel=anaconda]",
        "channel": "anaconda",
        "name": "numpy",
    }
    assert _parse_spec_str_v3("defaults::numpy 1.8 py27_0[channel=anaconda]") == {
        "_original_spec_str": "defaults::numpy 1.8 py27_0[channel=anaconda]",
        "channel": "anaconda",
        "name": "numpy",
        "version": "1.8",
        "build": "py27_0",
    }
    assert _parse_spec_str_v3(
        "defaults::numpy=1.8=py27_0 [channel=anaconda,version=1.9, build=3]"
    ) == {
        "_original_spec_str": "defaults::numpy=1.8=py27_0 [channel=anaconda,version=1.9, build=3]",
        "channel": "anaconda",
        "name": "numpy",
        "version": "1.9",
        "build": "3",
    }
    assert _parse_spec_str_v3(
        "defaults::numpy=1.8=py27_0 [channel='anaconda',version=\">=1.8,<2|1.9\", build='3']"
    ) == {
        "_original_spec_str": "defaults::numpy=1.8=py27_0 [channel='anaconda',version=\">=1.8,<2|1.9\", build='3']",
        "channel": "anaconda",
        "name": "numpy",
        "version": ">=1.8,<2|1.9",
        "build": "3",
    }

    # Ensure 'name' within brackets can't override the name specified outside of brackets
    assert _parse_spec_str_v3(
        "tensorflow[name=* version=* md5=253b922ecdb5a30884875948b8904983]"
    ) == {
        "_original_spec_str": "tensorflow[name=* version=* md5=253b922ecdb5a30884875948b8904983]",
        "name": "tensorflow",
        "version": "*",
        "md5": "253b922ecdb5a30884875948b8904983",
    }
    assert _parse_spec_str_v3("tensorflow[name=pytorch]") == {
        "_original_spec_str": "tensorflow[name=pytorch]",
        "name": "tensorflow",
    }

    assert _parse_spec_str_v3(
        "defaults::numpy=1.8=py27_0 [name=\"pytorch\" channel='anaconda',version=\">=1.8,<2|1.9\", build='3']"
    ) == {
        "_original_spec_str": "defaults::numpy=1.8=py27_0 [name=\"pytorch\" channel='anaconda',version=\">=1.8,<2|1.9\", build='3']",
        "channel": "anaconda",
        "name": "numpy",
        "version": ">=1.8,<2|1.9",
        "build": "3",
    }


def test_star_name():
    assert _parse_spec_str_v3("* 2.7.4") == {
        "_original_spec_str": "* 2.7.4",
        "name": "*",
        "version": "2.7.4",
    }
    assert _parse_spec_str_v3("* >=1.3 2") == {
        "_original_spec_str": "* >=1.3 2",
        "name": "*",
        "version": ">=1.3",
        "build": "2",
    }


def test_parse_equal_equal():
    assert _parse_spec_str_v3("numpy==1.7") == {
        "_original_spec_str": "numpy==1.7",
        "name": "numpy",
        "version": "1.7",
    }
    assert _parse_spec_str_v3("numpy ==1.7") == {
        "_original_spec_str": "numpy ==1.7",
        "name": "numpy",
        "version": "1.7",
    }
    assert _parse_spec_str_v3("numpy=1.7") == {
        "_original_spec_str": "numpy=1.7",
        "name": "numpy",
        "version": "1.7*",
    }
    assert _parse_spec_str_v3("numpy =1.7") == {
        "_original_spec_str": "numpy =1.7",
        "name": "numpy",
        "version": "1.7*",
    }
    assert _parse_spec_str_v3("numpy !=1.7") == {
        "_original_spec_str": "numpy !=1.7",
        "name": "numpy",
        "version": "!=1.7",
    }


def test_parse_hard():
    assert _parse_spec_str_v3("numpy~=1.7.1") == {
        "_original_spec_str": "numpy~=1.7.1",
        "name": "numpy",
        "version": "~=1.7.1",
    }
    assert _parse_spec_str_v3("numpy>1.8,<2|==1.7") == {
        "_original_spec_str": "numpy>1.8,<2|==1.7",
        "name": "numpy",
        "version": ">1.8,<2|==1.7",
    }
    assert _parse_spec_str_v3("numpy >1.8,<2|==1.7,!=1.9,~=1.7.1 py34_0") == {
        "_original_spec_str": "numpy >1.8,<2|==1.7,!=1.9,~=1.7.1 py34_0",
        "name": "numpy",
        "version": ">1.8,<2|==1.7,!=1.9,~=1.7.1",
        "build": "py34_0",
    }
    assert _parse_spec_str_v3("*>1.8,<2|==1.7") == {
        "_original_spec_str": "*>1.8,<2|==1.7",
        "name": "*",
        "version": ">1.8,<2|==1.7",
    }
    assert _parse_spec_str_v3("* >1.8,<2|==1.7") == {
        "_original_spec_str": "* >1.8,<2|==1.7",
        "name": "*",
        "version": ">1.8,<2|==1.7",
    }

    assert _parse_spec_str_v3("* 1 *") == {
        "_original_spec_str": "* 1 *",
        "name": "*",
        "version": "1",
        "build": "*",
    }
    assert _parse_spec_str_v3("* * openblas_0") == {
        "_original_spec_str": "* * openblas_0",
        "name": "*",
        "version": "*",
        "build": "openblas_0",
    }
    assert _parse_spec_str_v3("* * *") == {
        "_original_spec_str": "* * *",
        "name": "*",
        "version": "*",
        "build": "*",
    }
    assert _parse_spec_str_v3("* *") == {
        "_original_spec_str": "* *",
        "name": "*",
        "version": "*",
    }


@pytest.mark.xfail(
    reason="boolean ops in space-separated build string not handled, see #15385"
)
@pytest.mark.parametrize(
    "spec_str,expected_build",
    [
        ("mypkg 1.2.3 py310|*gpu*", "py310|*gpu*"),
        ("mypkg 1.2.3 py310,*gpu*", "py310,*gpu*"),
    ],
)
def test_boolean_operator_in_space_separated_build(spec_str, expected_build):
    """Boolean operators in the build position of space-separated specs should not
    be folded into the version field.

    See https://github.com/conda/conda/issues/15385
    """
    ms = MatchSpec(spec_str)
    assert ms.version == VersionSpec("1.2.3")
    assert ms.get("build") == expected_build


def test_parse_errors():
    with pytest.raises(InvalidMatchSpec):
        _parse_spec_str_v3("!xyz 1.3")


@pytest.mark.xfail(reason="bare '=' with no version value should raise, see #12046")
def test_bare_equals_operator_raises():
    """A bare '=' with no following version value should raise InvalidMatchSpec.

    Single '=' in conda means glob match (e.g. ``foo=1.0`` → ``1.0*``), but
    ``foo=`` with nothing after it is not a valid spec.
    See https://github.com/conda/conda/issues/12046
    """
    with pytest.raises(InvalidMatchSpec):
        MatchSpec("foo=")


def test_parse_channel_subdir():
    assert _parse_spec_str_v3("conda-forge::foo>=1.0") == {
        "_original_spec_str": "conda-forge::foo>=1.0",
        "channel": "conda-forge",
        "name": "foo",
        "version": ">=1.0",
    }

    assert _parse_spec_str_v3("conda-forge/linux-32::foo>=1.0") == {
        "_original_spec_str": "conda-forge/linux-32::foo>=1.0",
        "channel": "conda-forge",
        "subdir": "linux-32",
        "name": "foo",
        "version": ">=1.0",
    }

    assert _parse_spec_str_v3("*/linux-32::foo>=1.0") == {
        "_original_spec_str": "*/linux-32::foo>=1.0",
        "channel": "*",
        "subdir": "linux-32",
        "name": "foo",
        "version": ">=1.0",
    }


def test_parse_parens():
    assert _parse_spec_str_v3("conda-forge::foo[build=3](target=blarg,optional)") == {
        "_original_spec_str": "conda-forge::foo[build=3](target=blarg,optional)",
        "channel": "conda-forge",
        "name": "foo",
        "build": "3",
        # "target": "blarg",  # suppressing these for now
        # "optional": True,
    }


@pytest.mark.xfail(reason="parentheses in version not yet supported, see #15654")
@pytest.mark.parametrize(
    "spec_str,expected_version",
    [
        ("foo (>=1,<2)|>3", "(>=1,<2)|>3"),
        ("* >=3,(<4|<5)", ">=3,(<4|<5)"),
        ("numpy >=1.8,(<2|>=1.7.1)", ">=1.8,(<2|>=1.7.1)"),
        ("python (>=3.8,<3.10)|(>=3.11,<3.13)", "(>=3.8,<3.10)|(>=3.11,<3.13)"),
    ],
)
def test_version_with_parentheses(spec_str, expected_version):
    """Parentheses for precedence in version expressions should be preserved.

    See https://github.com/conda/conda/issues/15654
    and https://github.com/conda/conda/issues/14242
    Fix tracked in https://github.com/conda/conda/pull/15662
    """
    ms = MatchSpec(spec_str)
    assert ms.version == VersionSpec(expected_version)


def test_parse_build_number_brackets():
    assert _parse_spec_str_v3("python[build_number=3]") == {
        "_original_spec_str": "python[build_number=3]",
        "name": "python",
        "build_number": "3",
    }
    assert _parse_spec_str_v3("python[build_number='>3']") == {
        "_original_spec_str": "python[build_number='>3']",
        "name": "python",
        "build_number": ">3",
    }
    assert _parse_spec_str_v3("python[build_number='>=3']") == {
        "_original_spec_str": "python[build_number='>=3']",
        "name": "python",
        "build_number": ">=3",
    }

    assert _parse_spec_str_v3("python[build_number='<3']") == {
        "_original_spec_str": "python[build_number='<3']",
        "name": "python",
        "build_number": "<3",
    }
    assert _parse_spec_str_v3("python[build_number='<=3']") == {
        "_original_spec_str": "python[build_number='<=3']",
        "name": "python",
        "build_number": "<=3",
    }

    # # these don't work right now, should they?
    # assert _parse_spec_str_v3("python[build_number<3]") == {
    #     "name": "python",
    #     "build_number": '<3',
    # }
    # assert _parse_spec_str_v3("python[build_number<=3]") == {
    #     "name": "python",
    #     "build_number": '<=3',
    # }

    # # these don't work right now, should they?
    # assert _parse_spec_str_v3("python[build_number>3]") == {
    #     "name": "python",
    #     "build_number": '>3',
    # }
    # assert _parse_spec_str_v3("python[build_number>=3]") == {
    #     "name": "python",
    #     "build_number": '>=3',
    # }


def test_dist_str():
    for ext in (CONDA_PACKAGE_EXTENSION_V1, CONDA_PACKAGE_EXTENSION_V2):
        m1 = MatchSpec.from_dist_str(f"anaconda/{context.subdir}::python-3.6.6-0{ext}")
        m2 = MatchSpec.from_dist_str(f"anaconda/{context.subdir}::python-3.6.6-0")
        m3 = MatchSpec.from_dist_str(
            f"https://someurl.org/anaconda/{context.subdir}::python-3.6.6-0{ext}"
        )
        m4 = MatchSpec.from_dist_str(f"python-3.6.6-0{ext}")
        m5 = MatchSpec.from_dist_str(
            f"https://someurl.org/anaconda::python-3.6.6-0{ext}"
        )

        pref = DPkg(f"anaconda::python-3.6.6-0{ext}")
        pref.url = f"https://someurl.org/anaconda/{context.subdir}"
        # URL-form specs (m3, m5) require strict Channel equality against
        # the record's channel, so the record needs the URL-form Channel here
        pref.channel = Channel("https://someurl.org/anaconda")

        assert m1.match(pref)
        assert m2.match(pref)
        assert m3.match(pref)
        assert m4.match(pref)
        pref.url = "https://someurl.org/anaconda"

        pref_dict = {
            "name": "python",
            "version": "3.6.6",
            "build": "0",
            "build_number": 0,
            "channel": Channel("https://someurl.org/anaconda"),
            "fn": f"python-3.6.6-0{ext}",
            "md5": "012345789",
            "url": "https://someurl.org/anaconda",
        }
        assert m5.match(pref_dict)


def test_merge_single_name():
    specs = (
        MatchSpec("exact"),
        MatchSpec("exact 1.2.3 1"),
        MatchSpec("exact >1.0,<2"),
    )
    merged_specs = MatchSpec.merge(specs)
    print(merged_specs)
    assert len(merged_specs) == 1
    merged_spec = merged_specs[0]
    print(merged_spec)
    assert str(merged_spec) == "exact[version='1.2.3,>1.0,<2',build=1]"
    assert merged_spec.match(
        {
            "name": "exact",
            "version": "1.2.3",
            "build": "1",
            "build_number": 1,
        }
    )
    assert not merged_spec.match(
        {
            "name": "exact",
            "version": "1.2.2",
            "build": "1",
            "build_number": 1,
        }
    )

    specs = (MatchSpec("exact 1.2.3 1"), MatchSpec("exact 1.2.3 2"))
    with pytest.raises(ValueError):
        MatchSpec.merge(specs)

    merged_specs = MatchSpec.merge((MatchSpec("exact 1.2.3 1"),))
    assert len(merged_specs) == 1
    assert str(merged_specs[0]) == "exact==1.2.3=1"


def test_merge_multiple_name():
    specs = tuple(
        MatchSpec(s)
        for s in (
            "exact",
            "exact 1.2.3 1",
            "bounded >=1.0,<2.0",
            "bounded >=1.5",
            "bounded <=1.8",
            "exact >1.0,<2",
        )
    )
    merged_specs = MatchSpec.merge(specs)
    print(merged_specs)
    assert len(merged_specs) == 2

    exact_spec = next(s for s in merged_specs if s.name == "exact")
    bounded_spec = next(s for s in merged_specs if s.name == "bounded")

    assert str(exact_spec) == "exact[version='1.2.3,>1.0,<2',build=1]"
    assert str(bounded_spec) == "bounded[version='<=1.8,>=1.0,<2.0,>=1.5']"

    assert not bounded_spec.match(
        {
            "name": "bounded",
            "version": "1",
            "build": "6",
            "build_number": 6,
        }
    )
    assert bounded_spec.match(
        {
            "name": "bounded",
            "version": "1.5",
            "build": "7",
            "build_number": 7,
        }
    )
    assert not bounded_spec.match(
        {
            "name": "bounded",
            "version": "2",
            "build": "8",
            "build_number": 8,
        }
    )


def test_channel_merge():
    specs = (MatchSpec("conda-forge::python"), MatchSpec("defaults::python"))
    with pytest.raises(ValueError):
        MatchSpec.merge(specs)

    specs = (MatchSpec("defaults::python"), MatchSpec("conda-forge::python"))
    with pytest.raises(ValueError):
        MatchSpec.merge(specs)

    specs = (MatchSpec("defaults::python"), MatchSpec("defaults::python 1.2.3"))
    merged = MatchSpec.merge(specs)
    assert len(merged) == 1
    assert str(merged[0]) == "defaults::python==1.2.3"

    specs = (MatchSpec("pkgs/main::python"), MatchSpec("defaults::python 1.2.3"))
    merged = MatchSpec.merge(specs)
    assert len(merged) == 1
    assert str(merged[0]) == "defaults::python==1.2.3"

    specs = (MatchSpec("pkgs/free::python"), MatchSpec("pkgs/free::python 1.2.3"))
    merged = MatchSpec.merge(specs)
    assert len(merged) == 1
    assert str(merged[0]) == "pkgs/free::python==1.2.3"


def test_subdir_merge():
    specs = (
        MatchSpec("pkgs/main/linux-64::python"),
        MatchSpec("pkgs/main/linux-32::python"),
    )
    with pytest.raises(ValueError):
        MatchSpec.merge(specs)

    specs = (
        MatchSpec("defaults/win-32::python"),
        MatchSpec("defaults/win-64::python"),
    )
    with pytest.raises(ValueError):
        MatchSpec.merge(specs)

    specs = (
        MatchSpec("pkgs/free/linux-64::python"),
        MatchSpec("pkgs/free::python 1.2.3"),
    )
    merged = MatchSpec.merge(specs)
    assert len(merged) == 1
    assert str(merged[0]) == "pkgs/free/linux-64::python==1.2.3"
    assert merged[0] == MatchSpec(
        channel="pkgs/free", subdir="linux-64", name="python", version="1.2.3"
    )


def test_build_merge():
    specs = (
        MatchSpec("python[build=py27_1]"),
        MatchSpec("python=1.2.3=py27_1"),
        MatchSpec("conda-forge::python<=8"),
    )
    merged = MatchSpec.merge(specs)
    assert len(merged) == 1
    assert str(merged[0]) == "conda-forge::python[version='1.2.3,<=8',build=py27_1]"

    specs = (
        MatchSpec("python[build=py27_1]"),
        MatchSpec("python=1.2.3=1"),
        MatchSpec("conda-forge::python<=8[build=py27_1]"),
    )
    with pytest.raises(ValueError):
        MatchSpec.merge(specs)


def test_build_number_merge():
    specs = (
        MatchSpec("python[build_number=1]"),
        MatchSpec("python=1.2.3=py27_7"),
        MatchSpec("conda-forge::python<=8[build_number=1]"),
    )
    merged = MatchSpec.merge(specs)
    assert len(merged) == 1
    assert (
        str(merged[0])
        == "conda-forge::python[version='1.2.3,<=8',build=py27_7,build_number=1]"
    )

    specs = (
        MatchSpec("python[build_number=2]"),
        MatchSpec("python=1.2.3=py27_7"),
        MatchSpec("python<=8[build_number=1]"),
    )
    with pytest.raises(ValueError):
        MatchSpec.merge(specs)


def test_build_glob_merge():
    red = {
        "name": "my_pkg",
        "version": "1.17.3",
        "build": "red_habc123_3",
        "build_number": 3,
    }
    blue = {**red, "build": "blue_hdef1234_3"}

    no_build = MatchSpec("my_pkg=1.17.*")
    assert no_build.match(red)
    assert no_build.match(blue)

    red_prefix = MatchSpec("my_pkg=1.17.*=red_*")
    assert red_prefix.match(red)
    assert not red_prefix.match(blue)

    blue_prefix = MatchSpec("my_pkg=1.17.*=blue_*")
    assert not blue_prefix.match(red)
    assert blue_prefix.match(blue)

    blue_hash_prefix = MatchSpec("my_pkg=1.17.*=blue_hdef1234_*")
    assert not blue_hash_prefix.match(red)
    assert blue_hash_prefix.match(blue)

    red_exact = MatchSpec(f"my_pkg=1.17.*={red['build']}")
    assert red_exact.match(red)
    assert not red_exact.match(blue)

    red_scalar_wild = MatchSpec("my_pkg=1.17.*=*red*")
    assert red_scalar_wild.match(red)
    assert not red_scalar_wild.match(blue)

    merged, *unmergeable = MatchSpec.merge([red_scalar_wild, red_prefix])
    assert not unmergeable
    assert merged.match(red)
    # resulting build is the regex intersection
    assert merged.get("build") == "^(?=.*red.*)(?:red_.*)$"

    build_tail_2 = MatchSpec("my_pkg=1.17.*=*_2")
    build_tail_3 = MatchSpec("my_pkg=1.17.*=*_3")
    assert build_tail_3.match(red)
    assert build_tail_3.match(blue)

    hash_build_tail_3 = MatchSpec("my_pkg=1.17.*=*_habc123_3")
    assert hash_build_tail_3.match(red)
    assert not hash_build_tail_3.match(blue)

    merged, *unmergeable = MatchSpec.merge(
        [
            no_build,
            red_prefix,
        ]
    )
    assert not unmergeable
    assert merged.match(red)
    assert not merged.match(blue)

    merged, *unmergeable = MatchSpec.merge(
        [
            red_prefix,
            red_exact,
        ]
    )
    assert merged.get("build") == red_exact.get("build")
    assert merged.match(red)
    assert not merged.match(blue)

    merged, *unmergeable = MatchSpec.merge(
        [
            red_exact,
            red_prefix,
        ]
    )
    assert merged.get("build") == red_exact.get("build")
    assert merged.match(red)
    assert not merged.match(blue)

    # prefix + prefix, we keep the longest if compatible
    merged, *unmergeable = MatchSpec.merge(
        [
            blue_prefix,
            blue_hash_prefix,
        ]
    )
    assert merged.get("build") == blue_hash_prefix.get("build")
    assert merged.match(blue)
    assert not merged.match(red)

    # suffix + suffix, we keep the longest if compatible
    merged, *unmergeable = MatchSpec.merge(
        [
            build_tail_3,
            hash_build_tail_3,
        ]
    )
    assert merged.get("build") == hash_build_tail_3.get("build")
    assert merged.match(red)
    assert not merged.match(blue)

    merged, *unmergeable = MatchSpec.merge(
        [
            no_build,
            red_prefix,
            red_scalar_wild,
        ]
    )
    assert not unmergeable
    assert merged.match(red)
    assert not merged.match(blue)

    merged, *unmergeable = MatchSpec.merge(
        [
            no_build,
            red_prefix,
            red_scalar_wild,
            build_tail_3,
        ]
    )
    assert not unmergeable
    assert merged.match(red)
    assert not merged.match(blue)

    # definitely-incompatible combinations
    with pytest.raises(ValueError):
        MatchSpec.merge([red_exact, blue_prefix])

    with pytest.raises(ValueError):
        MatchSpec.merge([blue_prefix, red_exact])

    with pytest.raises(ValueError):
        MatchSpec.merge([blue_prefix, red_prefix])

    with pytest.raises(ValueError):
        MatchSpec.merge([build_tail_2, hash_build_tail_3])


def test_build_glob_merge_channel():
    no_channel = {
        "name": "my_pkg",
        "version": "1.17.3",
        "build": "pyhabc123_3",
        "build_number": 3,
    }
    exact_channel = {**no_channel, "channel": "conda-forge"}
    star_channel = {**no_channel, "channel": "conda-*"}
    non_matching_star_channel = {**no_channel, "channel": "*-adnoc"}

    merged, *unmergeable = MatchSpec.merge(
        [MatchSpec(spec) for spec in (no_channel, exact_channel, star_channel)]
    )
    assert not unmergeable
    assert merged.match(exact_channel)
    assert merged.get("channel") == exact_channel["channel"]

    with pytest.raises(ValueError):
        MatchSpec.merge(
            [MatchSpec(spec) for spec in (exact_channel, non_matching_star_channel)]
        )


@pytest.mark.parametrize("hash_type", ["md5", "sha256"])
def test_hash_merge_with_name(hash_type):
    specs = (
        MatchSpec(f"python[{hash_type}=deadbeef]"),
        MatchSpec("python=1.2.3"),
        MatchSpec(f"conda-forge::python[{hash_type}=deadbeef]"),
    )
    merged = MatchSpec.merge(specs)
    assert len(merged) == 1
    assert str(merged[0]) == f"conda-forge::python=1.2.3[{hash_type}=deadbeef]"

    specs = (
        MatchSpec(f"python[{hash_type}=FFBADD11]"),
        MatchSpec("python=1.2.3"),
        MatchSpec(f"python[{hash_type}=ffbadd11]"),
    )
    with pytest.raises(ValueError):
        MatchSpec.merge(specs)


@pytest.mark.parametrize("hash_type", ["md5", "sha256"])
def test_hash_merge_wo_name(hash_type):
    specs = (
        MatchSpec(f"*[{hash_type}=deadbeef]"),
        MatchSpec(f"*[{hash_type}=FFBADD11]"),
    )
    merged = MatchSpec.merge(specs)
    assert len(merged) == 2
    str_specs = (f"*[{hash_type}=deadbeef]", f"*[{hash_type}=FFBADD11]")
    assert str(merged[0]) in str_specs
    assert str(merged[1]) in str_specs
    assert str(merged[0]) != str(merged[1])


def test_catch_invalid_regexes():
    # Crashing case via fuzzing found via fuzzing. Reported here: https://github.com/conda/conda/issues/11999
    with pytest.raises(InvalidMatchSpec):
        MatchSpec("*/lin(ux-65::f/o>=>1y")
    # Inspired by above crasher
    with pytest.raises(InvalidMatchSpec):
        MatchSpec("^(aaaa$")


@pytest.mark.parametrize(
    "spec",
    (
        "pkg 4.2.2<6.0.0",
        "pkg>=0.10.0,<1.0.0<py312|>=0.13.0,<1.0.0>=py312",
    ),
)
def test_invalid_version_reports_spec(spec):
    with pytest.raises(InvalidMatchSpec) as exc:
        MatchSpec(spec)
    assert spec in str(exc.value)


@pytest.mark.parametrize(
    "build,version,expected_result",
    [
        (None, None, "python"),
        ("*123*", None, "python * *123*"),
        (None, "3.*", "python 3.*"),
        ("*123*", "3.17", "python 3.17 *123*"),
    ],
    ids=["name_only", "build_only", "version_only", "build_version"],
)
def test_conda_build_form(build, version, expected_result):
    """conda_build_form method handles missing values for build and/or version gracefully"""
    kwargs = {"build": build, "version": version}
    # only pass values that are not None
    kwargs = {key: value for key, value in kwargs.items() if value is not None}
    assert MatchSpec("python", **kwargs).conda_build_form() == expected_result


@pytest.mark.parametrize(
    "input_spec,expected_output",
    [
        # Regular case with build string
        ("numpy==1.21.0=py39h1234567_0", "numpy=1.21.0=py39h1234567_0"),
        # No-builds case (fuzzy version)
        ("numpy=1.21.0", "numpy=1.21.0"),
        # With channel prefix
        ("conda-forge::numpy==1.21.0=py39h1234567_0", "numpy=1.21.0=py39h1234567_0"),
        # With channel/subdir prefix
        ("pkgs/main::pandas==1.3.0=py39h123_0", "pandas=1.3.0=py39h123_0"),
        # Simple exact version
        ("python==3.9.7", "python=3.9.7"),
        # With namespace (hypothetical future feature)
        ("scipy==1.7.0=py39h456_0", "scipy=1.7.0=py39h456_0"),
    ],
)
def test_conda_env_form(input_spec, expected_output):
    """Test MatchSpec.conda_env_form() produces correct conda env export format."""
    spec = MatchSpec(input_spec)
    result = spec.conda_env_form()
    assert result == expected_output


def test_conda_env_form_comprehensive():
    """Test conda_env_form() with comprehensive real-world examples."""
    # Test cases that would come from actual Environment.from_prefix usage
    test_cases = [
        # Regular conda packages
        MatchSpec("pkgs/main::numpy==1.21.0=py39h1234567_0"),
        MatchSpec("conda-forge::scipy==1.7.0=py39h9876543_0"),
        # No-builds versions
        MatchSpec("pandas=1.3.0"),
        MatchSpec("matplotlib=3.5.0"),
        # Simple names
        MatchSpec("pip==21.2.4=py39h_0"),
    ]

    expected_results = [
        "numpy=1.21.0=py39h1234567_0",
        "scipy=1.7.0=py39h9876543_0",
        "pandas=1.3.0",
        "matplotlib=3.5.0",
        "pip=21.2.4=py39h_0",
    ]

    for spec, expected in zip(test_cases, expected_results):
        result = spec.conda_env_form()
        assert result == expected, (
            f"Expected {expected!r}, got {result!r} for spec {spec}"
        )


def test_no_triple_equals_roundtrip():
    """Regression test for https://github.com/conda/conda/issues/15123"""
    ms = MatchSpec('numpy[version="=2"]')
    assert "===" not in str(ms)
    assert str(ms) == "numpy=2"
    assert MatchSpec("numpy=2").version == ms.version


def test_double_equals_version_consistency():
    """Regression test for https://github.com/conda/conda/issues/13932

    Without a build string, ``==`` was stripped from the version representation
    while the presence of a build string preserved it, creating an inconsistency.
    """
    ms_no_build = MatchSpec("awscli==2.15.37")
    ms_with_build = MatchSpec("awscli==2.15.37=wghq")
    assert ms_no_build.get("version") == ms_with_build.get("version")
    assert str(ms_no_build) == "awscli==2.15.37"
    assert str(ms_with_build) == "awscli==2.15.37=wghq"


def test_conditional_specs(match_spec_v3):
    # should not be present
    assert MatchSpec("python").get("when") is None

    # This is the normal syntax
    input_spec = "python[when=__win]"
    ms = MatchSpec(input_spec)
    assert ms.get("when") == "__win"
    assert str(ms) == input_spec

    assert isinstance(hash(ms), int)

    # This is the normal syntax, with version and build string
    ms = MatchSpec("python 2.* *cpython*[when=__win]")
    assert ms.get("when") == "__win"
    assert str(ms) == "python=2[build=*cpython*,when=__win]"

    # This is the normal syntax, with version in brackets
    ms = MatchSpec("python[version=2,when=__win]")
    assert ms.get("when") == "__win"
    assert str(ms) == "python==2[when=__win]"

    # test space and quotes normalization
    assert (
        str(MatchSpec("python [when=__win]"))
        == str(MatchSpec("python [when='__win']"))
        == str(MatchSpec('python [when="__win"]'))
        == "python[when=__win]"
    )

    # More complex when spec with its own version specifier
    for when in (
        "python<3.10",
        "'python>=3.9,<=3.11'",  # this MUST be quoted; otherwise the comma is interpreted as a separator
        "python[version='<=3.11']",
    ):
        inp = MatchSpec(f"tomli[when={when}]")
        parsed_when_ms = MatchSpec(inp.get("when"))

        assert str(parsed_when_ms) == str(MatchSpec(when.strip("'")))

    # Roundtrip
    assert MatchSpec(str(MatchSpec("package[when=__unix]"))) == MatchSpec(
        "package[when=__unix]"
    )

    # These MUST raise
    for spec in (
        "python[when='package[when='__unix']']",  # nested when
        "python[when='package[build=]']",  # malformed when spec
        "python[when='package[build]']",  # malformed when spec
    ):
        with pytest.raises(InvalidMatchSpec):
            MatchSpec(spec)

    # More complex when spec has boolean logic and parentheses
    for when in (
        "(__linux or __osx)",
        "(python!=3.0 and python!=3.1)",
        "(__unix and python[version='>=3.10'])",
        '(__unix and python[version=">=3.10"])',
    ):
        spec = MatchSpec(f"package[when='{when}']")

        assert spec.get("when") == when


@pytest.mark.xfail(reason="Pending implementation")
def test_conditional_specs_merge(match_spec_v3):
    merged, unmerged = MatchSpec.merge(["pkg[when=__linux", "pkg[when=__osx]"])
    assert not unmerged
    assert merged.get("when") == "(__linux) and (__osx)"
    merged, unmerged = MatchSpec.merge(
        ["pkg[when=__linux", "pkg[when=__osx]"], union=True
    )
    assert not unmerged
    assert merged.get("when") == "(__linux) or (__osx)"


@pytest.mark.xfail(reason="Pending implementation")
def test_conditional_specs_match(match_spec_v3):
    with pytest.raises(ValueError):
        # Static matching without a solver are not specified for 'when'
        MatchSpec("pkg[when=__unix]").match({"name": "pkg"})


def test_extra_specs(match_spec_v3):
    # should not be present
    assert MatchSpec("python").get("extras") is None

    # This is the string syntax
    input_spec = "python[extras=group1]"
    ms = MatchSpec(input_spec)
    assert ms.name == "python"
    # It should always store groups as lists internally
    assert ms.get("extras") == ("group1",)
    assert str(ms) == "python[extras=['group1']]"

    assert isinstance(hash(ms), int)

    # This is the list syntax, single item
    input_spec = "python[extras=[group1]]"
    ms = MatchSpec(input_spec)
    assert ms.name == "python"
    assert ms.get("extras") == ("group1",)
    assert str(ms) == "python[extras=['group1']]"

    # This is the list syntax, with all types of delimiters and quoting
    for value in (
        "a,b",
        "a, b",
        "a ,b",
        "a , b",
        "a  , b ",
        "a, 'b'",
        "'a' , 'b'",
    ):
        input_spec = f"python[extras=[{value}]]"
        ms = MatchSpec(input_spec)
        assert ms.name == "python"
        assert ms.get("extras") == ("a", "b")
        assert str(ms) == "python[extras=['a', 'b']]"

    for value in (
        '"a,b"',
        "'a,b'",
        '"a, b"',
        "'a, b'",
    ):
        ms = MatchSpec(f"python[extras={value}]")
        assert ms.get("extras") == ("a", "b")

    assert MatchSpec("httpx[extras=http2,cli]").get("extras") == ("http2", "cli")
    assert MatchSpec("python[extras=a,b]").get("extras") == ("a", "b")

    # Trailing comma is accepted (YAML flow-sequence semantics) and normalizes silently
    assert MatchSpec("pkg[extras=[a,]]").get("extras") == ("a",)

    # Extra names cannot contain internal whitespace.
    with pytest.raises(InvalidMatchSpec):
        MatchSpec("package[extras=[a b]]")

    # Roundtrip
    assert MatchSpec(str(MatchSpec("package[extras=[a, b]]"))) == MatchSpec(
        "package[extras=[a, b]]"
    )

    # Ensure YAML parsing doesn't mess with values
    assert MatchSpec(
        "package[extras=[yes, no, '0', '1', 'true', 'false', 'null', none]]"
    ).get("extras") == ("yes", "no", "0", "1", "true", "false", "null", "none")

    # Using Python syntax for extras is not supported, but let's error out usefully
    # This used to be silently swallowed.
    with pytest.raises(InvalidMatchSpec, match=r"did you mean `extras=\[a\]`"):
        MatchSpec("package[a]")
    with pytest.raises(InvalidMatchSpec, match=r"did you mean `extras=\[a,b\]`"):
        MatchSpec("package[a,b]")


@pytest.fixture(params=["libmamba", "classic", "rattler"])
def any_solver(request):
    """Parse MatchSpec strings under every solver (the parser must not depend on it)."""
    request.getfixturevalue(f"solver_{request.param}")
    _PARSE_CACHE.clear()
    yield request.param
    _PARSE_CACHE.clear()


@pytest.mark.parametrize(
    "spec,name,channel,extras",
    [
        ("httpx2[extras=cli,http2]", "httpx2", None, ("cli", "http2")),
        ("httpx2[extras=[cli,http2]]", "httpx2", None, ("cli", "http2")),
        ("httpx2[extras=[cli, http2]]", "httpx2", None, ("cli", "http2")),
        ("httpx2[extras=[cli]]", "httpx2", None, ("cli",)),
        ("httpx2[extras=cli]", "httpx2", None, ("cli",)),
        (
            "conda-pypi::httpx2[extras=[cli,http2]]",
            "httpx2",
            "conda-pypi",
            ("cli", "http2"),
        ),
    ],
)
def test_extras_list_any_solver(any_solver, spec, name, channel, extras):
    ms = MatchSpec(spec)
    assert ms.name == name
    assert ms.get("extras") == extras
    assert (ms.get("channel").name if ms.get("channel") else None) == channel
    # round trip through str()
    assert MatchSpec(str(ms)) == ms


def test_flags_list_any_solver(any_solver):
    assert MatchSpec("pkg[flags=[cpu,avx2]]").get("flags") == ("cpu", "avx2")


@pytest.mark.parametrize("key", ["extras", "flags"])
@pytest.mark.parametrize("quote", ["", "'", '"'])
@pytest.mark.parametrize("value", ["true", "001", "1e3", "null"])
def test_scalar_names_preserve_spelling_any_solver(any_solver, key, quote, value):
    ms = MatchSpec(f"pkg[{key}={quote}{value}{quote}]")
    assert ms.get(key) == (value,)
    assert MatchSpec(str(ms)) == ms


@pytest.mark.parametrize("key", ["extras", "flags"])
@pytest.mark.parametrize(
    "value",
    [
        "001,true",
        "'001,true'",
        '"001,true"',
        "' 001, true '",
        "001,'true'",
        '001,"true"',
        "'001, \"true\"'",
        "\"001, 'true'\"",
        "['001','true']",
        "\"['001', 'true']\"",
    ],
)
def test_comma_names_preserve_spelling_any_solver(any_solver, key, value):
    ms = MatchSpec(f"pkg[{key}={value}]")
    assert ms.get(key) == ("001", "true")
    assert MatchSpec(str(ms)) == ms


@pytest.mark.parametrize("value", ["*", "'*'", '"*"', "'*:mkl'"])
def test_scalar_flag_globs_parse_any_solver(any_solver, value):
    assert MatchSpec(f"pkg[flags={value}]").get("flags") == (value.strip("'\""),)


@pytest.mark.parametrize(
    "value,expected",
    [
        ("cpu,blas:*", ("cpu", "blas:*")),
        ("'\"cpu\",blas:*'", ("cpu", "blas:*")),
        ("'blas:*,\"cpu\"'", ("blas:*", "cpu")),
    ],
)
def test_comma_flag_globs_parse_any_solver(any_solver, value, expected):
    assert MatchSpec(f"pkg[flags={value}]").get("flags") == expected


@pytest.mark.parametrize(
    "spec,version",
    [
        ("numpy[version<2]", "<2"),
        ("numpy[version>=1.0,<2]", ">=1.0,<2"),
    ],
)
def test_bracket_version_without_equals_any_solver(any_solver, spec, version):
    """The constraint is applied (and deprecated), not silently dropped."""
    with pytest.deprecated_call(match=f"Please use `version='{version}'`"):
        ms = MatchSpec(spec)
    assert ms.get("version") == VersionSpec(version)


@pytest.mark.parametrize("build", ["*", "py39_0", "py39*"])
@pytest.mark.parametrize(
    "version,expected",
    [
        ("=1.2", True),
        ("==1.2", False),
        ("==1.2.3", True),
        ("1.2.*", True),
        (">=1.2,<2", True),
    ],
)
def test_bracket_version_with_build_any_solver(any_solver, version, build, expected):
    record = PackageRecord(
        name="pkg",
        version="1.2.3",
        build="py39_0",
        build_number=0,
        channel="test",
        subdir="noarch",
    )
    spec = f"pkg[version='{version}',build='{build}']"
    assert MatchSpec(spec).match(record) is expected


@pytest.mark.parametrize("version", ["1.2", "1.2.3"])
def test_compact_version_with_build_stays_exact_any_solver(any_solver, version):
    record = PackageRecord(
        name="pkg",
        version=version,
        build="py39_0",
        build_number=0,
        channel="test",
        subdir="noarch",
    )
    assert MatchSpec("pkg=1.2=py39_0").match(record) is (version == "1.2")


@pytest.mark.parametrize("spec", ["numpy[<2]", "numpy[>=1.0]", "package[a,b]"])
def test_bracket_without_key_any_solver(any_solver, spec):
    with pytest.raises(InvalidMatchSpec, match="No key-value pairs found"):
        MatchSpec(spec)


@pytest.mark.parametrize("key", ["extras", "flags"])
@pytest.mark.parametrize("yaml_version", [(1, 1), (1, 2)])
@pytest.mark.parametrize(
    "value", ["true", "false", "null", "yes", "no", "on", "off", "y", "n"]
)
def test_scalar_names_ignore_yaml_version(
    key, yaml_version, value, match_spec_v3, mocker
):
    parser = YAML(typ="rt")
    parser.version = yaml_version
    mocker.patch("conda.common.serialize.yaml._yaml", return_value=parser)

    assert MatchSpec(f"pkg[{key}={value}]").get(key) == (value,)


@pytest.mark.parametrize(
    "spec",
    [
        "pkg[extras=a,b,flags=cpu,gpu]",
        "pkg[flags=cpu,gpu,extras=a,b]",
    ],
)
def test_unquoted_extras_and_flags(spec, match_spec_v3):
    ms = MatchSpec(spec)
    assert ms.get("extras") == ("a", "b")
    assert ms.get("flags") == ("cpu", "gpu")
    assert str(ms) == str(MatchSpec("pkg[extras=[a,b],flags=[cpu,gpu]]"))


def test_unquoted_extras_with_other_fields(match_spec_v3):
    listed = str(MatchSpec("pkg[extras=[a,b],version='1.0']"))
    assert str(MatchSpec("pkg[extras=a,b,version='1.0']")) == listed
    assert str(MatchSpec("pkg[version='1.0',extras=a,b]")) == listed

    with_when = str(MatchSpec("pkg[extras=[a,b],when=__win]"))
    assert str(MatchSpec("pkg[extras=a,b,when=__win]")) == with_when
    assert str(MatchSpec("pkg[when=__win,extras=a,b]")) == with_when


@pytest.mark.parametrize("key", ["extras", "flags"])
def test_unquoted_list_invalid_separators(key, match_spec_v3):
    with pytest.raises(InvalidMatchSpec):
        MatchSpec(f"pkg[{key}=a,,b]")
    with pytest.raises(InvalidMatchSpec):
        MatchSpec(f"pkg[{key}=a,b,,]")
    with pytest.raises(InvalidMatchSpec):
        MatchSpec(f"pkg[{key}=a b]")


@pytest.mark.parametrize("key", ["extras", "flags"])
def test_unquoted_space_separated_fields(key, match_spec_v3):
    ms = MatchSpec(f"pkg[{key}=a version='1.0']")
    assert ms.get(key) == ("a",)
    assert str(ms) == str(MatchSpec(f"pkg[{key}=[a],version='1.0']"))

    if key == "extras":
        ms = MatchSpec("pkg[extras=a flags=cpu]")
        assert ms.get("extras") == ("a",)
        assert ms.get("flags") == ("cpu",)
    else:
        ms = MatchSpec("pkg[flags=cpu extras=a]")
        assert ms.get("flags") == ("cpu",)
        assert ms.get("extras") == ("a",)

    ms = MatchSpec(f"pkg[{key}=a ]")
    assert ms.get(key) == ("a",)


@pytest.mark.parametrize("key", ["extras", "flags"])
def test_unquoted_list_invalid_yaml(key, match_spec_v3):
    with pytest.raises(InvalidMatchSpec, match="Invalid"):
        MatchSpec(f'pkg[{key}=a,"b]')
    with pytest.raises(InvalidMatchSpec, match="Invalid"):
        MatchSpec(f"pkg[{key}=a,*?b]")


@pytest.mark.parametrize("key", ["extras", "flags"])
def test_quoted_or_list_rejects_trailing_junk(key, match_spec_v3):
    with pytest.raises(InvalidMatchSpec, match="Unrecognized content"):
        MatchSpec(f'pkg[{key}="a",b]')
    with pytest.raises(InvalidMatchSpec, match="Unrecognized content"):
        MatchSpec(f"pkg[{key}=[a],b]")
    with pytest.raises(InvalidMatchSpec, match="Unrecognized content"):
        MatchSpec(f"pkg[{key}=[a,b],junk]")


@pytest.mark.xfail(reason="Pending implementation")
def test_extras_specs_merge(match_spec_v3):
    merged, unmerged = MatchSpec.merge(["pkg[extras=[a]]", "pkg[extras=[b]]"])
    assert not unmerged
    assert merged.get("extras") == ("a", "b")
    # We can't OR two extras
    with pytest.raises(ValueError, match="Incompatible component merge"):
        MatchSpec.merge(["pkg[extras=[a]]", "pkg[extras=[b]]"], union=True)


@pytest.mark.xfail(reason="Pending implementation")
def test_extras_specs_match(match_spec_v3):
    """
    Extras match via 'set.issubset' on the dictionary keys
    """
    record = {"name": "pkg", "extras-depends": {"a": [], "b": []}}
    assert MatchSpec("pkg[extras=a]").match()
    assert MatchSpec("pkg[extras=[a, b]]").match(record)
    assert not MatchSpec("pkg[extras=[a, b, c]]").match(record)
    assert not MatchSpec("pkg[extras=c]").match(record)


def test_flags_specs(match_spec_v3):
    # should not be present
    assert MatchSpec("python").get("flags") is None

    # This is the string syntax
    input_spec = "python[flags=cpu]"
    ms = MatchSpec(input_spec)
    # It should always store groups as lists internally
    assert ms.get("flags") == ("cpu",)
    # but serialize to string when there's only one item
    assert str(ms) == "python[flags=['cpu']]"

    assert isinstance(hash(ms), int)

    # This is the list syntax
    input_spec = "python[flags=[cpu,blas:*]]"
    ms = MatchSpec(input_spec)
    assert ms.get("flags") == ("cpu", "blas:*")
    # they get sorted too
    assert str(ms) == "python[flags=['blas:*', 'cpu']]"

    # Ensure YAML parsing doesn't mess with values
    assert MatchSpec(
        "package[flags=[yes, no, '0', '1', 'true', 'false', 'null', none]]"
    ).get("flags") == ("yes", "no", "0", "1", "true", "false", "null", "none")

    for spec in (
        "package[extras=[a]",
        "package[extras=[a, b]",
        "package[extras=[[a, b]",
        "package[extras=[[[a, b]",
    ):
        with pytest.raises(InvalidMatchSpec, match="unbalanced"):
            MatchSpec(spec)


@pytest.mark.xfail(reason="Pending implementation")
def test_flags_specs_merge(match_spec_v3):
    merged, unmerged = MatchSpec.merge(["pkg[flags=[a]]", "pkg[flags=[b]]"])
    assert not unmerged
    assert merged.get("flags") == ("a", "b")
    # We can't OR two flags
    with pytest.raises(ValueError, match="Incompatible component merge"):
        MatchSpec.merge(["pkg[flags=[a]]", "pkg[flags=[b]]"], union=True)


@pytest.mark.xfail(reason="Pending implementation")
def test_flags_specs_match(match_spec_v3):
    """
    Flags match globbing the individual strings on the record.
    All of them must match at least one flag.
    """
    record = {"name": "pkg", "flags": ["cpu", "gpu:cuda"]}
    assert MatchSpec("pkg[flags=cpu]").match()
    assert MatchSpec("pkg[flags=[cpu]]").match()
    assert MatchSpec("pkg[flags=[cpu, gpu:cuda]]").match(record)
    assert MatchSpec("pkg[flags=gpu:*]").match(record)
    assert not MatchSpec("pkg[flags=[cpu, gpu:cuda12]]").match(record)
    assert not MatchSpec("pkg[flags=whatever]").match(record)


def test_extras_specs_match_records(match_spec_v3):
    # Extras select optional dependency groups (CEP 44); they are resolved by
    # the solver and never disqualify a record, even one without extra_depends.
    def record(**kwargs):
        return PackageRecord(
            name="pkg", version="1", build="0", build_number=0, **kwargs
        )

    assert MatchSpec("pkg[extras=[cli]]").match(record())
    assert MatchSpec("pkg[extras=[cli]]").match(record(extra_depends={"cli": ["dep"]}))


@pytest.mark.parametrize(
    "spec,parsed",
    [
        (
            "pkg[when=__win, extras=[a,b], flags=cpu]",
            {"when": "__win", "extras": ("a", "b"), "flags": ("cpu",)},
        ),
        (
            "pkg[when=__win, extras=a, flags=[cpu, gpu]]",
            {"when": "__win", "extras": ("a",), "flags": ("cpu", "gpu")},
        ),
        (
            "pkg[when=__win, extras=[a], flags=[cpu, gpu]]",
            {"when": "__win", "extras": ("a",), "flags": ("cpu", "gpu")},
        ),
        (
            "pkg[when='__win or __osx', extras=[a], flags=[cpu, gpu]]",
            {"when": "__win or __osx", "extras": ("a",), "flags": ("cpu", "gpu")},
        ),
        (
            "pkg[when='(__win or __osx)', extras=[a], flags=[cpu, gpu]]",
            {"when": "(__win or __osx)", "extras": ("a",), "flags": ("cpu", "gpu")},
        ),
        (
            "pkg[when=python[version='>=2'], extras=[a], flags=[cpu, gpu]]",
            {
                "when": "python[version='>=2']",
                "extras": ("a",),
                "flags": ("cpu", "gpu"),
            },
        ),
    ],
)
def test_match_spec_repodata_v3(spec, parsed, match_spec_v3):
    spec = MatchSpec(spec)
    assert spec.get("when") == parsed["when"]
    assert spec.get("extras") == parsed["extras"]
    assert spec.get("flags") == parsed["flags"]


@pytest.mark.parametrize(
    "spec_str,expected_name,expected_version",
    [
        ("numpy", "numpy", None),
        ("numpy>=1.20", "numpy", ">=1.20"),
        ("numpy 1.20 py39_0", "numpy", "1.20"),
        ("conda-forge::numpy>=1.20", "numpy", ">=1.20"),
        ("numpy[version='>=1.20']", "numpy", ">=1.20"),
    ],
)
def test_parse_spec_str_with_precompiled_regex(
    spec_str: str, expected_name: str, expected_version: str | None
) -> None:
    """_parse_spec_str_v3 should correctly parse specs using the module-level compiled regexes."""
    ms = MatchSpec(spec_str)
    assert ms.name == expected_name
    if expected_version is not None:
        assert ms.version is not None


@pytest.mark.timeout(1)
def test_kv_regex_does_not_hang_on_channel_urls():
    """
    A previous attempt at _BRACKETS_KV_RE used quotes and comma
    tracking for inner lists, meant to match inputs like `flags=[a, "b"]`.
    However, this made unrelated inputs hang! Too much backtracking perhaps?

    Adding a test here to avoid regressions in case someone is tempted to
    polish the regex to avoid YAML parsing.
    """
    _BRACKETS_KV_RE.findall("channel=https://repo.anaconda.com/free")


@pytest.mark.parametrize(
    "spec,message",
    [
        ("package[build", "invalid characters"),
        ("package[build=", "invalid characters"),
        ("package[build=]", "a key or a value is missing"),
        ("package[build=value, build=again]", "key can only be specified once"),
        ("package[build]", "No key-value pairs found in square brackets"),
        pytest.param(
            "package[build=0]{something else}",
            "unrecognized sections",
            marks=pytest.mark.xfail(reason="Improvable message", strict=True),
        ),
        pytest.param(
            "package[build=0]{something-else}",
            "unrecognized sections",
            marks=pytest.mark.xfail(reason="Improvable message", strict=True),
        ),
        ("package[build=0][version=2]", "bracket section"),
    ],
)
def test_bad_brackets(spec, message, match_spec_v3):
    with pytest.raises(InvalidMatchSpec, match=message):
        spec = MatchSpec(spec)


@pytest.mark.parametrize("when_val", ['""', "''"])
def test_when_empty_value_raises(when_val, match_spec_v3):
    with pytest.raises(InvalidMatchSpec):
        MatchSpec(f"pkg[when={when_val}]")


def test_when_whitespace_only_value_raises(match_spec_v3):
    with pytest.raises(InvalidMatchSpec):
        MatchSpec('pkg[when="   "]')


def test_when_package_name_with_boolean_word_substring(match_spec_v3):
    ms = MatchSpec("pkg[when='pandoc >=2.0']")
    assert ms.get("when") == "pandoc >=2.0"


@pytest.mark.parametrize(
    "when",
    [
        "__linux or __osx",
        "python >=3.6 and __unix",
        "(python >=3.6 or python <3.0) and __unix",
    ],
)
def test_when_roundtrip_boolean(when, match_spec_v3):
    ms = MatchSpec(f"pkg[when='{when}']")
    assert MatchSpec(str(ms)) == ms


def test_if_syntax_not_silently_dropped(match_spec_v3):
    # Old behavior (before PR #15443): "foo if python>=3.6" was silently stripped
    # to "foo" via split(" if ", 1). Verify this silent drop no longer occurs.
    try:
        ms = MatchSpec("foo if python>=3.6")
        # If parsing did not raise, the result must differ from the old silent result
        assert ms != MatchSpec("foo"), (
            "' if ' syntax must not be silently stripped to 'foo'"
        )
    except (InvalidMatchSpec, InvalidSpec):
        pass  # Raising is also acceptable — the key is it must not silently return MatchSpec("foo")


@pytest.mark.parametrize(
    "spec",
    [
        "pkg[extras=]",  # empty value — caught before YAML is called
        "pkg[flags=]",  # same for flags
        "pkg[extras=[a,,b]]",  # invalid list
        "pkg[build=0,junk]",  # trailing junk
    ],
)
def test_extras_flags_empty_value_raises(spec, match_spec_v3):
    with pytest.raises(InvalidMatchSpec):
        MatchSpec(spec)


def test_extras_serialization_is_sorted(match_spec_v3):
    ms = MatchSpec("pkg[extras=[b,a]]")
    assert ms.get("extras") == ("b", "a"), "stored in parse/insertion order"
    assert str(ms) == "pkg[extras=['a', 'b']]", "serialized in sorted order"


def test_flags_serialization_is_sorted(match_spec_v3):
    ms = MatchSpec("pkg[flags=[gpu,cpu]]")
    assert ms.get("flags") == ("gpu", "cpu"), "stored in parse/insertion order"
    assert str(ms) == "pkg[flags=['cpu', 'gpu']]", "serialized in sorted order"


@pytest.mark.parametrize(
    "spec_str",
    [
        # From rattler parse.rs test_from_str
        "blas *.* mkl",
        "foo=1.0=py27_0",
        "foo==1.0=py27_0",
        "python 3.8.* *_cpython",
        "pytorch=*=cuda*",
        "x264 >=1!164.3095,<1!165",
        "conda-forge::foo[version=1.0.*]",
        'conda-forge::foo[version=1.0.*, build_number=">6"]',
        "python ==2.7.*.*|>=3.6",
        "python=3.9",
        "python=*",
        "conda-forge/linux-32::python[version=3.9, subdir=linux-64]",
        'conda-forge/linux-32::python ==3.9[subdir=linux-64, build_number="0"]',
        "python ==3.9[channel=conda-forge]",
        "python ==3.9[channel=conda-forge/linux-64]",
        "rust ~=1.2.3",
        "numpy>=2.*.*",
        "bird_tool_utils_python =0.*,>=0.4.1",
        # From rattler mod.rs matching tests
        "* >=1.0",
        "tensorflow 2.6.*",
        "tensorflow 2.6.0.*",
        "mamba[build=*py310_1]",
        "mamba[build=*py310*]",
        "mamba * [build=*py310*]",
        "foo >=1.0 py37_0",
        "foo >=1.0 py37*",
        "foo 1.0.* py38*",
        "foo * py37_1",
        "foo ==1.0",
        "foo >=2.0",
        "foo >=1.0",
        # Star build strings from conda-libmamba-solver (test_workarounds, test_channels)
        "activate_deactivate_package=*=*0",
        "numpy=*=*py38*",
        "conda-forge::libblas=*=*openblas",
        "ca-certificates=*=*_0",
        # Pinned-file format: exact version + build with space separator (test_solver)
        "python ==3.7.3",
        "pandas ==1.2.5 py37h295c915_0",
        "scipy ==1.7.3 py37hf2a6cf1_0",
        # Version operators without brackets (test_repoquery)
        "ca-certificates =2022.9.24",
        "ca-certificates >=2022.9.24",
        "ca-certificates >2022.9.24",
        "ca-certificates<2022.9.24,>2020",
        "ca-certificates<=2022.9.24,>2020",
        "ca-certificates !=2022.9.24,>2020",
        # Bracket syntax (test_repoquery equality checks)
        "ca-certificates[build='*_0']",
        "ca-certificates[version='>=2022.9.24']",
        # Channel::spec with build constraint (test_channels)
        "pytorch::pytorch=1.12",
    ],
)
def test_parse_ecosystem_corpus(spec_str):
    MatchSpec(spec_str)


@pytest.mark.parametrize(
    "key,value",
    [
        ("extras", "[001]"),
        ("extras", "[true]"),
        ("extras", "[null]"),
        ("extras", "[{name: cli}]"),
        ("extras", "['UPPER']"),
        ("extras", "['cli:all']"),
        ("extras", "['*']"),
        ("extras", "['cli all']"),
        ("extras", "['']"),
        ("extras", "['   ']"),
        ("extras", repr("a" * 65)),
        ("extras", "[cli,\rhttp2]"),
        ("extras", "[\rcli]"),
        ("extras", "[cli\r]"),
        ("flags", "[\x85cpu]"),
        ("flags", "[cpu\u2028]"),
        ("extras", "[cli,\x85http2]"),
        ("extras", "[cli,\u2028http2]"),
        ("flags", "[001]"),
        ("flags", "[true]"),
        ("flags", "[null]"),
        ("flags", "[{name: cpu}]"),
        ("flags", "['CPU']"),
        ("flags", "['cpu-avx']"),
        ("flags", "['cpu.avx']"),
        ("flags", "['cpu+avx']"),
        ("flags", "['gpu:cuda:12']"),
        ("flags", "['gpu:']"),
        ("flags", "['cpu?']"),
        ("flags", "['']"),
    ],
)
def test_cep_invalid_selector_text(any_solver, key, value):
    with pytest.raises(InvalidMatchSpec):
        MatchSpec(f"pkg[{key}={value}]")


@pytest.mark.parametrize("mapping", [False, True])
@pytest.mark.parametrize(
    "key,value",
    [
        ("extras", "UPPER"),
        ("extras", ("UPPER",)),
        ("extras", ["cli", ""]),
        ("extras", (1,)),
        ("extras", True),
        ("extras", {"cli": "http2"}),
        ("flags", "cpu.avx"),
        ("flags", ("gpu:cuda:12",)),
        ("flags", (None,)),
        ("flags", 1),
    ],
)
def test_cep_invalid_selector_arguments(mapping, key, value):
    kwargs = {"name": "pkg", key: value}
    with pytest.raises(InvalidMatchSpec):
        MatchSpec(kwargs) if mapping else MatchSpec(**kwargs)


@pytest.mark.parametrize("mapping", [False, True])
@pytest.mark.parametrize("key", ["extras", "flags"])
@pytest.mark.parametrize("value", [[" 001 ", "true"], (" 001 ", "true"), "001,true"])
def test_cep_valid_selector_arguments(mapping, key, value):
    kwargs = {"name": "pkg", key: value}
    ms = MatchSpec(kwargs) if mapping else MatchSpec(**kwargs)
    assert ms.get(key) == ("001", "true")
    assert MatchSpec(str(ms)) == ms


@pytest.mark.parametrize(
    "spec,key,expected",
    [
        ("pkg[extras=['001','true','null']]", "extras", ("001", "true", "null")),
        ("pkg[extras=[yes,no,on,off]]", "extras", ("yes", "no", "on", "off")),
        ("pkg[extras=[' cli ',http2,]]", "extras", ("cli", "http2")),
        (f"pkg[extras={'a' * 64}]", "extras", ("a" * 64,)),
        ("pkg[extras=a+b,a.b,a-b]", "extras", ("a+b", "a.b", "a-b")),
        ("pkg[flags=['*','gpu:*']]", "flags", ("*", "gpu:*")),
        ("pkg[flags=cpu,*mkl]", "flags", ("cpu", "*mkl")),
        ("pkg[extras=[]]", "extras", ()),
        ("pkg[flags=[]]", "flags", ()),
    ],
)
def test_cep_valid_selector_text(any_solver, spec, key, expected):
    ms = MatchSpec(spec)
    assert ms.get(key) == expected


@pytest.mark.parametrize("yaml_version", [(1, 1), (1, 2)])
@pytest.mark.parametrize("key", ["extras", "flags"])
def test_cep_list_uses_yaml12(any_solver, yaml_version, key, mocker):
    parser = YAML(typ="rt")
    parser.version = yaml_version
    mocker.patch("conda.common.serialize.yaml._yaml", return_value=parser)
    assert MatchSpec(f"pkg[{key}=[yes,no]]").get(key) == ("yes", "no")
    with pytest.raises(InvalidMatchSpec):
        MatchSpec(f"pkg[{key}=[true]]")


@pytest.mark.parametrize(
    "key", ["version", "build", "channel", "md5", "sha256", "subdir"]
)
def test_cep_empty_lists_only_for_list_fields(any_solver, key):
    with pytest.raises(InvalidMatchSpec):
        MatchSpec(f"pkg[{key}=[]]")


@pytest.mark.parametrize("key", ["extras", "flags"])
@pytest.mark.parametrize(
    "value", ["'[[cli]]'", "'!unknown cli'", "'!!int 001'", "'&x cli'"]
)
def test_cep_shorthand_rejects_nested_lists_and_yaml_metadata(any_solver, key, value):
    with pytest.raises(InvalidMatchSpec):
        MatchSpec(f"pkg[{key}={value}]")


@pytest.mark.parametrize(
    "spec_kwargs,expected_display,expected_original_url,expected_checksum",
    [
        (
            {
                "url": "https://user:password@example.test/linux-64/demo-1.0-0.conda",
                "sha256": "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef",
            },
            "*[url=https://example.test/linux-64/demo-1.0-0.conda,sha256=0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef]",
            "https://user:password@example.test/linux-64/demo-1.0-0.conda",
            "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef",
        ),
        (
            {
                "url": "https://example.test/t/my-secret-token/linux-64/demo-1.0-0.conda",
                "sha256": "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef",
            },
            "*[url=https://example.test/linux-64/demo-1.0-0.conda,sha256=0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef]",
            "https://example.test/t/my-secret-token/linux-64/demo-1.0-0.conda",
            "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef",
        ),
        (
            {
                "url": "https://user:password@example.test/t/my-secret-token/linux-64/demo-1.0-0.conda",
                "sha256": "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef",
            },
            "*[url=https://example.test/linux-64/demo-1.0-0.conda,sha256=0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef]",
            "https://user:password@example.test/t/my-secret-token/linux-64/demo-1.0-0.conda",
            "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef",
        ),
        (
            {
                "url": "https://example.test/linux-64/demo-1.0-0.conda",
                "sha256": "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef",
            },
            "*[url=https://example.test/linux-64/demo-1.0-0.conda,sha256=0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef]",
            "https://example.test/linux-64/demo-1.0-0.conda",
            "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef",
        ),
        (
            "python=3.10",
            "python=3.10",
            None,
            None,
        ),
    ],
    ids=[
        "userinfo",
        "path-token",
        "userinfo-and-token",
        "clean-url",
        "non-url-spec",
    ],
)
def test_match_spec_to_display_str_matrix(
    spec_kwargs,
    expected_display,
    expected_original_url,
    expected_checksum,
):
    if isinstance(spec_kwargs, dict):
        url = spec_kwargs["url"]
        checksum = spec_kwargs.get("sha256")
        spec = MatchSpec({"url": url}, sha256=checksum)
    else:
        spec = MatchSpec(spec_kwargs)

    display_str = spec._to_display_str()
    assert display_str == expected_display

    # Assert original spec still holds exact authenticated URL and checksum
    assert spec.get("url") == expected_original_url
    assert spec.get("sha256") == expected_checksum
