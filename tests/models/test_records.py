# Copyright (C) 2012 Anaconda, Inc
# SPDX-License-Identifier: BSD-3-Clause
"""Tests for conda.models.records."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

import pytest

from conda.auxlib.exceptions import ValidationError
from conda.base.context import context
from conda.core.prefix_data import PrefixData
from conda.models.channel import Channel
from conda.models.enums import LinkType, NoarchType, PackageType
from conda.models.match_spec import MatchSpec
from conda.models.records import (
    Link,
    PackageCacheRecord,
    PackageRecord,
    PrefixRecord,
    SolvedRecord,
)
from conda.models.version import VersionOrder

if TYPE_CHECKING:
    from pathlib import Path
    from typing import Any


COMMON_KWARGS: dict[str, Any] = dict(
    name="numpy",
    version="1.21.0",
    build="py39h_0",
    build_number=0,
    channel="conda-forge",
    subdir="linux-64",
    fn="numpy-1.21.0-py39h_0.conda",
)


@pytest.fixture()
def dc_record() -> PackageRecord:
    return PackageRecord(**COMMON_KWARGS)


def test_prefix_record_no_channel() -> None:
    pr = PrefixRecord(
        name="austin",
        version="1.2.3",
        build_string="py34_2",
        build_number=2,
        url="https://repo.anaconda.com/pkgs/main/win-32/austin-1.2.3-py34_2.tar.bz2",
        subdir="win-32",
        md5="0123456789",
        files=(),
    )
    assert (
        pr.url
        == "https://repo.anaconda.com/pkgs/main/win-32/austin-1.2.3-py34_2.tar.bz2"
    )
    assert pr.channel.canonical_name == "defaults"
    assert pr.subdir == "win-32"
    assert pr.fn == "austin-1.2.3-py34_2.tar.bz2"
    channel_str = str(
        Channel(
            "https://repo.anaconda.com/pkgs/main/win-32/austin-1.2.3-py34_2.tar.bz2"
        )
    )
    assert channel_str == "https://repo.anaconda.com/pkgs/main/win-32"
    assert dict(pr.dump()) == dict(
        name="austin",
        version="1.2.3",
        build="py34_2",
        build_number=2,
        url="https://repo.anaconda.com/pkgs/main/win-32/austin-1.2.3-py34_2.tar.bz2",
        md5="0123456789",
        files=(),
        channel=channel_str,
        subdir="win-32",
        fn="austin-1.2.3-py34_2.tar.bz2",
        constrains=(),
        depends=(),
    )


@pytest.mark.parametrize("field_name", ("timestamp", "indexed_timestamp"))
def test_package_record_timestamp(field_name):
    # regression test for #6096
    ts_secs = 1507565728
    ts_millis = ts_secs * 1000
    rec = PackageRecord(
        name="test-package",
        version="1.2.3",
        build="2",
        build_number=2,
        **{field_name: ts_secs},
    )
    assert getattr(rec, field_name) == ts_secs
    assert rec.dump()[field_name] == ts_millis

    ts_millis = 1507565728999
    ts_secs = ts_millis / 1000
    rec = PackageRecord(
        name="test-package",
        version="1.2.3",
        build="2",
        build_number=2,
        **{field_name: ts_secs},
    )
    assert getattr(rec, field_name) == ts_secs
    assert rec.dump()[field_name] == ts_millis


def test_package_record_feature():
    feature_name = "test_feature_name"
    package_name = f"{feature_name}@"
    feature_record = PackageRecord.feature(feature_name)
    md5 = "12345678901234567890123456789012"
    track_features = (feature_name,)
    reference_package = PackageRecord(
        name=package_name,
        version="0",
        build="0",
        channel="@",
        subdir=context.subdir,
        md5=md5,
        track_features=track_features,
        build_number=0,
        fn=package_name,
    )
    assert feature_record == reference_package
    assert feature_record.md5 == md5
    assert feature_record.track_features == (feature_name,)


@pytest.mark.parametrize(
    "version,build_string",
    [
        (None, None),
        (None, "testbuild"),
        ("123", "testbuild"),
    ],
)
def test_package_virtual_package(version, build_string):
    name = "test_vpkg_name"
    effective_version = version or "0"
    effective_build_string = build_string or "0"
    vpkg_record = PackageRecord.virtual_package(name, version, build_string)
    md5 = "12345678901234567890123456789012"
    reference_package = PackageRecord(
        package_type=PackageType.VIRTUAL_SYSTEM,
        name=name,
        version=effective_version,
        build_string=effective_build_string,
        channel="@",
        subdir=context.subdir,
        md5=md5,
        build_number=0,
        fn=name,
    )
    assert vpkg_record == reference_package
    assert vpkg_record.package_type == PackageType.VIRTUAL_SYSTEM
    assert vpkg_record.md5 == md5


@pytest.mark.parametrize(
    "name,version,build,expected_exact,expected_version",
    [
        # Basic case
        ("numpy", "1.21.0", "py39h_0", "numpy=1.21.0=py39h_0", "numpy=1.21.0"),
        # Special characters in name, version, and build
        (
            "my-package",
            "2.1.0-alpha",
            "py38_custom.build",
            "my-package=2.1.0-alpha=py38_custom.build",
            "my-package=2.1.0-alpha",
        ),
        # Underscores and numbers
        (
            "scipy_special",
            "1.7.0",
            "py39_1",
            "scipy_special=1.7.0=py39_1",
            "scipy_special=1.7.0",
        ),
        # Complex build strings
        (
            "tensorflow",
            "2.8.0",
            "cuda112py39_0",
            "tensorflow=2.8.0=cuda112py39_0",
            "tensorflow=2.8.0",
        ),
    ],
)
def test_package_record_spec_strings(
    name, version, build, expected_exact, expected_version
):
    """Test the spec and spec_no_build properties of PackageRecord."""
    rec = PackageRecord(
        name=name,
        version=version,
        build=build,
        build_number=0,
        channel=Channel("conda-forge"),
        subdir="linux-64",
        fn=f"{name}-{version}-{build}.conda",
    )

    # Test spec property (includes build string)
    assert rec.spec == expected_exact

    # Test spec_no_build property (excludes build string)
    assert rec.spec_no_build == expected_version


def test_package_record_spec_strings_vs_str():
    """Test the spec and spec_no_build properties of PackageRecord."""
    rec = PackageRecord(
        name="scipy",
        version="1.7.0",
        build="py39_1",
        build_number=1,
        channel=Channel("conda-forge"),
        subdir="osx-64",
        fn="scipy-1.7.0-py39_1.conda",
    )

    # The properties should not include channel/subdir information
    assert rec.spec == "scipy=1.7.0=py39_1"  # Full spec (single equals)
    assert rec.spec_no_build == "scipy=1.7.0"  # No build spec (single equals)

    # The __str__ method includes channel/subdir information
    assert str(rec) == "conda-forge/osx-64::scipy==1.7.0=py39_1"

    # Verify they are different
    assert rec.spec != str(rec)
    assert rec.spec_no_build != str(rec)


@pytest.mark.parametrize(
    "record_class,extra_kwargs",
    [
        (PackageRecord, {}),
        (
            PrefixRecord,
            {
                "url": "https://repo.anaconda.com/pkgs/main/noarch/requests-2.25.1-pyhd3eb1b0_0.conda",
                "md5": "12345678901234567890123456789012",
                "files": (),
            },
        ),
    ],
)
def test_record_spec_strings_inheritance(record_class, extra_kwargs):
    """Test that both PackageRecord and PrefixRecord have spec string properties."""
    rec = record_class(
        name="requests",
        version="2.25.1",
        build="pyhd3eb1b0_0",
        build_number=0,
        channel=Channel("defaults"),
        subdir="noarch",
        fn="requests-2.25.1-pyhd3eb1b0_0.conda",
        **extra_kwargs,
    )

    # Both record types should have the spec string properties
    assert rec.spec == "requests=2.25.1=pyhd3eb1b0_0"
    assert rec.spec_no_build == "requests=2.25.1"

    # Verify that the properties exist (important for environment export)
    assert hasattr(rec, "spec")
    assert hasattr(rec, "spec_no_build")


def test_cross_subclass_equality() -> None:
    kwargs: dict[str, Any] = dict(
        name="x",
        version="1",
        build="0",
        build_number=0,
        channel="@",
        subdir="linux-64",
    )
    pr = PackageRecord(**kwargs)
    sr = SolvedRecord(**kwargs)
    pfx = PrefixRecord(**kwargs)
    assert pr == sr == pfx
    assert hash(pr) == hash(sr) == hash(pfx)
    assert sr in {pr}
    assert pfx in {pr, sr}


def test_mutating_identity_field_preserves_pkey() -> None:
    rec = PackageRecord(
        name="a",
        version="1",
        build="0",
        build_number=0,
        channel="@",
        subdir="linux-64",
    )
    records = {rec}
    mapping = {rec: "found"}
    h1 = hash(rec)
    rec.channel = Channel("conda-forge")
    assert hash(rec) == h1
    assert rec in records
    assert mapping[rec] == "found"


@pytest.mark.parametrize("missing", ("name", "version", "build", "build_number"))
def test_required_fields(missing: str) -> None:
    kwargs = dict(COMMON_KWARGS)
    kwargs.pop(missing)

    with pytest.raises(ValidationError, match=rf"requires a {missing} field"):
        PackageRecord(**kwargs)


def test_unknown_fields_are_ignored() -> None:
    rec = PackageRecord(**COMMON_KWARGS, unknown=True)

    assert not hasattr(rec, "unknown")


def test_invalid_field_type() -> None:
    with pytest.raises(ValidationError, match="Invalid value 4040 for build_number"):
        PackageRecord(**{**COMMON_KWARGS, "build_number": "4040"})


def test_invalid_field_type_on_assignment(dc_record: PackageRecord) -> None:
    with pytest.raises(ValidationError, match="Invalid value 4040 for build_number"):
        dc_record.build_number = "4040"


def test_sequence_assignment_coercion(dc_record: PackageRecord) -> None:
    dc_record.depends = ["python >=3.10"]

    assert dc_record.depends == ("python >=3.10",)

    with pytest.raises(ValidationError, match="Invalid value python for depends"):
        dc_record.depends = "python"


def test_omitted_timestamp_does_not_fall_back_to_date() -> None:
    rec = PackageRecord(
        name="test-package",
        version="1.2.3",
        build="2",
        build_number=2,
        date="1970-01-02T00:00:00",
    )

    assert rec.timestamp == 0


def test_explicit_timestamp_does_not_fall_back_to_date() -> None:
    rec = PackageRecord(
        name="test-package",
        version="1.2.3",
        build="2",
        build_number=2,
        timestamp=0,
        date="1970-01-02T00:00:00",
    )

    assert rec.timestamp == 0


def test_indexed_timestamp_none_defaults_to_zero() -> None:
    rec = PackageRecord(**COMMON_KWARGS, indexed_timestamp=None)

    assert rec.indexed_timestamp == 0
    assert "indexed_timestamp" not in rec.dump()


@pytest.mark.parametrize(
    "cls", (PackageRecord, PackageCacheRecord, SolvedRecord, PrefixRecord)
)
def test_deleted_timestamp_follows_date(cls, cache_record_factory):
    make = (
        cache_record_factory
        if cls is PackageCacheRecord
        else lambda **kw: cls(**COMMON_KWARGS, **kw)
    )
    record = make(date="1970-01-02T00:00:00", timestamp=None)
    assert record.timestamp == 0
    record.timestamp = 42
    with pytest.raises(ValidationError):
        record.timestamp = None
    assert record.timestamp == 42
    del record.timestamp
    del record.timestamp
    assert record.timestamp == 86400
    assert record.dump()["timestamp"] == 86400000
    record.date = "1970-01-03"
    assert record.timestamp == 172800
    with pytest.raises(ValidationError):
        record.date = None
    record.date = "malformed"
    assert record.timestamp == 0
    assert "timestamp" not in record.dump()
    del record.date
    assert record.timestamp == 0
    record.date = "1970-01-02"
    record.timestamp = 0
    assert record.timestamp == 0
    record = make(date=None)
    del record.timestamp
    assert record.timestamp == 0


def test_from_objects_dict() -> None:
    src: dict[str, Any] = {
        "name": "foo",
        "version": "1.0",
        "build": "py39",
        "build_number": 0,
        "channel": "defaults",
        "subdir": "linux-64",
    }
    rec = PackageRecord.from_objects(src)
    assert rec.name == "foo"
    assert rec.channel.canonical_name == Channel("defaults").canonical_name


def test_from_objects_entity() -> None:
    entity = PackageRecord(**COMMON_KWARGS)
    dc = PackageRecord.from_objects(entity)
    assert dc.name == entity.name
    assert dc._pkey == entity._pkey


@pytest.mark.parametrize(
    "field_name,default,cached_value",
    [
        ("track_features", (), ("obsolete",)),
        ("features", (), ("obsolete",)),
        ("flags", (), ("obsolete",)),
        ("timestamp", 0, 123),
        ("indexed_timestamp", 0, 123),
    ],
)
def test_from_objects_preserves_record_defaults(
    field_name: str, default: Any, cached_value: Any
) -> None:
    channel_record = PackageRecord(**COMMON_KWARGS, **{field_name: default})
    cache_record = PackageCacheRecord(
        **COMMON_KWARGS,
        package_tarball_full_path="",
        extracted_package_dir="",
        **{field_name: cached_value},
    )

    merged = PackageCacheRecord.from_objects(channel_record, cache_record)

    assert getattr(merged, field_name) == default
    assert field_name not in merged.dump()


def test_from_objects_does_not_copy_metadata() -> None:
    record = PackageRecord(**COMMON_KWARGS, metadata={"transient"})

    copied = PackageRecord.from_objects(record)

    assert copied.metadata == set()
    copied.metadata.add("new")
    assert record.metadata == {"transient"}


def test_from_objects_uses_cache_paths_when_prefix_paths_are_missing() -> None:
    prefix_record = PrefixRecord(**COMMON_KWARGS)
    cache_record = PackageCacheRecord(
        **COMMON_KWARGS,
        package_tarball_full_path="package-cache.conda",
        extracted_package_dir="package-cache",
    )

    merged = PackageCacheRecord.from_objects(prefix_record, cache_record)

    assert merged.package_tarball_full_path == "package-cache.conda"
    assert merged.extracted_package_dir == "package-cache"


@pytest.mark.parametrize("record_class", [SolvedRecord, PrefixRecord])
def test_from_objects_preserves_requested_specs_precedence(
    record_class: type[SolvedRecord],
) -> None:
    first = record_class(**COMMON_KWARGS, requested_spec="numpy>=1")
    second = record_class(**COMMON_KWARGS, requested_specs=["numpy>=2"])

    merged = record_class.from_objects(first, second)

    assert merged.requested_specs == ("numpy>=1",)


def test_from_objects_includes_inherited_dataclass_fields() -> None:
    @dataclass(slots=True)
    class BaseRecord:
        name: str
        version: str

    @dataclass(slots=True)
    class ChildRecord(BaseRecord):
        build: str
        build_number: int

    rec = PackageRecord.from_objects(ChildRecord("name", "1", "0", 0))

    assert rec.name == "name"
    assert rec.version == "1"
    assert rec.build == "0"
    assert rec.build_number == 0


def test_from_json() -> None:
    import json

    data: dict[str, Any] = {
        "name": "test",
        "version": "1",
        "build": "0",
        "build_number": 0,
        "channel": "@",
        "subdir": "linux-64",
    }
    rec = PackageRecord.from_json(json.dumps(data))
    assert rec.name == "test"


@pytest.mark.parametrize(
    "cls,extra_kwargs",
    [
        (PackageRecord, {}),
        (SolvedRecord, {"requested_spec": "numpy>=1.20"}),
        (PrefixRecord, {"files": ["lib/foo.py"], "md5": "abc123"}),
    ],
)
def test_round_trip(cls: type[PackageRecord], extra_kwargs: dict[str, Any]) -> None:
    kwargs: dict[str, Any] = {**COMMON_KWARGS, **extra_kwargs}
    rec = cls(**kwargs)
    dumped = rec.dump()
    rec2 = cls(**dumped)
    assert dict(rec2.dump()) == dict(dumped)


def test_alias_build_string() -> None:
    rec = PackageRecord(
        name="t",
        version="1",
        build_string="py39",
        build_number=0,
    )
    assert rec.build == "py39"


def test_alias_schannel() -> None:
    rec = PackageRecord(
        name="t",
        version="1",
        build="0",
        build_number=0,
        schannel="conda-forge",
    )
    assert isinstance(rec.channel, Channel)


def test_alias_filename() -> None:
    rec = PackageRecord(
        name="t",
        version="1",
        build="0",
        build_number=0,
        filename="test-1-0.conda",
    )
    assert rec.fn == "test-1-0.conda"


def test_missing_channel_falls_back_to_unknown_channel() -> None:
    rec = PackageRecord(
        name="t",
        version="1",
        build="0",
        build_number=0,
    )
    assert isinstance(rec.channel, Channel)
    assert rec.channel.name == "<unknown>"


def test_noarch_coercion() -> None:
    rec = PackageRecord(
        name="t",
        version="1",
        build="0",
        build_number=0,
        noarch="python",
    )
    assert rec.noarch == NoarchType.python


def test_features_coercion_from_string() -> None:
    rec = PackageRecord(
        name="t",
        version="1",
        build="0",
        build_number=0,
        track_features="feat1 feat2",
    )
    assert rec.track_features == ("feat1", "feat2")


def test_features_coercion_from_list() -> None:
    rec = PackageRecord(
        name="t",
        version="1",
        build="0",
        build_number=0,
        track_features=["feat1", "feat2"],
    )
    assert rec.track_features == ("feat1", "feat2")


def test_depends_as_tuple() -> None:
    rec = PackageRecord(
        name="t",
        version="1",
        build="0",
        build_number=0,
        depends=["python >=3.9", "numpy"],
    )
    assert isinstance(rec.depends, tuple)
    assert rec.depends == ("python >=3.9", "numpy")


def test_channel_derived_from_url() -> None:
    rec = PackageRecord(
        name="austin",
        version="1.2.3",
        build="py34_2",
        build_number=2,
        url="https://repo.anaconda.com/pkgs/main/win-32/austin-1.2.3-py34_2.tar.bz2",
    )
    assert rec.channel is not None
    assert rec.channel.canonical_name == "defaults"
    assert rec.fn == "austin-1.2.3-py34_2.tar.bz2"


def test_subdir_derived_from_url() -> None:
    rec = PackageRecord(
        name="t",
        version="1",
        build="0",
        build_number=0,
        url="https://repo.anaconda.com/pkgs/main/win-32/t-1-0.tar.bz2",
    )
    assert rec.subdir == "win-32"


@pytest.mark.parametrize(
    "platform, arch, subdir",
    [
        ("osx", "x86_64", "osx-64"),
        ("darwin", "x86_64", "osx-64"),
        ("win32", "x86", "win-32"),
        ("linux", None, "noarch"),
    ],
)
def test_subdir_derived_from_platform(platform, arch, subdir):
    rec = PackageRecord(
        name="t", version="1", build="0", build_number=0, platform=platform, arch=arch
    )
    assert rec.subdir == subdir


def test_get_method() -> None:
    rec = PackageRecord(**COMMON_KWARGS)
    assert rec.get("version") == "1.21.0"
    assert rec.get("nonexistent", "default") == "default"
    assert rec.get("md5") is None


def test_solved_record_requested_specs() -> None:
    srec = SolvedRecord(
        name="n",
        version="1",
        build="0",
        build_number=0,
        requested_specs=["n>=1", "n"],
    )
    assert srec.requested_specs == ("n>=1", "n")
    d = srec.dump()
    assert "requested_specs" in d
    assert d["requested_specs"] == ["n>=1", "n"]


def test_solved_record_single_spec_fallback() -> None:
    srec = SolvedRecord(
        name="n",
        version="1",
        build="0",
        build_number=0,
        requested_spec="n>=1",
    )
    assert srec.requested_specs == ("n>=1",)
    d = srec.dump()
    assert d["requested_specs"] == ["n>=1"]


def test_prefix_record_files_coercion() -> None:
    prec = PrefixRecord(
        name="t",
        version="1",
        build="0",
        build_number=0,
        files=["lib/foo.py", "bin/bar"],
    )
    assert isinstance(prec.files, tuple)
    assert prec.files == ("lib/foo.py", "bin/bar")


@pytest.mark.parametrize("assign", [False, True], ids=["constructor", "assignment"])
@pytest.mark.parametrize(
    "link_data,expected_type",
    [
        ({"source": "package-cache"}, None),
        ({"source": "package-cache", "type": 1}, LinkType.hardlink),
        ({"source": "package-cache", "type": "soft"}, LinkType.softlink),
    ],
)
def test_prefix_record_link_coercion(
    link_data: dict[str, Any], expected_type: LinkType | None, assign: bool
) -> None:
    if assign:
        record = PrefixRecord(**COMMON_KWARGS)
        record.link = link_data
    else:
        record = PrefixRecord(**COMMON_KWARGS, link=link_data)

    assert isinstance(record.link, Link)
    assert record.link.source == "package-cache"
    assert getattr(record.link, "type", None) == expected_type
    expected_dump = {"source": "package-cache"}
    if expected_type is not None:
        expected_dump["type"] = expected_type.value
    assert record.dump()["link"] == expected_dump


@pytest.mark.parametrize(
    "link", [None, Link(source="package-cache", type=LinkType.softlink)]
)
def test_prefix_record_preserves_link(link: Link | None) -> None:
    record = PrefixRecord(**COMMON_KWARGS, link=link)
    assert record.link is link

    record.link = link
    assert record.link is link


@pytest.mark.integration
def test_requested_spec(tmp_env, test_recipes_channel):
    specs = ("dependent", "dependent[version='>=2']")
    with tmp_env(*specs) as prefix:
        requested = PrefixData(prefix).get("dependent")
        transitive = PrefixData(prefix).get("dependency")
        assert requested.requested_spec == str(MatchSpec.merge(specs)[0]) == specs[1]
        assert sorted(requested.requested_specs) == sorted(specs)
        assert not transitive.get("requested_spec")
        assert not transitive.get("requested_specs")


@pytest.mark.parametrize(
    "name",
    [
        "NoarchField",
        "TimestampField",
        "IndexedTimestampField",
        "_FeaturesField",
        "ChannelField",
        "SubdirField",
        "FilenameField",
        "PackageTypeField",
        "Md5Field",
    ],
)
def test_legacy_field_descriptors_are_deprecated(name: str) -> None:
    """Legacy ``auxlib.Entity`` field descriptors are importable with a warning."""
    import conda.models.records as records

    with pytest.warns(PendingDeprecationWarning, match=name):
        cls = getattr(records, name)
    assert isinstance(cls, type)
    assert cls.__module__ == "conda.models.records"


@pytest.fixture
def pkg_tarball(tmp_path) -> Path:
    """Write a deterministic tarball file and return its path."""
    tarball = tmp_path / "pkg.tar.bz2"
    tarball.write_bytes(b"hello world")
    return tarball


@pytest.fixture
def cache_record_factory(pkg_tarball):
    """Build :class:`PackageCacheRecord` instances backed by ``pkg_tarball``."""

    def _make(**overrides) -> PackageCacheRecord:
        fields = dict(
            name="pkg",
            version="1.0",
            build="0",
            build_number=0,
            channel="@",
            subdir="noarch",
            package_tarball_full_path=str(pkg_tarball),
            extracted_package_dir=str(pkg_tarball.with_suffix("")),
        )
        fields.update(overrides)
        return PackageCacheRecord(**fields)

    return _make


def test_package_cache_record_md5_auto_compute(cache_record_factory, mocker):
    from conda.gateways.disk import read

    compute_sum = mocker.spy(read, "compute_sum")
    record = cache_record_factory()
    checksum = "5eb63bbbe01eeed093cb22bb8f5acdc3"
    with pytest.deprecated_call(match="Implicit md5 auto-compute"):
        assert record.md5 == checksum
    assert record.dump()["md5"] == checksum
    assert PackageRecord.from_objects(record).md5 == checksum
    assert MatchSpec(md5=checksum).match(record)
    assert record.matches_metadata(record)
    assert checksum in repr(record)
    assert record.calculate_md5sum() == record._calculate_md5sum() == checksum
    record["md5"] = "override"
    assert PrefixRecord.from_objects(record).md5 == "override"
    assert MatchSpec(md5="override").match(record)
    del record["md5"]
    with pytest.deprecated_call(match="Implicit md5 auto-compute"):
        assert record.md5 == checksum
    compute_sum.assert_called_once()


@pytest.mark.parametrize(
    "read",
    [
        pytest.param(lambda record: record.get("md5"), id="get"),
        pytest.param(lambda record: record["md5"], id="getitem"),
        pytest.param(lambda record: dict(record.items())["md5"], id="items"),
        pytest.param(lambda record: "md5" in record, id="contains"),
    ],
)
def test_package_cache_record_md5_mapping_access_warns(cache_record_factory, read):
    record = cache_record_factory()
    with pytest.deprecated_call(match="Implicit md5 auto-compute"):
        assert read(record)


def test_cache_record_missing_archive(cache_record_factory, pkg_tarball):
    record = cache_record_factory()
    pkg_tarball.unlink()
    assert record.calculate_md5sum() is record.md5 is None
    assert "md5" not in record.dump()


def test_cache_insert_computed_checksum(cache_record_factory, temp_package_cache):
    import json
    from pathlib import Path

    from conda.core.package_cache_data import PackageCacheData

    cache = PackageCacheData(str(temp_package_cache))
    record = cache_record_factory()
    info = Path(record.extracted_package_dir) / "info"
    info.mkdir(parents=True)
    cache.insert(record)
    checksum = "5eb63bbbe01eeed093cb22bb8f5acdc3"
    assert json.loads((info / "repodata_record.json").read_text())["md5"] == checksum
    assert (
        cache.tarball_file_in_this_cache(record.package_tarball_full_path, checksum)
        is record
    )


def test_extract_action_computed_checksum(cache_record_factory, temp_package_cache):
    from pathlib import Path

    from conda.core.package_cache_data import PackageCacheData, ProgressiveFetchExtract

    record = cache_record_factory(
        url="https://repo.example/noarch/pkg.tar.bz2", size=len(b"hello world")
    )
    (Path(record.extracted_package_dir) / "info").mkdir(parents=True)
    PackageCacheData.first_writable().insert(record)
    cache_action, extract_action = ProgressiveFetchExtract.make_actions_for_record(
        record
    )
    assert cache_action is None
    assert extract_action.md5 == "5eb63bbbe01eeed093cb22bb8f5acdc3"


@pytest.mark.parametrize(
    "initial, updated",
    [
        pytest.param("explicit", "new-value", id="preset-then-overwrite"),
        pytest.param("", "", id="empty-checksum"),
        pytest.param(None, "assigned", id="unset-then-assign"),
    ],
)
def test_package_cache_record_md5_explicit_values_do_not_warn(
    cache_record_factory,
    recwarn,
    initial: str | None,
    updated: str,
) -> None:
    """Explicit md5 values short-circuit auto-compute and stay silent."""
    kwargs = {"md5": initial} if initial is not None else {}
    record = cache_record_factory(**kwargs)

    if initial is not None:
        assert record.md5 == initial

    record.md5 = updated
    assert record.md5 == updated
    assert record.dump()["md5"] == updated
    assert not [
        w
        for w in recwarn.list
        if issubclass(w.category, (DeprecationWarning, PendingDeprecationWarning))
    ]


def test_package_record_extra_depends():
    record = PackageRecord(name="pkg", version="1", build="0", build_number=0)
    assert not record.extra_depends
    assert "extra_depends" not in record.dump()

    record.extra_depends = {}
    with pytest.raises(TypeError):
        record.extra_depends["cli"] = ("dep>=1",)
    with pytest.raises(ValidationError):
        record.extra_depends = []

    record = PackageRecord(
        name="pkg",
        version="1",
        build="0",
        build_number=0,
        extra_depends={"cli": ["dep>=1"]},
    )
    assert dict(record.extra_depends) == {"cli": ("dep>=1",)}
    assert record.json()


def test_package_record_comparison_names():
    """Ensure PackageRecords with different names sort alphabetically."""
    r_a = PackageRecord(name="arrow", version="1.0.0", build="0", build_number=0)
    r_z = PackageRecord(name="zstandard", version="0.1.0", build="0", build_number=0)
    assert r_a < r_z
    assert r_z > r_a
    assert r_a <= r_z
    assert r_z >= r_a
    assert r_a != r_z


def test_package_record_comparison_versions():
    """Ensure PackageRecords sort by VersionOrder instead of string comparison."""
    r_1_3 = PackageRecord(name="maturin", version="1.3.0", build="0", build_number=0)
    r_1_11 = PackageRecord(name="maturin", version="1.11.5", build="0", build_number=0)
    assert r_1_3 < r_1_11
    assert not (r_1_11 < r_1_3)
    assert r_1_3 <= r_1_11
    assert r_1_11 >= r_1_3


def test_package_record_comparison_semantically_equivalent_versions():
    """Ensure semantically equivalent VersionOrder strings tie-break deterministically."""
    r1 = PackageRecord(name="pkg", version="1.1", build="0", build_number=0)
    r2 = PackageRecord(name="pkg", version="1.1.0", build="0", build_number=0)
    # Both have VersionOrder('1.1') == VersionOrder('1.1.0')
    # Deterministic tie-breaker on raw version string ensures total order
    assert r1 < r2
    assert not (r2 < r1)
    assert r1 != r2


def test_package_record_comparison_equivalent_versions_conflicting_build_numbers():
    """Ensure authoritative build_number takes precedence over raw version string.

    When two records have semantically equivalent VersionOrder (e.g. '1.1' and '1.1.0'),
    the authoritative numeric build_number must decide the order, not lexical
    comparison of the raw version strings.
    """
    # r_b2 has version '1.1' (lexically < '1.1.0') but build_number 2
    r_b2 = PackageRecord(name="pkg", version="1.1", build="2", build_number=2)
    # r_b1 has version '1.1.0' (lexically > '1.1') but build_number 1
    r_b1 = PackageRecord(name="pkg", version="1.1.0", build="1", build_number=1)

    assert VersionOrder(r_b2.version) == VersionOrder(r_b1.version)
    # build_number 1 must sort before build_number 2
    assert r_b1 < r_b2
    assert not (r_b2 < r_b1)
    assert r_b1 <= r_b2
    assert r_b2 >= r_b1
    assert r_b1 != r_b2

    # When both semantic version and build_number are identical,
    # raw version string breaks the tie deterministically
    r_same1 = PackageRecord(name="pkg", version="1.1", build="1", build_number=1)
    r_same2 = PackageRecord(name="pkg", version="1.1.0", build="1", build_number=1)
    assert r_same1 < r_same2
    assert not (r_same2 < r_same1)


def test_package_record_comparison_build_numbers():
    """Ensure numeric build numbers are ordered numerically (e.g. 2 before 10)."""
    r_2 = PackageRecord(name="pkg", version="1.0.0", build="py312_2", build_number=2)
    r_10 = PackageRecord(name="pkg", version="1.0.0", build="py312_10", build_number=10)
    assert r_2 < r_10
    assert r_10 > r_2
    assert r_2 <= r_10
    assert r_10 >= r_2

    # Authoritative metadata precedence: build_number 1 sorts before build_number 2
    # even if build string had an unusual suffix
    r_meta1 = PackageRecord(
        name="pkg", version="1.0.0", build="cuda_99", build_number=1
    )
    r_meta2 = PackageRecord(name="pkg", version="1.0.0", build="cuda_0", build_number=2)
    assert r_meta1 < r_meta2


def test_package_record_comparison_build_strings():
    """Ensure BuildString tie-breaker orders variant suffixes when build_numbers match."""
    r_cpu = PackageRecord(
        name="pkg", version="1.0.0", build="py312_0_cpu", build_number=0
    )
    r_cuda = PackageRecord(
        name="pkg", version="1.0.0", build="py312_0_cuda", build_number=0
    )
    assert r_cpu < r_cuda
    assert r_cuda > r_cpu


def test_package_record_comparison_equality_and_hash_invariance():
    """Ensure rich comparison is strictly consistent with __eq__ and __hash__."""
    r1 = PackageRecord(name="pkg", version="1.0.0", build="0", build_number=0)
    r2 = PackageRecord(name="pkg", version="1.0.0", build="0", build_number=0)

    assert r1 == r2
    assert not (r1 < r2)
    assert not (r2 < r1)
    assert r1 <= r2
    assert r2 <= r1
    assert r1 >= r2
    assert r2 >= r1
    assert hash(r1) == hash(r2)

    # Dictionary / set key behaviour
    s = {r1}
    assert r2 in s
    d = {r1: "value"}
    assert d[r2] == "value"


def test_package_record_comparison_transitivity_and_totality():
    """Ensure comparison operators satisfy strict total order laws."""
    records = [
        PackageRecord(name="a", version="1.0", build="0", build_number=0),
        PackageRecord(name="b", version="0.9", build="0", build_number=0),
        PackageRecord(name="b", version="1.3.0", build="0", build_number=0),
        PackageRecord(name="b", version="1.11.5", build="0", build_number=0),
        PackageRecord(name="b", version="1.11.5", build="1", build_number=1),
        PackageRecord(name="b", version="1.11.5", build="10", build_number=10),
    ]
    for i in range(len(records)):
        for j in range(i + 1, len(records)):
            assert records[i] < records[j]
            assert not (records[j] < records[i])
            assert records[i] <= records[j]
            assert not (records[j] <= records[i])
            for k in range(j + 1, len(records)):
                assert records[i] < records[k]


def test_package_record_comparison_separate_format_cache(monkeypatch):
    """Ensure separate_format_cache includes filename in tie-breaker consistently."""
    # When separate_format_cache is False (default), records test equal
    monkeypatch.setattr(context, "separate_format_cache", False)
    r_tar = PackageRecord(
        name="pkg", version="1.0", build="0", build_number=0, fn="pkg-1.0-0.tar.bz2"
    )
    r_conda = PackageRecord(
        name="pkg", version="1.0", build="0", build_number=0, fn="pkg-1.0-0.conda"
    )
    assert r_tar == r_conda
    assert not (r_tar < r_conda)
    assert not (r_conda < r_tar)
    assert r_tar <= r_conda
    assert r_conda <= r_tar

    # When separate_format_cache is True, filename is part of identity and sort order
    monkeypatch.setattr(context, "separate_format_cache", True)
    r_tar2 = PackageRecord(
        name="pkg", version="1.0", build="0", build_number=0, fn="pkg-1.0-0.tar.bz2"
    )
    r_conda2 = PackageRecord(
        name="pkg", version="1.0", build="0", build_number=0, fn="pkg-1.0-0.conda"
    )
    assert r_tar2 != r_conda2
    # '.conda' sorts before '.tar.bz2'
    assert r_conda2 < r_tar2
    assert not (r_tar2 < r_conda2)


def test_package_record_comparison_none_fields():
    """Ensure None in optional fields does not raise TypeError during comparison."""
    r1 = PackageRecord(
        name="pkg",
        version="1.0",
        build="0",
        build_number=0,
        channel=None,
        subdir=None,
        fn=None,
    )
    r2 = PackageRecord(
        name="pkg",
        version="2.0",
        build="0",
        build_number=0,
        channel=Channel("defaults"),
        subdir="noarch",
        fn="pkg-2.0-0.conda",
    )
    assert r1 < r2
    assert r2 > r1


def test_package_record_cross_subclass_comparison():
    """Ensure PackageRecord, PrefixRecord, and PackageCacheRecord compare consistently."""
    pr = PrefixRecord(
        name="pkg",
        version="1.0",
        build="0",
        build_number=0,
        url="https://repo.anaconda.com/pkgs/main/noarch/pkg-1.0-0.conda",
        md5="12345678901234567890123456789012",
        files=(),
    )
    cache = PackageCacheRecord(
        name="pkg",
        version="1.5",
        build="0",
        build_number=0,
        package_tarball_full_path="C:/cache/pkg-1.5-0.tar.bz2",
        extracted_package_dir="C:/cache/pkg-1.5-0",
    )
    prec = PackageRecord(name="pkg", version="2.0", build="0", build_number=0)

    assert pr < cache < prec
    assert prec > cache > pr
    assert pr <= cache <= prec
    assert prec >= cache >= pr


def test_package_record_unsupported_operands():
    """Ensure comparing PackageRecord to incompatible types raises TypeError."""
    prec = PackageRecord(name="pkg", version="1.0", build="0", build_number=0)
    for bad in (None, 123, "pkg-1.0-0", MatchSpec("pkg")):
        with pytest.raises(TypeError):
            _ = prec < bad
        with pytest.raises(TypeError):
            _ = prec <= bad
        with pytest.raises(TypeError):
            _ = prec > bad
        with pytest.raises(TypeError):
            _ = prec >= bad


def test_package_record_comparison_none_vs_empty_channel_subdir_fn(monkeypatch):
    """Ensure None and empty string in optional fields do not collide in _sort_key.

    Tests both valid model records and defensive conditions across all six
    comparison operations (<, <=, >, >=, ==, !=) and hashing consistency.
    """
    from unittest.mock import Mock

    from conda.models.records import _safe_opt_str

    def assert_strict_total_order(lesser, greater):
        # Identity / distinctness
        assert lesser is not greater
        assert lesser != greater
        assert greater != lesser
        assert not (lesser == greater)
        assert not (greater == lesser)

        # Strict ordering
        assert lesser < greater
        assert lesser <= greater
        assert not (lesser > greater)
        assert not (lesser >= greater)
        assert greater > lesser
        assert greater >= lesser
        assert not (greater < lesser)
        assert not (greater <= lesser)

    # 1. Channel: valid empty canonical name vs named channel
    r_c_empty = PackageRecord(
        name="pkg", version="1.0", build="0", build_number=0, channel=Channel("")
    )
    r_c_def = PackageRecord(
        name="pkg",
        version="1.0",
        build="0",
        build_number=0,
        channel=Channel("defaults"),
    )
    assert_strict_total_order(r_c_empty, r_c_def)

    # Verify equal-but-distinct hashing and symmetric equality
    r_c_def_clone = PackageRecord(
        name="pkg",
        version="1.0",
        build="0",
        build_number=0,
        channel=Channel("defaults"),
    )
    assert r_c_def is not r_c_def_clone
    assert r_c_def == r_c_def_clone
    assert r_c_def_clone == r_c_def
    assert hash(r_c_def) == hash(r_c_def_clone)
    assert not (r_c_def < r_c_def_clone)
    assert not (r_c_def_clone < r_c_def)
    assert r_c_def <= r_c_def_clone
    assert r_c_def_clone <= r_c_def

    # 1b. Channel defensive: channel_name is None vs empty string
    r_c_none = PackageRecord(name="pkg", version="1.0", build="0", build_number=0)
    c_mock = Mock()
    c_mock.canonical_name = None
    object.__setattr__(r_c_none, "channel", c_mock)
    assert r_c_none.channel_name is None
    assert_strict_total_order(r_c_none, r_c_empty)

    # 2. Subdir: valid empty subdir vs named subdir
    r_s_empty = PackageRecord(
        name="pkg", version="1.0", build="0", build_number=0, subdir=""
    )
    r_s_noarch = PackageRecord(
        name="pkg", version="1.0", build="0", build_number=0, subdir="noarch"
    )
    assert_strict_total_order(r_s_empty, r_s_noarch)

    # 2b. Subdir defensive: verify _safe_opt_str guarantees None < "" < values
    assert _safe_opt_str(None) < _safe_opt_str("")
    assert _safe_opt_str("") < _safe_opt_str("noarch")

    # 3. Fn: valid empty fn vs package filename under separate_format_cache
    monkeypatch.setattr(context, "separate_format_cache", True)
    r_fn_empty = PackageRecord(
        name="pkg", version="1.0", build="0", build_number=0, fn=""
    )
    r_fn_pkg = PackageRecord(
        name="pkg",
        version="1.0",
        build="0",
        build_number=0,
        fn="pkg-1.0-0.conda",
    )
    assert_strict_total_order(r_fn_empty, r_fn_pkg)

    # 3b. Fn defensive: verify _safe_opt_str guarantees None < "" < filenames
    assert _safe_opt_str(None) < _safe_opt_str("")
    assert _safe_opt_str("") < _safe_opt_str("pkg-1.0-0.conda")


def test_package_record_subclass_custom_pkey():
    """Verify behavior when a PackageRecord subclass customizes _pkey.

    Distinct subclass identities can share a base _sort_key. If a subclass
    customizes _pkey (e.g. to include a custom tracking attribute) without
    overriding _sort_key, instances with identical base package metadata will
    compare unequal under __eq__, yet evaluate as ordering-equivalent ties in
    _sort_key comparisons (neither < nor >).

    The total order consistent with equality applies across standard PackageRecord
    instances. Subclasses introducing additional identity dimensions must also
    override _sort_key if those dimensions should be distinguished during sorting.
    """

    class CustomTrackingRecord(PackageRecord):
        @property
        def _pkey(self):
            return (*super()._pkey, getattr(self, "tracking_tag", ""))

    c1 = CustomTrackingRecord(name="pkg", version="1.0", build="0", build_number=0)
    c1.tracking_tag = "tag-alpha"
    c2 = CustomTrackingRecord(name="pkg", version="1.0", build="0", build_number=0)
    c2.tracking_tag = "tag-beta"

    # Distinct tracking tags cause distinct _pkey and unequal identity
    assert c1 != c2
    assert c2 != c1

    # Base _sort_key considers standard fields only, resulting in an ordering tie
    assert not (c1 < c2)
    assert not (c2 < c1)
    assert c1 <= c2
    assert c2 <= c1
    assert c1 >= c2
    assert c2 >= c1


@pytest.mark.parametrize(
    "record_class", [PackageRecord, PackageCacheRecord, SolvedRecord, PrefixRecord]
)
def test_record_mapping_and_dictionary(record_class, cache_record_factory):
    record = (
        # A stored checksum keeps iteration free of the auto-compute warning.
        cache_record_factory(md5="5eb63bbbe01eeed093cb22bb8f5acdc3")
        if record_class is PackageCacheRecord
        else record_class(**COMMON_KWARGS)
    )
    record["license"] = "BSD"
    record.update({"license_family": "BSD"})
    record.setdefault("license", "MIT")
    assert dict(record.items())["license"] == "BSD"
    assert "license" in record
    assert "license" in tuple(record)
    assert "metadata" not in record
    assert "missing" not in record

    vars(record)["license"] = "MIT"
    assert record.license == record.dump()["license"] == "MIT"
    assert record.copy().dump() == record.dump()
    record.plugin_value = 1
    assert record.plugin_value == 1


@pytest.mark.parametrize(
    "record_class", [PackageRecord, PackageCacheRecord, SolvedRecord, PrefixRecord]
)
def test_noarch_package_type_stays_dynamic(record_class, cache_record_factory):
    record = (
        cache_record_factory(noarch="python")
        if record_class is PackageCacheRecord
        else record_class(**COMMON_KWARGS, noarch="python")
    )
    assert record.package_type is PackageType.NOARCH_PYTHON
    record.noarch = "generic"
    assert record.package_type is PackageType.NOARCH_GENERIC
    assert record.dump()["package_type"] == "noarch_generic"
    record.package_type = PackageType.VIRTUAL_SYSTEM
    assert record.package_type is PackageType.VIRTUAL_SYSTEM
    record.package_type = None
    assert record.package_type is PackageType.NOARCH_GENERIC
    del record.package_type
    assert record.package_type is PackageType.NOARCH_GENERIC
    record.noarch = None
    assert record.package_type is None
    assert "package_type" not in record.dump()
    vars(record)["noarch"] = "python"
    assert record.package_type is PackageType.NOARCH_PYTHON


@pytest.mark.parametrize("name", ["package_tarball_full_path", "extracted_package_dir"])
def test_cache_paths_required(name, cache_record_factory):
    record = cache_record_factory()
    kwargs = record.dump()
    kwargs.pop(name)
    with pytest.raises(ValidationError, match=name):
        PackageCacheRecord(**kwargs)
    with pytest.raises(ValidationError, match=name):
        PackageCacheRecord(**kwargs, **{name: None})
    with pytest.raises(ValidationError, match=name):
        setattr(record, name, None)
    with pytest.raises(AttributeError, match=name):
        delattr(record, name)


def test_constructor_field_metadata_is_cached(mocker):
    from dataclasses import field

    import conda.models.records as records

    @dataclass(init=False, eq=False, repr=False)
    class ExtendedRecord(PackageRecord):
        extra: list = field(init=False, default_factory=list)

    first = ExtendedRecord(**COMMON_KWARGS)
    fields = mocker.spy(records, "fields")
    second = ExtendedRecord(**COMMON_KWARGS)
    first.extra.append("value")
    assert second.extra == []
    fields.assert_not_called()


@pytest.mark.parametrize(
    "record_class,names",
    [
        (PackageRecord, ("legacy_bz2_size", "arch", "platform", "date", "size")),
        (SolvedRecord, ("requested_spec", "_requested_specs")),
        (
            PrefixRecord,
            (
                "package_tarball_full_path",
                "extracted_package_dir",
                "paths_data",
                "link",
                "auth",
            ),
        ),
    ],
)
def test_omitted_optional_fields(record_class, names):
    record = record_class(**COMMON_KWARGS)
    for name in names:
        assert not hasattr(record, name)
        assert name not in record.dump()
        assert record.get(name, "missing") == "missing"


def test_unset_fields_read_class_defaults():
    record = PackageRecord(**COMMON_KWARGS)
    defaults = {
        "depends": (),
        "constrains": (),
        "extra_depends": {},
        "features": (),
        "flags": (),
        "indexed_timestamp": 0,
        "noarch": None,
        "package_type": None,
        "track_features": (),
    }
    # Unset fields are not stored per record, as with auxlib.Entity.
    assert vars(record).keys() == {*COMMON_KWARGS, "metadata", "timestamp"}
    assert {name: getattr(record, name) for name in defaults} == defaults
    del record.constrains
    assert record.constrains == ()


def test_record_subclass_package_type_default():
    @dataclass(init=False, eq=False, repr=False)
    class VirtualRecord(PackageRecord):
        package_type: PackageType = PackageType.VIRTUAL_SYSTEM

    assert VirtualRecord(**COMMON_KWARGS).package_type is PackageType.VIRTUAL_SYSTEM
