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

import enum
import json  # noqa: TID251
import sys
from collections.abc import Mapping
from dataclasses import MISSING, dataclass, field, fields, is_dataclass
from functools import cache, partial
from pathlib import Path
from typing import TYPE_CHECKING, ClassVar, Protocol, runtime_checkable

from boltons.timeutils import dt_to_timestamp, isoparse
from frozendict import deepfreeze, frozendict

from ..auxlib.entity import (
    BooleanField,
    ComposableField,
    DictSafeMixin,
    Entity,
    EnumField,
    IntegerField,
    ListField,
    NumberField,
    StringField,
)
from ..auxlib.exceptions import ValidationError
from ..base.context import context
from ..common.compat import isiterable
from ..common.serialize import json as conda_json
from ..deprecations import deprecated
from ..exceptions import PathNotFoundError
from .build_string import BuildString
from .channel import Channel
from .enums import FileMode, LinkType, NoarchType, PackageType, PathEnum, Platform
from .version import VersionOrder

if TYPE_CHECKING:
    from collections.abc import Callable
    from typing import Any

    from .match_spec import MatchSpec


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


SENTINEL = object()

TS_BOUNDARY = 253402300799  # 9999-12-31 in epoch seconds

REQUIRED_FIELDS = ("name", "version", "build", "build_number")

STRING_FIELDS = frozenset(
    {
        "name",
        "version",
        "build",
        "subdir",
        "fn",
        "md5",
        "legacy_bz2_md5",
        "url",
        "sha256",
        "arch",
        "preferred_env",
        "python_site_packages_path",
        "license",
        "license_family",
        "date",
        "package_tarball_full_path",
        "extracted_package_dir",
        "requested_spec",
        "auth",
    }
)

INTEGER_FIELDS = frozenset({"build_number", "legacy_bz2_size", "size"})

SEQUENCE_FIELDS = frozenset(
    {
        "depends",
        "constrains",
        "flags",
        "track_features",
        "features",
        "files",
        "_requested_specs",
    }
)

CACHE_FIELDS = frozenset(
    {"_pkey_cache", "_hash_cache", "_sort_key_cache", "_memoized_md5"}
)

FIELDS_EXCLUDED_FROM_DUMP = frozenset({"metadata"})

FIELDS_WITHOUT_DEFAULT_IN_DUMP = frozenset(
    {
        "md5",
        "legacy_bz2_md5",
        "legacy_bz2_size",
        "url",
        "sha256",
        "flags",
        "extra_depends",
        "track_features",
        "features",
        "noarch",
        "preferred_env",
        "python_site_packages_path",
        "license",
        "license_family",
        "package_type",
        "timestamp",
        "indexed_timestamp",
        "paths_data",
        "package_tarball_full_path",
        "extracted_package_dir",
    }
)

NOARCH_TO_PACKAGE_TYPE: dict[NoarchType, PackageType] = {
    NoarchType.generic: PackageType.NOARCH_GENERIC,
    NoarchType.python: PackageType.NOARCH_PYTHON,
}

INTERN_FIELDS = frozenset({"name", "version", "build", "subdir"})


def _safe_opt_str(val: Any) -> tuple[int, str]:
    return (0, "") if val is None else (1, str(val))


@runtime_checkable
class Dumpable(Protocol):
    def dump(self) -> dict[str, Any]: ...


@cache
def get_field_info(cls: type, *, init: bool = True) -> tuple[tuple[str, Any, Any], ...]:
    """Return initialization metadata for each constructor field of *cls*."""
    info: list[tuple[str, Any, Any]] = []
    for f in fields(cls):
        if f.init != init:
            continue
        default = f.default if f.default is not MISSING else SENTINEL
        default_factory = (
            f.default_factory if f.default_factory is not MISSING else None
        )
        info.append((f.name, default, default_factory))
    return tuple(info)


@cache
def get_dump_specs(cls: type) -> tuple[tuple[str, bool, Any], ...]:
    """Return (name, include_default, field_default) per dumpable field."""
    specs: list[tuple[str, bool, Any]] = []
    for f in fields(cls):
        if f.name in CACHE_FIELDS or f.name in FIELDS_EXCLUDED_FROM_DUMP:
            continue
        include_default = f.name not in FIELDS_WITHOUT_DEFAULT_IN_DUMP
        default = f.default if f.default is not MISSING else SENTINEL
        specs.append((f.name, include_default, default))
    return tuple(specs)


@cache
def get_known_fields(cls: type) -> frozenset[str]:
    """Return constructor field names for *cls*."""
    return frozenset(f.name for f in fields(cls) if f.init)


def resolve_channel(val: Any, record: PackageRecord) -> Channel | None:
    if val is not None:
        if isinstance(val, Channel):
            return val
        return Channel(val)
    return Channel(record.url)


def resolve_subdir(val: Any, record: PackageRecord) -> str | None:
    if val is not None:
        return val
    url = record.url
    if url:
        subdir = Channel(url).subdir
        if subdir:
            return subdir
    plat = getattr(record, "platform", None)
    arch = getattr(record, "arch", None)
    if plat is not None:
        plat_name = plat.name if isinstance(plat, Platform) else str(plat)
        if not arch:
            return "noarch"
        if "x86" in arch:
            arch = "64" if "64" in arch else "32"
        return f"{plat_name}-{arch}"
    return context.subdir


def resolve_fn(val: Any, record: PackageRecord) -> str:
    if val is not None:
        return val
    url = record.url
    if url:
        fn = Channel(url).package_filename
        if fn:
            return fn
    return f"{record.name}-{record.version}-{record.build}"


def resolve_timestamp(val: Any, record: PackageRecord) -> int | float:
    if val is None:
        return 0
    if val and val > TS_BOUNDARY:
        return val / 1000
    return val


def resolve_features(val: Any, record: PackageRecord) -> tuple[str, ...]:
    if isinstance(val, tuple):
        return val
    if not val:
        return ()
    if isinstance(val, str):
        val = val.replace(" ", ",").split(",")
    return tuple(f for f in (ff.strip() for ff in val) if f)


def resolve_as_tuple(
    val: Any,
    record: PackageRecord,
    field_name: str = "sequence",
) -> tuple:
    if isinstance(val, tuple):
        return val
    if not val:
        return ()
    if isinstance(val, str):
        raise ValidationError(field_name, val)
    return tuple(val)


def resolve_optional_tuple(val: Any, record: PackageRecord) -> tuple | None:
    if val is None:
        return None
    return resolve_as_tuple(val, record, "_requested_specs")


def resolve_extra_depends(val: Any, record: PackageRecord) -> Mapping:
    if val is None:
        return frozendict()
    if not isinstance(val, Mapping):
        raise ValidationError("extra_depends", val)
    return deepfreeze(val) if val else frozendict()


def resolve_noarch(val: Any, record: PackageRecord) -> NoarchType | None:
    if val is None or isinstance(val, NoarchType):
        return val
    return NoarchType.coerce(val)


def resolve_package_type(val: Any, record: PackageRecord) -> PackageType | None:
    if val is None or isinstance(val, PackageType):
        return val
    return PackageType(val)


def resolve_platform(val: Any, record: PackageRecord) -> Platform | None:
    if val is None or isinstance(val, Platform):
        return val
    try:
        return Platform(val)
    except ValueError:
        return Platform[val]


def resolve_paths_data(val: Any, record: PrefixRecord) -> Any:
    if isinstance(val, dict):
        return PathsData(**val)
    return val


def resolve_link(val: Any, record: PrefixRecord) -> Any:
    if isinstance(val, dict):
        return Link(**val)
    return val


def dump_channel(val: Any) -> str:
    return str(val) if val else ""


def dump_timestamp(val: Any) -> int:
    if not val:
        return 0
    if val < TS_BOUNDARY:
        val *= 1000
    return int(val)


def dump_features(val: Any) -> str | tuple:
    if isinstance(val, (tuple, list)):
        return " ".join(val) if val else ()
    return val or ()


def dump_enum(val: Any) -> Any:
    return val.value if isinstance(val, enum.Enum) else val


def dump_nested(val: Any) -> Any:
    return val.dump() if isinstance(val, Dumpable) else val


def coerce_and_validate(name: str, val: Any) -> Any:
    """Preserve the scalar validation performed by the old Entity fields."""
    if val is None:
        if name in REQUIRED_FIELDS:
            raise ValidationError(name)
        return val
    if name in STRING_FIELDS:
        if isinstance(val, (int, float, complex)):
            return str(val)
        if not isinstance(val, str):
            raise ValidationError(name, val)
    elif name in INTEGER_FIELDS and not isinstance(val, int):
        raise ValidationError(name, val)
    elif name in ("timestamp", "indexed_timestamp") and not isinstance(
        val, (int, float)
    ):
        raise ValidationError(name, val)
    elif name in SEQUENCE_FIELDS and not isinstance(val, tuple):
        raise ValidationError(name, val)
    return val


class _DeletedTimestamp:
    """Read the date only when the stored timestamp no longer shadows this descriptor."""

    def __get__(self, record, owner):
        if record is None:
            return 0  # dataclass constructor default
        if date := getattr(record, "date", None):
            try:
                return int(dt_to_timestamp(isoparse(date)))
            except ValueError:
                pass
        return 0


class _NoarchPackageType:
    """Fall back to the package type implied by ``noarch`` when none is stored."""

    def __get__(self, record, owner):
        if record is None:
            return None  # dataclass constructor default
        value = record.__dict__.get("package_type")
        if value is None and (noarch := record.noarch) is not None:
            return NOARCH_TO_PACKAGE_TYPE.get(NoarchType.coerce(noarch))
        return value

    def __set__(self, record, value):
        record.__dict__["package_type"] = value

    def __delete__(self, record):
        record.__dict__.pop("package_type", None)


@dataclass(init=False, eq=False, repr=False)
class PackageRecord(DictSafeMixin):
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

    _required_fields: ClassVar[tuple[str, ...]] = REQUIRED_FIELDS

    ALIASES: ClassVar[dict[str, str]] = {
        "build_string": "build",
        "schannel": "channel",
        "filename": "fn",
    }

    FIELD_RESOLVERS: ClassVar[dict[str, Callable]] = {
        "channel": resolve_channel,
        "subdir": resolve_subdir,
        "fn": resolve_fn,
        "timestamp": resolve_timestamp,
        "indexed_timestamp": resolve_timestamp,
        "track_features": resolve_features,
        "features": resolve_features,
        "depends": partial(resolve_as_tuple, field_name="depends"),
        "constrains": partial(resolve_as_tuple, field_name="constrains"),
        "flags": partial(resolve_as_tuple, field_name="flags"),
        "extra_depends": resolve_extra_depends,
        "files": partial(resolve_as_tuple, field_name="files"),
        "noarch": resolve_noarch,
        "package_type": resolve_package_type,
        "platform": resolve_platform,
    }

    DUMP_TRANSFORMS: ClassVar[dict[str, Callable]] = {
        "channel": dump_channel,
        "timestamp": dump_timestamp,
        "indexed_timestamp": dump_timestamp,
        "track_features": dump_features,
        "features": dump_features,
        "platform": dump_enum,
        "noarch": dump_enum,
        "package_type": dump_enum,
        "link": dump_nested,
        "paths_data": dump_nested,
    }

    # the canonical code abbreviation for PackageRef is `pref`
    # fields required to uniquely identifying a package
    name: str = ""
    """The name of the package.

    Part of the :attr:`_pkey`.
    """

    version: str = ""
    """The version of the package.

    Part of the :attr:`_pkey`.
    """

    build: str = ""
    """The build string of the package.

    Part of the :attr:`_pkey`.
    """

    build_number: int = 0
    """The build number of the package.

    Part of the :attr:`_pkey`.
    """

    channel: Channel | None = None
    """The channel where the package can be found."""

    subdir: str | None = None
    """The subdir, i.e. ``noarch`` or a platform (``linux-64`` or similar).

    Part of the :attr:`_pkey`.
    """

    fn: str | None = None
    """The filename of the package.

    Only part of the :attr:`_pkey` if :ref:`separate_format_cache <auto-config-reference>`
    is ``true`` (default: ``false``).
    """

    md5: str | None = None
    """The md5 checksum of the package."""

    legacy_bz2_md5: str | None = None
    """If this is a ``.conda`` package and a corresponding ``.tar.bz2`` package exists, this may contain the md5 checksum of that package."""

    legacy_bz2_size: int | None
    """If this is a ``.conda`` package and a corresponding ``.tar.bz2`` package exists, this may contain the size of that package."""

    url: str | None = None
    """The download url of the package."""

    sha256: str | None = None
    """The sha256 checksum of the package."""

    arch: str | None  # so legacy
    platform: Platform | None  # so legacy

    depends: tuple[str, ...] = ()
    constrains: tuple[str, ...] = ()
    flags: tuple[str, ...] = ()
    extra_depends: Mapping[str, tuple[str, ...]] = frozendict()
    track_features: tuple[str, ...] = ()
    features: tuple[str, ...] = ()

    noarch: NoarchType | None = None  # TODO: rename to package_type
    preferred_env: str | None = None
    python_site_packages_path: str | None = None
    license: str | None = None
    license_family: str | None = None
    package_type: PackageType | None = _NoarchPackageType()

    timestamp: int | float = _DeletedTimestamp()
    indexed_timestamp: int | float = 0

    # the canonical code abbreviation for PackageRecord is `prec`, not to be confused with
    # PackageCacheRecord (`pcrec`) or PrefixRecord (`prefix_rec`)
    #
    # important for "choosing" a package (i.e. the solver), listing packages
    # (like search), and for verifying downloads
    #
    # this is the highest level of the record inheritance model that MatchSpec is designed to
    # work with

    date: str | None
    size: int | None

    metadata: set[str] = field(default_factory=set, repr=False)
    _pkey_cache: tuple | None = field(
        default=None, repr=False, compare=False, init=False
    )
    _hash_cache: int | None = field(default=None, repr=False, compare=False, init=False)
    _sort_key_cache: tuple | None = field(
        default=None, repr=False, compare=False, init=False
    )

    def __init_subclass__(cls, **kwargs):
        super().__init_subclass__(**kwargs)
        if "__dataclass_fields__" not in cls.__dict__:
            return
        # A slotted dataclass rebuild can mask inherited computed fields.
        for name in ("md5", "package_type", "timestamp"):
            if name in cls.__dict__.get("__slots__", ()):
                for base in cls.__mro__[1:]:
                    if name in base.__dict__:
                        if isinstance(
                            value := base.__dict__[name],
                            (property, _DeletedTimestamp, _NoarchPackageType),
                        ):
                            setattr(cls, name, value)
                        break

    def __init__(self, **kwargs: Any) -> None:
        setattr_ = object.__setattr__

        for alias, canonical in self.ALIASES.items():
            if alias in kwargs and canonical not in kwargs:
                kwargs[canonical] = kwargs.pop(alias)

        for name in self._required_fields:
            if name not in kwargs or kwargs[name] is None:
                raise ValidationError(
                    name,
                    msg=(
                        f"{self.__class__.__name__} requires a {name} field. "
                        f"Instantiated with {kwargs}"
                    ),
                )

        for name, default, default_factory in get_field_info(self.__class__):
            val = kwargs.get(name, SENTINEL)
            if val is SENTINEL:
                if default_factory is not None:
                    val = default_factory()
                elif (
                    default is None
                    and name not in self.FIELD_RESOLVERS
                    and getattr(type(self), name, SENTINEL) is None
                ):
                    continue
                else:
                    val = default
            if val is SENTINEL:
                continue
            if name not in self.FIELD_RESOLVERS:
                val = coerce_and_validate(name, val)
            setattr_(self, name, val)

        for name, default, default_factory in get_field_info(type(self), init=False):
            if default_factory is not None:
                setattr_(self, name, default_factory())
            elif (
                default is not SENTINEL
                and getattr(type(self), name, SENTINEL) is not default
            ):
                setattr_(self, name, default)

        for name, resolve in self.FIELD_RESOLVERS.items():
            val = (
                self.__dict__.get(name, SENTINEL)
                if name == "package_type"
                else getattr(self, name, SENTINEL)
            )
            if val is not SENTINEL:
                resolved = resolve(val, self)
                setattr_(self, name, coerce_and_validate(name, resolved))

        for fname in INTERN_FIELDS:
            val = getattr(self, fname, None)
            if isinstance(val, str):
                setattr_(self, fname, sys.intern(val))

    def __setattr__(self, name: str, value: Any) -> None:
        if value is None and (
            name in self._required_fields or name in ("timestamp", "date")
        ):
            raise ValidationError(name)
        if resolve := self.FIELD_RESOLVERS.get(name):
            value = resolve(value, self)
        value = coerce_and_validate(name, value)
        object.__setattr__(self, name, value)

    def __delattr__(self, name: str) -> None:
        if name in self._required_fields:
            raise AttributeError(f"The {name} field is required and cannot be deleted.")
        if name == "timestamp" and name not in self.__dict__:
            return
        object.__delattr__(self, name)

    def __contains__(self, item: str) -> bool:
        if (
            item not in get_known_fields(type(self))
            or item in FIELDS_EXCLUDED_FROM_DUMP
        ):
            return False
        value = getattr(self, item, None)
        if item in SEQUENCE_FIELDS or item == "extra_depends":
            return bool(value)
        return value is not None

    def __iter__(self):
        for name, _, _ in get_field_info(type(self)):
            if name in self:
                yield name

    def items(self):
        return ((name, getattr(self, name)) for name in self)

    def __getitem__(self, item: str) -> Any:
        try:
            return getattr(self, item)
        except AttributeError:
            raise KeyError(item) from None

    def get(self, item: str, default: Any = None) -> Any:
        return getattr(self, item, default)

    @property
    def channel_name(self) -> str | None:
        """str: The canonical name of the channel of this package.

        Part of the :attr:`_pkey`.
        """
        ch = self.channel
        if ch is None:
            return None
        return getattr(ch, "canonical_name", str(ch))

    def effective_package_type(self) -> PackageType | None:
        val = self.package_type
        if val is not None:
            return val
        noarch_val = self.noarch
        if noarch_val:
            noarch_coerced = (
                noarch_val
                if isinstance(noarch_val, NoarchType)
                else NoarchType.coerce(noarch_val)
            )
            return NOARCH_TO_PACKAGE_TYPE.get(noarch_coerced)
        return None

    @property
    def _pkey(self) -> tuple:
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
        cached = self._pkey_cache
        if cached is not None:
            return cached
        ch = self.channel
        ch_name = getattr(ch, "canonical_name", str(ch)) if ch else ""
        pk: list[Any] = [
            ch_name,
            self.subdir,
            self.name,
            self.version,
            self.build_number,
            self.build,
        ]
        # NOTE: fn is included to distinguish between .conda and .tar.bz2 packages
        if context.separate_format_cache:
            pk.append(self.fn)
        result = tuple(pk)
        object.__setattr__(self, "_pkey_cache", result)
        return result

    def __hash__(self) -> int:
        cached = self._hash_cache
        if cached is not None:
            return cached
        h = hash(self._pkey)
        object.__setattr__(self, "_hash_cache", h)
        return h

    def __eq__(self, other: object) -> bool:
        if not hasattr(other, "_pkey"):
            return NotImplemented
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
        cached = self._sort_key_cache
        if cached is not None:
            return cached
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
        result = tuple(key)
        object.__setattr__(self, "_sort_key_cache", result)
        return result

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

    def dump(self) -> dict[str, Any]:
        result: dict[str, Any] = {}
        transforms = self.DUMP_TRANSFORMS
        # Cache records serialize a calculated checksum without the deprecation warning.
        get = (
            PackageCacheRecord._read_field
            if isinstance(self, PackageCacheRecord)
            else getattr
        )
        for name, include_default, default in get_dump_specs(self.__class__):
            val = get(self, name, SENTINEL)
            if val is SENTINEL:
                continue

            if val is None:
                if not include_default:
                    continue
                if default is not SENTINEL and default is None:
                    continue
            if not include_default:
                if (
                    (default is not SENTINEL and val == default)
                    or val == ()
                    or val == 0
                ):
                    continue

            transform = transforms.get(name)
            if transform is not None:
                val = transform(val)

            result[name] = val
        return result

    def json(self, indent=None, separators=None, **kwargs) -> str:
        return conda_json.dumps(self, indent=indent, separators=separators, **kwargs)

    def pretty_json(self, indent=2, separators=(",", ": "), **kwargs) -> str:
        return conda_json.dumps(self, indent=indent, separators=separators, **kwargs)

    @classmethod
    def from_objects(cls, *objects: Any, **overrides: Any) -> PackageRecord:
        kwargs: dict[str, Any] = {}
        known = get_known_fields(cls)

        for obj in objects:
            if isinstance(obj, dict):
                src = obj
            elif isinstance(obj, Dumpable):
                src = obj.dump()
                if isinstance(obj, PackageRecord):
                    # Empty sequences and zero timestamps still take precedence.
                    for name in FIELDS_WITHOUT_DEFAULT_IN_DUMP:
                        if name not in src:
                            value = getattr(obj, name, None)
                            if value == () or value == 0:
                                src[name] = value
            elif is_dataclass(obj):
                src = {f.name: getattr(obj, f.name) for f in fields(obj)}
            elif hasattr(obj, "__dict__"):
                src = obj.__dict__
            else:
                src = {
                    name: getattr(obj, name)
                    for name in known | cls.ALIASES.keys()
                    if hasattr(obj, name)
                }
            for k, v in src.items():
                target = cls.ALIASES.get(k, k) if k not in known else k
                if target in known and target not in kwargs and v is not None:
                    kwargs[target] = v
        kwargs.update(overrides)
        return cls(**kwargs)

    @classmethod
    def from_json(cls, json_str: str) -> PackageRecord:
        return cls(**json.loads(json_str))

    @classmethod
    def load(cls, data_dict: dict[str, Any]) -> PackageRecord:
        return cls(**data_dict)

    def __str__(self) -> str:
        ch = self.channel
        ch_name = getattr(ch, "canonical_name", "") if ch else ""
        return f"{ch_name}/{self.subdir}::{self.name}=={self.version}={self.build}"

    def __repr__(self) -> str:
        parts: list[str] = []
        get = (
            PackageCacheRecord._read_field
            if isinstance(self, PackageCacheRecord)
            else getattr
        )
        for f_obj in fields(self.__class__):
            if f_obj.name in CACHE_FIELDS or f_obj.name == "metadata":
                continue
            val = get(self, f_obj.name, SENTINEL)
            if val is SENTINEL or val is None or val == () or val == "":
                continue
            parts.append(f"{f_obj.name}={val!r}")
        return f"{self.__class__.__name__}({', '.join(parts)})"

    def dist_str(self, canonical_name: bool = True) -> str:
        ch = self.channel
        if ch is None:
            ch_str = ""
        elif canonical_name:
            ch_str = getattr(ch, "canonical_name", str(ch))
        else:
            ch_str = getattr(ch, "name", str(ch))
        subdir = self.subdir
        sub = f"/{subdir}" if subdir else ""
        return f"{ch_str}{sub}::{self.name}-{self.version}-{self.build}"

    def dist_fields_dump(self) -> dict[str, Any]:
        ch = self.channel
        return {
            "base_url": getattr(ch, "base_url", "") if ch else "",
            "build_number": self.build_number,
            "build_string": self.build,
            "channel": getattr(ch, "name", "") if ch else "",
            "dist_name": self.dist_str().split(":")[-1],
            "name": self.name,
            "platform": self.subdir,
            "version": self.version,
        }

    def to_match_spec(self) -> MatchSpec:
        from .match_spec import MatchSpec

        return MatchSpec(
            channel=self.channel,
            subdir=self.subdir,
            name=self.name,
            version=self.version,
            build=self.build,
        )

    def to_simple_match_spec(self) -> MatchSpec:
        from .match_spec import MatchSpec

        return MatchSpec(name=self.name, version=self.version)

    @property
    def is_unmanageable(self) -> bool:
        return self.effective_package_type() in PackageType.unmanageable_package_types()

    @property
    def combined_depends(self) -> tuple:
        from .match_spec import MatchSpec

        result = {ms.name: ms for ms in MatchSpec.merge(self.depends)}
        for spec in self.constrains or ():
            ms = MatchSpec(spec)
            result[ms.name] = MatchSpec(ms, optional=(ms.name not in result))
        return tuple(result.values())

    @property
    def namekey(self) -> str:
        return f"global:{self.name}"

    @property
    def spec(self) -> str:
        """Return package spec: name=version=build"""
        return f"{self.name}={self.version}={self.build}"

    @property
    def spec_no_build(self) -> str:
        """Return package spec without build: name=version"""
        return f"{self.name}={self.version}"

    def record_id(self) -> str:
        # WARNING: This is right now only used in link.py _change_report_str(). It is not
        #          the official record_id / uid until it gets namespace.  Even then, we might
        #          make the format different.  Probably something like
        #              channel_name/subdir:namespace:name-version-build_number-build_string
        ch = self.channel
        ch_name = getattr(ch, "name", "") if ch else ""
        return f"{ch_name}/{self.subdir}::{self.name}-{self.version}-{self.build}"

    @classmethod
    def feature(cls, feature_name: str) -> PackageRecord:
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
        cls,
        name: str,
        version: str | None = None,
        build_string: str | None = None,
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


class Md5Field(StringField):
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


@dataclass(init=False, eq=False, repr=False)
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

    _required_fields: ClassVar[tuple[str, ...]] = (
        *REQUIRED_FIELDS,
        "package_tarball_full_path",
        "extracted_package_dir",
    )

    package_tarball_full_path: str
    """Full path to the local package file."""

    extracted_package_dir: str
    """Full path to the local extracted package."""

    _memoized_md5: str | None = field(
        default=None, repr=False, compare=False, init=False
    )

    @property
    def is_fetched(self) -> bool:
        """bool: Whether the package file exists locally."""
        from ..gateways.disk.read import isfile

        return isfile(self.package_tarball_full_path)

    @property
    def is_extracted(self) -> bool:
        """bool: Whether the package has been extracted locally."""
        from ..gateways.disk.read import isdir, isfile

        epd = self.extracted_package_dir
        return isdir(epd) and isfile(str(Path(epd) / "info" / "index.json"))

    @property
    def tarball_basename(self) -> str:
        """str: The basename of the local package file."""
        return Path(self.package_tarball_full_path).name

    def matches_metadata(self, package_ref: PackageRecord | MatchSpec) -> bool:
        """Match available size and MD5 against the requested package.

        Accept missing values and the requested package's legacy archive metadata.
        """
        for key in ("size", "md5"):
            if key == "md5" and isinstance(package_ref, PackageCacheRecord):
                expected = package_ref._md5()
            else:
                expected = package_ref.get(key)
            if expected is None:
                continue
            cached = self._md5() if key == "md5" else self.get(key)
            if cached is not None and cached not in (
                expected,
                package_ref.get(f"legacy_bz2_{key}"),
            ):
                return False
        return True

    @property
    def md5(self) -> str | None:
        """The md5 checksum of the package.

        If the package file exists locally, this class can calculate a missing checksum on-the-fly.
        """
        auto = self.__dict__.get("md5") is None
        value = self._md5()
        if auto and value is not None:
            deprecated.topic(
                "27.3",
                "27.9",
                topic="Implicit md5 auto-compute on PackageCacheRecord.md5",
                addendum="Call PackageCacheRecord.calculate_md5sum() explicitly instead.",
            )
        return value

    @md5.setter
    def md5(self, value: str | None) -> None:
        self.__dict__["md5"] = value

    @md5.deleter
    def md5(self) -> None:
        self.__dict__.pop("md5", None)

    def _md5(self) -> str | None:
        """Return the stored checksum, or calculate it without a warning."""
        stored = self.__dict__.get("md5")
        return self.calculate_md5sum() if stored is None else stored

    def _read_field(self, name: str, default: Any) -> Any:
        """Read a field for serialization without the implicit-checksum warning."""
        return self._md5() if name == "md5" else getattr(self, name, default)

    def calculate_md5sum(self) -> str | None:
        memoized = self._memoized_md5
        if memoized:
            return memoized
        if Path(self.package_tarball_full_path).is_file():
            from ..gateways.disk.read import compute_sum

            md5sum = compute_sum(self.package_tarball_full_path, "md5")
            object.__setattr__(self, "_memoized_md5", md5sum)
            return md5sum
        return None

    _calculate_md5sum = calculate_md5sum


@dataclass(init=False, eq=False, repr=False)
class SolvedRecord(PackageRecord):
    """Representation of a package that has been returned as part of a solver solution.

    This sits between :class:`PackageRecord` and :class:`PrefixRecord`, simply adding
    ``requested_spec`` (and ``requested_specs``) so they can be used in lockfiles without
    requiring the artifact on disk.
    """

    ALIASES: ClassVar[dict[str, str]] = {
        **PackageRecord.ALIASES,
        "requested_specs": "_requested_specs",
    }

    FIELD_RESOLVERS: ClassVar[dict[str, Callable]] = {
        **PackageRecord.FIELD_RESOLVERS,
        "_requested_specs": resolve_optional_tuple,
    }

    requested_spec: str | None
    """
    The :class:`MatchSpec` that the user requested or ``None``
    if the package it was installed as a dependency.
    """

    _requested_specs: tuple[str, ...] | None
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
        val = self.get("_requested_specs")
        if val:
            return tuple(val)
        spec = self.get("requested_spec")
        if spec:
            return (spec,)
        return ()

    def dump(self) -> dict[str, Any]:
        """
        We need to expose _requested_specs as its public counterpart,
        and also expose single specs as a plural list for backwards compatibility.
        """
        dumped = PackageRecord.dump(self)
        if dumped.get("_requested_specs"):
            dumped["requested_specs"] = list(dumped.pop("_requested_specs"))
        elif spec := dumped.get("requested_spec"):
            dumped["requested_specs"] = [spec]
        return dumped


@dataclass(init=False, eq=False, repr=False)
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

    FIELD_RESOLVERS: ClassVar[dict[str, Callable]] = {
        **SolvedRecord.FIELD_RESOLVERS,
        "paths_data": resolve_paths_data,
        "link": resolve_link,
    }

    package_tarball_full_path: str
    """The path to the originating package file, usually in the local cache."""

    extracted_package_dir: str
    """The path to the extracted package directory, usually in the local cache."""

    files: tuple[str, ...] = ()
    """The list of all files comprising the package as relative paths from the prefix root."""

    paths_data: Any
    """List with additional information about the files, e.g. checksums and link type."""

    link: Any
    """Information about how the package was linked into the prefix."""

    # app = ComposableField(App, required=False)

    # There have been requests in the past to save remote server auth
    # information with the package.  Open to rethinking that though.
    auth: str | None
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
        if paths_data := self.get("paths_data"):
            for path_data in paths_data.paths:
                if path_data.path_type in (PathEnum.softlink, PathEnum.directory):
                    continue
                if getattr(path_data, "size_in_bytes", None) is not None:
                    total_size += path_data.size_in_bytes
                    continue
                file_path = prefix_path / path_data._path
                try:
                    total_size += file_path.stat().st_size
                except OSError:
                    pass
        return total_size

    # @classmethod
    # def load(cls, conda_meta_json_path):
    #     return cls()


for _name in (
    "NoarchField",
    "TimestampField",
    "IndexedTimestampField",
    "_FeaturesField",
    "ChannelField",
    "SubdirField",
    "FilenameField",
    "PackageTypeField",
    "Md5Field",
):
    deprecated.constant(
        "27.3",
        "27.9",
        _name,
        globals().pop(_name),
        addendum=(
            "auxlib.Entity-based record field descriptors are no longer used "
            "by conda's record classes; record classes have moved to "
            "``@dataclass``. Subclasses of "
            "``conda.auxlib.entity.Entity`` can keep the descriptor by "
            "vendoring it or by importing the base class from "
            "``conda.auxlib.entity`` directly."
        ),
    )
del _name
