# Copyright (C) 2012 Anaconda, Inc
# SPDX-License-Identifier: BSD-3-Clause
"""Implements the data model for conda packages.

A PackageRecord is the record of a package present in a channel. A PackageCache is the record of a
downloaded and cached package. A PrefixRecord is the record of a package installed into a conda
environment.

Object inheritance:

.. autoapi-inheritance-diagram:: PackageRecord PackageCacheRecord PrefixRecord
   :top-classes: conda.models.records.PackageRecord
   :parts: 1
"""

from __future__ import annotations

from os.path import basename, join
from pathlib import Path
from typing import TYPE_CHECKING

from boltons.timeutils import dt_to_timestamp, isoparse

from ..auxlib.entity import (
    BooleanField,
    ComposableField,
    DictSafeMixin,
    Entity,
    EnumField,
    IntegerField,
    ListField,
    MapField,
    NumberField,
    StringField,
)
from ..base.context import context
from ..common.compat import isiterable
from ..exceptions import PathNotFoundError
from .build_string import BuildString
from .channel import Channel
from .enums import FileMode, LinkType, NoarchType, PackageType, PathEnum, Platform
from .match_spec import MatchSpec
from .version import VersionOrder

if TYPE_CHECKING:
    from typing import Any


def _safe_opt_str(val: Any) -> tuple[int, str]:
    return (0, "") if val is None else (1, str(val))


class LinkTypeField(EnumField):
    def box(self, instance, instance_type, val):
        if isinstance(val, str):
            val = val.replace("-", "").replace("_", "").lower()
            if val == "hard":
                val = LinkType.hardlink
            elif val == "soft":
                val = LinkType.softlink
        return super().box(instance, instance_type, val)


class NoarchField(EnumField):
    def box(self, instance, instance_type, val):
        return super().box(instance, instance_type, NoarchType.coerce(val))


class TimestampField(NumberField):
    def __init__(self):
        super().__init__(default=0, required=False, default_in_dump=False)

    @staticmethod
    def _make_seconds(val):
        if val:
            val = val
            if val > 253402300799:  # 9999-12-31
                val /= (
                    1000  # convert milliseconds to seconds; see conda/conda-build#1988
                )
        return val

    @staticmethod
    def _make_milliseconds(val):
        if val:
            if val < 253402300799:  # 9999-12-31
                val *= 1000  # convert seconds to milliseconds
            val = val
        return val

    def box(self, instance, instance_type, val):
        return self._make_seconds(super().box(instance, instance_type, val))

    def dump(self, instance, instance_type, val):
        return int(
            self._make_milliseconds(super().dump(instance, instance_type, val))
        )  # whether in seconds or milliseconds, type must be int (not float) for backward compat

    def __get__(self, instance, instance_type):
        try:
            return super().__get__(instance, instance_type)
        except AttributeError:
            try:
                return int(dt_to_timestamp(isoparse(instance.date)))
            except (AttributeError, ValueError):
                return 0


class IndexedTimestampField(TimestampField):
    def __get__(self, instance, instance_type):
        try:
            return NumberField.__get__(self, instance, instance_type)
        except AttributeError:
            return 0


class Link(DictSafeMixin, Entity):
    source = StringField()
    type = LinkTypeField(LinkType, required=False)


EMPTY_LINK = Link(source="")


class _FeaturesField(ListField):
    def __init__(self, **kwargs):
        super().__init__(str, **kwargs)

    def box(self, instance, instance_type, val):
        if isinstance(val, str):
            val = val.replace(" ", ",").split(",")
        val = tuple(f for f in (ff.strip() for ff in val) if f)
        return super().box(instance, instance_type, val)

    def dump(self, instance, instance_type, val):
        if isiterable(val):
            return " ".join(val)
        else:
            return val or ()  # default value is (), and default_in_dump=False


class ChannelField(ComposableField):
    def __init__(self, aliases=()):
        super().__init__(Channel, required=False, aliases=aliases)

    def dump(self, instance, instance_type, val):
        if val:
            return str(val)
        else:
            val = instance.channel  # call __get__
            return str(val)

    def __get__(self, instance, instance_type):
        try:
            return super().__get__(instance, instance_type)
        except AttributeError:
            url = instance.url
            return self.unbox(instance, instance_type, Channel(url))


class SubdirField(StringField):
    def __init__(self):
        super().__init__(required=False)

    def __get__(self, instance, instance_type):
        try:
            return super().__get__(instance, instance_type)
        except AttributeError:
            try:
                url = instance.url
            except AttributeError:
                url = None
            if url:
                return self.unbox(instance, instance_type, Channel(url).subdir)

            try:
                platform, arch = instance.platform.name, instance.arch
            except AttributeError:
                platform, arch = None, None
            if platform and not arch:
                return self.unbox(instance, instance_type, "noarch")
            elif platform:
                if "x86" in arch:
                    arch = "64" if "64" in arch else "32"
                return self.unbox(instance, instance_type, f"{platform}-{arch}")
            else:
                return self.unbox(instance, instance_type, context.subdir)


class FilenameField(StringField):
    def __init__(self, aliases=()):
        super().__init__(required=False, aliases=aliases)

    def __get__(self, instance, instance_type):
        try:
            return super().__get__(instance, instance_type)
        except AttributeError:
            try:
                url = instance.url
                fn = Channel(url).package_filename
                if not fn:
                    raise AttributeError()
            except AttributeError:
                fn = f"{instance.name}-{instance.version}-{instance.build}"
            if not fn:
                raise ValueError("Filename cannot be empty.")
            return self.unbox(instance, instance_type, fn)


class ChecksumField(StringField):
    """A checksum field that treats an empty string as a missing checksum.

    conda-libmamba-solver 24.11 recorded missing checksums as ``""`` in package
    caches and ``conda-meta``, which other solvers reject as invalid digests.

    Fields using this class must be declared ``nullable=True`` so an empty
    string is dropped rather than stored as ``None``.
    """

    def __set__(self, instance, val):
        if val == "":
            self.__delete__(instance)
        else:
            super().__set__(instance, val)


class PackageTypeField(EnumField):
    def __init__(self):
        super().__init__(
            PackageType,
            required=False,
            nullable=True,
            default=None,
            default_in_dump=False,
        )

    def __get__(self, instance, instance_type):
        val = super().__get__(instance, instance_type)
        if val is None:
            # look in noarch field
            noarch_val = instance.noarch
            if noarch_val:
                type_map = {
                    NoarchType.generic: PackageType.NOARCH_GENERIC,
                    NoarchType.python: PackageType.NOARCH_PYTHON,
                }
                val = type_map[NoarchType.coerce(noarch_val)]
                val = self.unbox(instance, instance_type, val)
        return val


class PathData(Entity):
    _path = StringField()
    prefix_placeholder = StringField(
        required=False, nullable=True, default=None, default_in_dump=False
    )
    file_mode = EnumField(FileMode, required=False, nullable=True)
    no_link = BooleanField(
        required=False, nullable=True, default=None, default_in_dump=False
    )
    path_type = EnumField(PathEnum)

    @property
    def path(self):
        # because I don't have aliases as an option for entity fields yet
        return self._path


class PathDataV1(PathData):
    # TODO: sha256 and size_in_bytes should be required for all PathEnum.hardlink, but not for softlink and directory
    sha256 = StringField(required=False, nullable=True)
    size_in_bytes = IntegerField(required=False, nullable=True)
    inode_paths = ListField(str, required=False, nullable=True)

    sha256_in_prefix = StringField(required=False, nullable=True)


class PathsData(Entity):
    # from info/paths.json
    paths_version = IntegerField()
    paths = ListField(PathDataV1)


class PackageRecord(DictSafeMixin, Entity):
    """Representation of a concrete package archive (tarball or .conda file).

    It captures all the relevant information about a given package archive, including its source,
    in the following attributes.

    Note that there are three subclasses, :class:`SolvedRecord`, :class:`PrefixRecord` and
    :class:`PackageCacheRecord`. These capture the same information, but are augmented with
    additional information relevant for these sources of packages.

    Further note that :class:`PackageRecord` makes use of its :attr:`_pkey`
    for comparison and hash generation.
    This means that for common operations, like comparisons between :class:`PackageRecord` s
    and reference of :class:`PackageRecord` s in mappings, _different_ objects appear identical.
    The fields taken into account are marked in the following list of attributes.
    The subclasses do not add further attributes to the :attr:`_pkey`.
    """

    name = StringField()
    """The name of the package.

    Part of the :attr:`_pkey`.
    """

    version = StringField()
    """The version of the package.

    Part of the :attr:`_pkey`.
    """

    build = StringField(aliases=("build_string",))
    """The build string of the package.

    Part of the :attr:`_pkey`.
    """

    build_number = IntegerField()
    """The build number of the package.

    Part of the :attr:`_pkey`.
    """

    # the canonical code abbreviation for PackageRef is `pref`
    # fields required to uniquely identifying a package

    channel = ChannelField(aliases=("schannel",))
    """The channel where the package can be found."""

    subdir = SubdirField()
    """The subdir, i.e. ``noarch`` or a platform (``linux-64`` or similar).

    Part of the :attr:`_pkey`.
    """

    fn = FilenameField(aliases=("filename",))
    """The filename of the package.

    Only part of the :attr:`_pkey` if :ref:`separate_format_cache <auto-config-reference>`
    is ``true`` (default: ``false``).
    """

    md5 = ChecksumField(
        default=None, required=False, nullable=True, default_in_dump=False
    )
    """The md5 checksum of the package."""

    legacy_bz2_md5 = StringField(
        default=None, required=False, nullable=True, default_in_dump=False
    )
    """If this is a ``.conda`` package and a corresponding ``.tar.bz2`` package exists, this may contain the md5 checksum of that package."""

    legacy_bz2_size = IntegerField(required=False, nullable=True, default_in_dump=False)
    """If this is a ``.conda`` package and a corresponding ``.tar.bz2`` package exists, this may contain the size of that package."""

    url = StringField(
        default=None, required=False, nullable=True, default_in_dump=False
    )
    """The download url of the package."""

    sha256 = ChecksumField(
        default=None, required=False, nullable=True, default_in_dump=False
    )
    """The sha256 checksum of the package."""

    @property
    def channel_name(self) -> str | None:
        """str: The canonical name of the channel of this package.

        Part of the :attr:`_pkey`.
        """
        return getattr(self.channel, "canonical_name", None)

    @property
    def _pkey(self):
        """tuple: The components of the PackageRecord that are used for comparison and hashing.

        The :attr:`_pkey` is a tuple made up of the following fields of the :class:`PackageRecord`.
        Two :class:`PackageRecord` s test equal if their respective :attr:`_pkey` s are equal.
        The hash of the :class:`PackageRecord` (important for dictionary access) is the hash of the :attr:`_pkey`.

        The included fields are:

        * :attr:`channel_name`
        * :attr:`subdir`
        * :attr:`name`
        * :attr:`version`
        * :attr:`build_number`
        * :attr:`build`
        * :attr:`fn` only if :ref:`separate_format_cache <auto-config-reference>` is set to true (default: false)
        """
        try:
            return self.__pkey
        except AttributeError:
            __pkey = self.__pkey = [
                self.channel.canonical_name,
                self.subdir,
                self.name,
                self.version,
                self.build_number,
                self.build,
            ]
            # NOTE: fn is included to distinguish between .conda and .tar.bz2 packages
            if context.separate_format_cache:
                __pkey.append(self.fn)
            self.__pkey = tuple(__pkey)
            return self.__pkey

    def __hash__(self):
        try:
            return self._hash
        except AttributeError:
            self._hash = hash(self._pkey)
        return self._hash

    def __eq__(self, other):
        return self._pkey == other._pkey

    @property
    def _sort_key(self) -> tuple:
        """tuple: The components used for sorting PackageRecord instances.

        Includes (in precedence order):
        - package name
        - VersionOrder(version)
        - build_number (authoritative integer)
        - BuildString(build) (variant suffix and numeric tokens)
        - raw version string (deterministic tie-breaker for equivalent VersionOrder)
        - channel canonical_name (preserving None vs empty string distinction)
        - subdir (preserving None vs empty string distinction)
        - fn (if separate_format_cache is enabled)
        """
        try:
            return self.__sort_key
        except AttributeError:
            key = [
                self.name,
                VersionOrder(self.version),
                self.build_number,
                self.build
                if isinstance(self.build, BuildString)
                else BuildString(self.build),
                self.version,
                _safe_opt_str(self.channel_name),
                _safe_opt_str(self.subdir),
            ]
            if context.separate_format_cache:
                key.append(_safe_opt_str(self.fn))
            self.__sort_key = tuple(key)
            return self.__sort_key

    def __lt__(self, other: Any) -> bool:
        if not isinstance(other, PackageRecord):
            return NotImplemented
        return self._sort_key < other._sort_key

    def __le__(self, other: Any) -> bool:
        if not isinstance(other, PackageRecord):
            return NotImplemented
        return self._sort_key <= other._sort_key

    def __gt__(self, other: Any) -> bool:
        if not isinstance(other, PackageRecord):
            return NotImplemented
        return self._sort_key > other._sort_key

    def __ge__(self, other: Any) -> bool:
        if not isinstance(other, PackageRecord):
            return NotImplemented
        return self._sort_key >= other._sort_key

    def dist_str(self, canonical_name: bool = True) -> str:
        return "{}{}::{}-{}-{}".format(
            self.channel.canonical_name if canonical_name else self.channel.name,
            ("/" + self.subdir) if self.subdir else "",
            self.name,
            self.version,
            self.build,
        )

    def dist_fields_dump(self):
        return {
            "base_url": self.channel.base_url,
            "build_number": self.build_number,
            "build_string": self.build,
            "channel": self.channel.name,
            "dist_name": self.dist_str().split(":")[-1],
            "name": self.name,
            "platform": self.subdir,
            "version": self.version,
        }

    arch = StringField(required=False, nullable=True)  # so legacy
    platform = EnumField(Platform, required=False, nullable=True)  # so legacy

    depends = ListField(str, default=())
    constrains = ListField(str, default=())

    flags = ListField(str, default=(), required=False, default_in_dump=False)
    extra_depends = MapField(
        required=False, nullable=True, default=None, default_in_dump=False
    )

    track_features = _FeaturesField(required=False, default=(), default_in_dump=False)
    features = _FeaturesField(required=False, default=(), default_in_dump=False)

    noarch = NoarchField(
        NoarchType, required=False, nullable=True, default=None, default_in_dump=False
    )  # TODO: rename to package_type
    preferred_env = StringField(
        required=False, nullable=True, default=None, default_in_dump=False
    )
    python_site_packages_path = StringField(
        default=None, required=False, nullable=True, default_in_dump=False
    )
    license = StringField(
        required=False, nullable=True, default=None, default_in_dump=False
    )
    license_family = StringField(
        required=False, nullable=True, default=None, default_in_dump=False
    )
    package_type = PackageTypeField()

    @property
    def is_unmanageable(self):
        return self.package_type in PackageType.unmanageable_package_types()

    timestamp = TimestampField()
    indexed_timestamp = IndexedTimestampField()

    @property
    def combined_depends(self):
        from .match_spec import MatchSpec

        result = {ms.name: ms for ms in MatchSpec.merge(self.depends)}
        for spec in self.constrains or ():
            ms = MatchSpec(spec)
            result[ms.name] = MatchSpec(ms, optional=(ms.name not in result))
        return tuple(result.values())

    # the canonical code abbreviation for PackageRecord is `prec`, not to be confused with
    # PackageCacheRecord (`pcrec`) or PrefixRecord (`prefix_rec`)
    #
    # important for "choosing" a package (i.e. the solver), listing packages
    # (like search), and for verifying downloads
    #
    # this is the highest level of the record inheritance model that MatchSpec is designed to
    # work with

    date = StringField(required=False)
    size = IntegerField(required=False)

    def __str__(self):
        return f"{self.channel.canonical_name}/{self.subdir}::{self.name}=={self.version}={self.build}"

    def to_match_spec(self):
        return MatchSpec(
            channel=self.channel,
            subdir=self.subdir,
            name=self.name,
            version=self.version,
            build=self.build,
        )

    def to_simple_match_spec(self):
        return MatchSpec(
            name=self.name,
            version=self.version,
        )

    @property
    def namekey(self):
        return "global:" + self.name

    @property
    def spec(self):
        """Return package spec: name=version=build"""
        return f"{self.name}={self.version}={self.build}"

    @property
    def spec_no_build(self):
        """Return package spec without build: name=version"""
        return f"{self.name}={self.version}"

    def record_id(self):
        # WARNING: This is right now only used in link.py _change_report_str(). It is not
        #          the official record_id / uid until it gets namespace.  Even then, we might
        #          make the format different.  Probably something like
        #              channel_name/subdir:namespace:name-version-build_number-build_string
        return f"{self.channel.name}/{self.subdir}::{self.name}-{self.version}-{self.build}"

    metadata: set[str]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.metadata = set()

    @classmethod
    def feature(cls, feature_name) -> PackageRecord:
        # necessary for the SAT solver to do the right thing with features
        pkg_name = f"{feature_name}@"
        return cls(
            name=pkg_name,
            version="0",
            build="0",
            channel="@",
            subdir=context.subdir,
            md5="12345678901234567890123456789012",
            track_features=(feature_name,),
            build_number=0,
            fn=pkg_name,
        )

    @classmethod
    def virtual_package(
        cls, name: str, version: str | None = None, build_string: str | None = None
    ) -> PackageRecord:
        """
        Create a virtual package record.

        Args:
            name: The name of the virtual package.
            version: The version of the virtual package, defaults to "0".
            build_string: The build string of the virtual package, defaults to "0".

        Returns:
            A PackageRecord representing the virtual package.
        """
        return cls(
            package_type=PackageType.VIRTUAL_SYSTEM,
            name=name,
            version=version or "0",
            build_string=build_string or "0",
            channel="@",
            subdir=context.subdir,
            md5="12345678901234567890123456789012",
            build_number=0,
            fn=name,
        )


class Md5Field(ChecksumField):
    def __init__(self):
        super().__init__(required=False, nullable=True)

    def __get__(self, instance, instance_type):
        try:
            return super().__get__(instance, instance_type)
        except AttributeError as e:
            try:
                return instance._calculate_md5sum()
            except PathNotFoundError:
                raise e


class PackageCacheRecord(PackageRecord):
    """Representation of a package that has been downloaded or unpacked in the local package cache.

    Specialization of :class:`PackageRecord` that adds information for packages that exist in the
    local package cache, either as the downloaded package file, or unpacked in its own package dir,
    or both.

    Note that this class does not add new fields to the :attr:`PackageRecord._pkey` so that a pure
    :class:`PackageRecord` object that has the same ``_pkey`` fields as a different
    :class:`PackageCacheRecord` object (or, indeed, a :class:`PrefixRecord` object) will be considered
    equal and will produce the same hash.
    """

    package_tarball_full_path = StringField()
    """Full path to the local package file."""

    extracted_package_dir = StringField()
    """Full path to the local extracted package."""

    md5 = Md5Field()
    """The md5 checksum of the package.

    If the package file exists locally, this class can calculate a missing checksum on-the-fly.
    """

    @property
    def is_fetched(self):
        """bool: Whether the package file exists locally."""
        from ..gateways.disk.read import isfile

        return isfile(self.package_tarball_full_path)

    @property
    def is_extracted(self):
        """bool: Whether the package has been extracted locally."""
        from ..gateways.disk.read import isdir, isfile

        epd = self.extracted_package_dir
        return isdir(epd) and isfile(join(epd, "info", "index.json"))

    @property
    def tarball_basename(self):
        """str: The basename of the local package file."""
        return basename(self.package_tarball_full_path)

    def matches_metadata(self, package_ref: PackageRecord | MatchSpec) -> bool:
        """Match available size and MD5 against the requested package.

        Accept missing values and the requested package's legacy archive metadata.
        """
        for key in ("size", "md5"):
            expected = package_ref.get(key)
            if expected is None:
                continue
            cached = self.get(key)
            if cached is not None and cached not in (
                expected,
                package_ref.get(f"legacy_bz2_{key}"),
            ):
                return False
        return True

    def _calculate_md5sum(self):
        memoized_md5 = getattr(self, "_memoized_md5", None)
        if memoized_md5:
            return memoized_md5

        from os.path import isfile

        if isfile(self.package_tarball_full_path):
            from ..gateways.disk.read import compute_sum

            md5sum = compute_sum(self.package_tarball_full_path, "md5")
            setattr(self, "_memoized_md5", md5sum)
            return md5sum


class SolvedRecord(PackageRecord):
    """Representation of a package that has been returned as part of a solver solution.

    This sits between :class:`PackageRecord` and :class:`PrefixRecord`, simply adding
    ``requested_spec`` (and ``requested_specs``) so they can be used in lockfiles without
    requiring the artifact on disk.
    """

    requested_spec = StringField(required=False)
    """
    The :class:`MatchSpec` that the user requested or ``None``
    if the package it was installed as a dependency.
    """
    _requested_specs = ListField(
        str, required=False, nullable=True, aliases=("requested_specs",)
    )
    """
    The :class:`MatchSpec` objects that the user requested or ``()``
    if the package was installed as a dependency.
    See also `.requested_specs` property.
    """

    @property
    def requested_specs(self) -> tuple[str, ...]:
        """
        This property will use 'requested_spec' as the source for
        'requested_specs' for old `conda-meta/*.json` files that
        did not define the plural version.
        """
        if specs := self.get("_requested_specs", None):
            return tuple(specs)
        if spec := self.get("requested_spec", None):
            return (spec,)
        return ()

    def dump(self):
        """
        We need to expose _requested_specs as its public counterpart,
        and also expose single specs as a plural list for backwards compatibility.
        """
        dumped = super().dump()
        if dumped.get("_requested_specs"):
            dumped["requested_specs"] = dumped.pop("_requested_specs")
        elif spec := dumped.get("requested_spec"):
            dumped["requested_specs"] = [spec]
        return dumped


class PrefixRecord(SolvedRecord):
    """Representation of a package that is installed in a local conda environmnet.

    Specialization of :class:`PackageRecord` that adds information for packages that are installed
    in a local conda environment or prefix.

    Note that this class does not add new fields to the :attr:`PackageRecord._pkey` so that a pure
    :class:`PackageRecord` object that has the same ``_pkey`` fields as a different
    :class:`PrefixRecord` object (or, indeed, a :class:`PackageCacheRecord` object) will be considered
    equal and will produce the same hash.

    Objects of this class are generally constructed from metadata in json files inside `$prefix/conda-meta`.
    """

    package_tarball_full_path = StringField(required=False)
    """The path to the originating package file, usually in the local cache."""

    extracted_package_dir = StringField(required=False)
    """The path to the extracted package directory, usually in the local cache."""

    files = ListField(str, default=(), required=False)
    """The list of all files comprising the package as relative paths from the prefix root."""

    paths_data = ComposableField(
        PathsData, required=False, nullable=True, default_in_dump=False
    )
    """List with additional information about the files, e.g. checksums and link type."""

    link = ComposableField(Link, required=False)
    """Information about how the package was linked into the prefix."""

    # app = ComposableField(App, required=False)

    # There have been requests in the past to save remote server auth
    # information with the package.  Open to rethinking that though.
    auth = StringField(required=False, nullable=True)
    """Authentication information."""

    def _get_json_fn(self) -> str:
        return f"{self.name}-{self.version}-{self.build}.json"

    def package_size(self, prefix_path: Path) -> int:
        """
        Compute the installed size of this package within a prefix.

        This sums up the size_in_bytes of all non-softlink paths in paths_data,
        and stats the files on disk if size_in_bytes is missing and for the
        package's conda-meta JSON manifest.

        Returns:
            Total size in bytes of all files installed by this package.
        """
        total_size = 0

        meta_file = prefix_path / "conda-meta" / self._get_json_fn()
        try:
            total_size += meta_file.stat().st_size
        except OSError:
            pass

        for path_data in self.paths_data.paths:
            if path_data.path_type in (PathEnum.softlink, PathEnum.directory):
                continue
            if getattr(path_data, "size_in_bytes", None) is not None:
                total_size += path_data.size_in_bytes
                continue

            file_path = Path(prefix_path) / path_data._path
            try:
                total_size += file_path.stat().st_size
            except OSError:
                pass

        return total_size

    # @classmethod
    # def load(cls, conda_meta_json_path):
    #     return cls()
