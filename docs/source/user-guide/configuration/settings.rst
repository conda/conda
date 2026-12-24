========
Settings
========

This page contains an overview of many important settings available in conda
with examples where possible.

General configuration
=====================

.. _config-channels:

``channels``: Channel locations
-------------------------------

Listing channel locations in the ``.condarc`` file overrides
conda defaults, causing conda to search only the channels listed there
in the order given.

Use ``defaults`` to automatically include all default channels.
Non-URL channels are interpreted as Anaconda.org user or organization
names. You can change this by modifying the ``channel_alias`` as described
in :ref:`set-ch-alias`. The default is just ``defaults``.

**Example:**

.. code-block:: yaml

  channels:
    - <anaconda_dot_org_username>
    - http://some.custom/channel
    - file:///some/local/directory
    - defaults

To select channels for a single environment, put a ``.condarc``
file in the root directory of that environment (or use the
``--env`` option when using ``conda config``).

**Example:** If you have installed Miniconda with Python 3 in your
home directory and the environment is named "flowers", the
path may be::

  ~/miniconda3/envs/flowers/.condarc

.. _default-channels:

``default_channels``: Default channels
--------------------------------------

Normally, the defaults channel points to several channels at the
`repo.anaconda.com <https://repo.anaconda.com/>`_ repository, but if
``default_channels`` is defined, it sets the new list of default channels.
This is especially useful for airgapped and enterprise installations.

To ensure that all users only pull packages from an on-premises
repository, an administrator can set both :ref:`channel alias <channel-alias>` and
``default_channels``.

.. code-block:: yaml

  default_channels:
    - http://some.custom/channel
    - file:///some/local/directory

.. seealso::

   :ref:`custom_multichannels <custom-multichannels>` can also be used to override the
   ``defaults`` multichannel.

.. _custom-multichannels:

``custom_multichannels``: Define custom multichannels
-----------------------------------------------------

A multichannel is a metachannel composed of multiple channels. The only reserved
multichannel is ``local``, which is a list of ``file://`` channel locations where
conda-build stashes successfully-built packages and cannot be overridden.

Other multichannels, including ``defaults``, can be defined or customized with
``custom_multichannels``, where the key is the multichannel name and the value is
a list of channel names and/or channel URLs.

**Example:**

.. code-block:: yaml

  custom_multichannels:
    my-multichannel:
      - http://some.custom/channel
      - conda-forge

.. versionchanged:: 26.1.0

   ``custom_multichannels`` can now be used to define the ``defaults`` multichannel,
   providing an alternative to the :ref:`default_channels <default-channels>` setting.
   The ``default_channels`` setting exists for historical reasons when ``defaults``
   was a reserved multichannel name.

   For example, to point the ``defaults`` multichannel to a custom mirror:

   .. code-block:: yaml

     custom_multichannels:
       defaults:
         - https://my-mirror.com/pkgs/main
         - https://my-mirror.com/pkgs/r

   This is equivalent to setting ``default_channels`` to the same list of channels.
   If both ``default_channels`` and ``custom_multichannels.defaults`` are defined,
   ``custom_multichannels.defaults`` takes precedence.

.. _auto-update-conda:


.. _channel-settings:

``channel_settings``: Extra settings for individual channels
------------------------------------------------------------

.. versionadded:: 23.3.0

.. versionadded:: 26.9.0
   Support for channel-specific ``exclude_newer`` settings.

With ``channel_settings``, it is possible to add extra configuration options
for individual channels. This is used to register additional authentication
handlers for conda via the :doc:`/dev-guide/plugins/auth_handlers` plugin hook
and to set channel-specific ``exclude_newer`` policies.

Here is an example of how it may be defined provided there was an available authentication
handler called, "test-auth-handler" registered via the aforementioned plugin hook:

.. code-block:: yaml

  channel_settings:
     - channel: https://some.custom/channel
       auth: test-auth-handler
       user: my-user-account
     - channel: https://some.base-url-prefix/*
       auth: another-auth-handler
     - channel: conda-forge
       exclude_newer: 7d
     - channel: defaults
       exclude_newer: 14d

.. note::

   Each entry in ``channel_settings`` needs to define the ``channel`` attribute so that
   the configuration knows which channel these settings are associated with. The
   ``channel`` attribute may be a channel name, a multichannel name such as
   ``defaults``, a channel URL, or a glob-like URL pattern. Multichannel settings
   apply to their resolved member channels. For glob-like URL patterns, the HTTP
   schema must match exactly to the channel URL, so a pattern like ``*`` is not valid.


``allowlist_channels`` and ``denylist_channels``: Allow or deny specific channels
---------------------------------------------------------------------------------

.. versionadded:: 24.9.0

  The ``denylist_channels`` setting was introduced in conda 24.9.0 complementing the
  existing ``allowlist_channels`` setting.

With ``allowlist_channels`` and ``denylist_channels``, you can allow or deny specific channels
from being used in conda operations. This is useful for restricting the channels that conda
can access, especially in enterprise or multi-user environments.

The denylist takes precedence over the allowlist. If a channel is in both lists, it is denied.

**Examples:**

An example which allows the ``defaults`` and ``conda-forge`` channels with the ``allowlist_channels``
setting is:

.. code-block:: yaml

  allowlist_channels:
    - defaults
    - conda-forge

An example which denies the ``conda-forge`` channel with the ``denylist_channels`` setting is:

.. code-block:: yaml

  denylist_channels:
    - conda-forge

An example which explicitly allows the ``defaults`` channel but denies the ``conda-forge`` channel
by using both the ``allowlist_channels`` and ``denylist_channels`` settings is:

.. code-block:: yaml

  allowlist_channels:
    - defaults
  denylist_channels:
    - conda-forge

An example to show that channels are automatically normalized based on their base URLs,
so you can use either the full channel URL or just the base URL:

.. code-block:: yaml

  allowlist_channels:
    - defaults
  denylist_channels:
    - https://conda.anaconda.org/conda-forge/linux-64

An example that denies using ``defaults`` (which maps to the :ref:`default_channels <default-channels>`)
configuration option:

.. code-block:: yaml

  denylist_channels:
    - defaults

.. note::

  The :ref:`defaults channel <default-channels>` points to a list of channels at the
  `repo.anaconda.com <https://repo.anaconda.com/>`_ repository by default.

An example to explicitly deny the channels that are hosted on ``repo.anaconda.com``:

.. code-block:: yaml

  denylist_channels:
    - https://repo.anaconda.com/pkgs/main
    - https://repo.anaconda.com/pkgs/r
    - https://repo.anaconda.com/pkgs/msys2


``auto_update_conda``: Update conda automatically
-------------------------------------------------

When ``True``, conda updates itself any time a user updates or
installs a package in the root environment. When ``False``,
conda updates itself only if the user manually issues a
``conda update`` command. The default is ``True``.

**Example:**

.. code-block:: yaml

  auto_update_conda: False

.. _always-yes:

``always_yes``: Always yes
--------------------------

Choose the ``yes`` option whenever asked to proceed, such as
when installing. Same as using the ``--yes`` flag at the
command line. The default is ``False``.

**Example:**

.. code-block:: yaml

  always_yes: True

.. _accessible-colors:

``accessible_colors``: Limit color palette
------------------------------------------

.. versionadded:: 26.11.0

Limit terminal output to the standard 4-bit (16-color) ANSI palette,
regardless of what the terminal reports it supports. This can help with
color-limited terminals, low-contrast terminal themes, and color vision
differences. The setting does not remove color entirely; to disable color,
set the ``NO_COLOR`` environment variable, which takes precedence over this
setting. It applies independently of the ``console`` reporter backend.
The default is ``False``.

The setting can also be enabled with ``conda config --set accessible_colors true``
or the ``CONDA_ACCESSIBLE_COLORS`` environment variable.

**Example:**

.. code-block:: yaml

  accessible_colors: True

.. _show-channel-urls:

``show_channel_urls``: Show channel URLs
----------------------------------------

Show channel URLs in ``conda list`` and when displaying what is
going to be downloaded. The default is ``False``.

**Example:**

.. code-block:: yaml

  show_channel_urls: True

.. _change-command-prompt:

``changeps1``: Change command prompt
------------------------------------

When using ``conda activate``, change the command prompt from ``$PS1``
to include the activated environment. The default is ``True``.

**Example:**

.. code-block:: yaml

  changeps1: False

.. note::

  In the Fish shell, the command prompt is not constructed from an
  environment variable but is generated by shell functions. These
  prompt functions are redefined by ``conda init`` regardless of the
  value of ``changeps1``. The redefinition of the Fish prompt
  functions can be disabled by setting the environment variable
  ``CONDA_DISABLE_FISH_PROMPT`` to any value.

.. _add-pip-python-dependency:

``add_pip_as_python_dependency``: Add pip as Python dependency
--------------------------------------------------------------

Add ``pip`` as a dependency of ``python``.
This ensures that ``pip`` is always installed any time ``python`` is installed.
The default is ``True``.

A future conda release may change that default to ``False``
(see https://github.com/conda/conda/issues/16404).
The setting itself will remain supported. If you still want ``pip`` after
the default changes, either install it explicitly::

  conda create --name myenv python pip

or keep the current automatic behavior by setting
``add_pip_as_python_dependency`` to ``True``::

  conda config --set add_pip_as_python_dependency True

**Example:**

.. code-block:: yaml

  add_pip_as_python_dependency: False

.. _use-pip:

``use_pip``: Use pip
--------------------

Use pip when listing packages with ``conda list``. This does not
affect any conda command or functionality other than the output
of the command ``conda list``. The default is ``True``.

**Example:**

.. code-block:: yaml

  use_pip: False

.. _config-proxy:

``proxy_servers``: Configure conda for use behind a proxy server
----------------------------------------------------------------

By default, proxy settings are pulled from the HTTP_PROXY and
HTTPS_PROXY environment variables or the system. Setting them
here overrides that default:

.. code-block:: yaml

  proxy_servers:
      http: http://user:pass@corp.com:8080
      https: http://user:pass@corp.com:8080

.. admonition:: Mixing HTTPS and HTTP

  The protocol in the URL (either ``http://`` or ``https://``) should match
  the actual protocol of your proxy server. The keys ``http`` and ``https`` in
  the above example merely indicate the type of traffic to route, not the
  protocol of the proxy server itself. Ensure that both keys use the correct
  protocol based on your proxy server's configuration.

To give a proxy for a specific scheme and host, use the
``scheme://hostname`` form for the key. This matches for any request
to the given scheme and exact host name:

.. code-block:: yaml

  proxy_servers:
    'http://10.20.1.128': 'http://10.10.1.10:5323'

If you do not include the username and password or if
authentication fails, conda prompts for a username and password.

If your password contains special characters, you need to escape
them as described in `Percent-encoding reserved characters
<https://en.wikipedia.org/wiki/Percent-encoding#Percent-encoding_reserved_characters>`_
on Wikipedia.

Be careful not to use ``http`` when you mean ``https`` or
``https`` when you mean ``http``.


.. _SSL_verification:

``ssl_verify``: SSL verification
--------------------------------

If you are behind a proxy that does SSL inspection, such as a
Cisco IronPort Web Security Appliance (WSA), you may need to use
``ssl_verify`` to override the SSL verification settings.

By default, this variable is ``True``, which means that SSL
verification is used and conda verifies certificates for SSL
connections. Setting this variable to ``False`` disables the
connection's normal security and is not recommended:

.. code-block:: yaml

  ssl_verify: False

.. versionadded:: 23.9.0
   The ``ssl_verify: truststore`` setting is only available with conda 23.9.0 or later.

If the certificate authority is already trusted by the operating
system, for instance because it was installed by a system
administrator, you can tell conda to use the operating system
certificate store by setting ``ssl_verify`` to "truststore":

.. code-block:: yaml

  ssl_verify: truststore

You can also set ``ssl_verify`` to a string path to a certificate,
which can be used to verify SSL connections:

.. code-block:: yaml

  ssl_verify: corp.crt

.. _offline-mode-only:

``offline``: Offline mode only
------------------------------

Filters out all channel URLs that do not use the ``file://``
protocol. The default is ``False``.

**Example:**

.. code-block:: yaml

  offline: True

Advanced configuration
======================

.. _disallow-soft-linking:

``allow_softlinks``: Allow soft-linking
------------------------------------------

When ``allow_softlinks`` is ``True``, conda uses hard links when
possible and soft links (symlinks) when hard links are not
possible, such as when installing on a different file system
than the one that the package cache is on.

When ``allow_softlinks`` is ``False``, conda still uses
hard links when possible, but when it is not possible, conda
copies files. Individual packages can override this option,
specifying that certain files should never be soft linked.

The default is ``False``.

**Example:**

.. code-block:: yaml

  allow_softlinks: False

You can also set this with the ``CONDA_ALLOW_SOFTLINKS`` environment variable.

.. _set-ch-alias:

.. _channel-alias:

``channel_alias``: Set a channel alias
--------------------------------------

Whenever you use the ``-c`` or ``--channel`` flag to give conda a
channel name that is not a URL, conda prepends the ``channel_alias``
to the name that it was given. The default ``channel_alias`` is
https://conda.anaconda.org.

If ``channel_alias`` is set
to ``https://my.anaconda.repo:8080/conda/``, then a user who runs the
command ``conda install -c conda-forge some-package`` will install the
package some-package from ``https://my.anaconda.repo:8080/conda/conda-forge``.

For example, the command::

  conda install --channel asmeurer <package>

is the same as::

  conda install --channel https://conda.anaconda.org/asmeurer <package>

You can set ``channel_alias`` to your own repository.

**Example:** To set ``channel_alias`` to your repository at
https://your.repo.com:

.. code-block:: yaml

  channel_alias: https://your.repo/

On Windows, you must include a slash ("/") at the end of the URL:

**Example:** https://your.repo/conda/

When ``channel_alias`` set to your repository at
https://your.repo.com::

  conda install --channel jsmith <package>

is the same as::

  conda install --channel https://your.repo.com/jsmith <package>

You can also set this with the ``CONDA_CHANNEL_ALIAS`` environment variable.

.. _config-add-default-pkgs:

``create_default_packages``: Always add packages by default
-----------------------------------------------------------

When creating new environments, add the specified packages by
default. The default packages are installed in every environment
you create. You can override this option at the command prompt
with the ``--no-default-packages`` flag. The default is to not
include any packages.

**Example:**

.. code-block:: yaml

  create_default_packages:
    - pip
    - ipython
    - scipy=0.15.0

You can also set this with the ``CONDA_CREATE_DEFAULT_PACKAGES`` environment
variable, as a comma-separated list::

  CONDA_CREATE_DEFAULT_PACKAGES=pip,ipython,scipy=0.15.0

.. _track-features:

``track_features``: Track features
----------------------------------

Enable certain features to be tracked by default. The default is
to not track any features. This is similar to adding MKL to
the ``create_default_packages`` list.

**Example:**

.. code-block:: yaml

  track_features:
    - mkl

You can also set this with the ``CONDA_TRACK_FEATURES`` environment variable,
as a comma-separated list::

  CONDA_TRACK_FEATURES=mkl,debug

.. _disable-updating:

``update_modifier``: Control how dependencies are updated
---------------------------------------------------------

By default, ``conda install`` updates the given package to the
latest version and installs any dependencies necessary for
that package. However, if dependencies that satisfy the package's
requirements are already installed, conda will not update those
packages to the latest version.

If you would prefer that conda update all dependencies to the latest
version that is compatible with the environment, set ``update_modifier``
to ``update_deps``. This is the same as passing ``--update-deps`` to
``conda install`` or ``conda update``.

The accepted values are:

* ``update_specs``: update only the requested packages and the dependencies
  they need. This is the default.
* ``update_deps``: also update dependencies that have newer compatible
  versions available.
* ``freeze_installed``: do not update or change already-installed
  dependencies. This is the same as ``--freeze-installed``.
* ``update_all``: update every installed package in the environment. This is
  the same as ``--update-all``.
* ``specs_satisfied_skip_solve``: exit early without running the solver if the
  requested specifications are already satisfied. This is the same as
  ``--satisfied-skip-solve``.

**Example:**

.. code-block:: yaml

   update_modifier: update_deps

You can also set this with the ``CONDA_UPDATE_MODIFIER`` environment variable.

.. note::

   Conda still ensures that dependency specifications are
   satisfied. Thus, some dependencies may still be updated or,
   conversely, this may prevent packages given at the command line
   from being updated to their latest versions. You can always
   specify versions at the command line to force conda to install a
   given version, such as ``conda install numpy=1.9.3``.

To avoid updating only specific packages in an environment, a
better option may be to pin them. For more information, see
:ref:`pinning-packages`.

.. _exclude-newer:

``exclude_newer``: Exclude newer packages
-----------------------------------------

.. versionadded:: 26.9.0

Exclude package records with timestamps after the configured cutoff. For a
one-off solve, the same value can be provided with the ``--exclude-newer``
option for ``conda create``, ``conda install``, or ``conda update``. A configured
``exclude_newer`` policy also filters ``conda search`` results.

Values may be compact durations such as ``7d``, ``3d12h``, or ``1w``,
ISO 8601 durations such as ``P7D``, RFC 3339 timestamps such as
``2026-04-01T12:00:00Z``, ISO 8601 dates such as ``2026-04-01``, or a
plain number of seconds. Date-only values are interpreted as the start of the
next day in UTC. Set this value to ``0`` for no delay, using the current time as
the cutoff. Leave it empty to disable the policy, which is the default.

Conda prefers the channel-provided ``indexed_timestamp`` and falls back to
``timestamp`` if ``indexed_timestamp`` is absent or zero. The fallback is a
builder-controlled build time, not a publication time. Accurate build timestamps
can still delay newly built malicious packages, but cannot enforce a reliable
full cooldown after publication. Records without a usable timestamp remain
eligible. See :ref:`installing-packages-with-an-upload-cutoff` for security
benefits, tradeoffs, and limitations.

**Example:**

.. code-block:: yaml

  exclude_newer: 7d

You can also set this with the ``CONDA_EXCLUDE_NEWER`` environment variable.

Channel-specific cutoffs can be set with ``exclude_newer`` entries in
:ref:`channel_settings <channel-settings>`, and per-package overrides can be set
with :ref:`exclude_newer_package <exclude-newer-package>`. Package-specific
overrides take precedence over channel-specific cutoffs, and channel-specific
cutoffs take precedence over the global ``exclude_newer`` value. Channel and
package-specific overrides are configured in ``.condarc`` only; the
``--exclude-newer`` command option sets a global cutoff for that command.

.. _exclude-newer-package:

``exclude_newer_package``: Exclude newer packages by package name
-----------------------------------------------------------------

.. versionadded:: 26.9.0

Override the ``exclude_newer`` policy for individual package names. Values may
use the same duration, timestamp, date, or seconds formats as
``exclude_newer``. Set a package value to ``false`` to exempt that package from
the policy.

**Example:**

.. code-block:: yaml

  exclude_newer_package:
    openssl: false
    numpy: 30d

This setting is a mapping, so it cannot be set with an environment variable.

.. _disallow-install:

``disallow``: Disallow installation of specific packages
--------------------------------------------------------

Disallow the installation of certain packages. The default is to
allow installation of all packages.

**Example:**

.. code-block:: yaml

  disallow:
    - anaconda

You can also set this with the ``CONDA_DISALLOW`` environment variable. Because
package specifications can contain commas, such as ``numpy>=1.20,<2``, entries
are separated with ``&`` instead::

  CONDA_DISALLOW='anaconda&numpy>=1.20,<2'

.. _add-anaconda-token:

``add_anaconda_token``: Add Anaconda.org token to automatically see private packages
------------------------------------------------------------------------------------

When the channel alias is Anaconda.org or an Anaconda Server GUI,
you can set the system configuration so that users automatically
see private packages. Anaconda.org was formerly known as
binstar.org. This uses the Anaconda command-line client, which
you can install with ``conda install anaconda-client``, to
automatically add the token to the channel URLs.

The default is ``True``.

**Example:**

.. code-block:: yaml

  add_anaconda_token: False

You can also set this with the ``CONDA_ADD_ANACONDA_TOKEN`` environment variable.

.. note::

   Even when set to ``True``, this setting is enabled only if
   the Anaconda command-line client is installed and you are
   logged in with the ``anaconda login`` command.

.. _specify-env-directories:

``envs_dirs``: Specify environment directories
----------------------------------------------

Specify directories in which environments are located. If this
key is set, the root prefix ``envs_dir`` is not used unless
explicitly included. This key also determines where the package
caches are located.

For each envs here, ``envs/pkgs`` is used as the pkgs cache,
except for the standard ``envs`` directory in the root
directory, for which the normal ``root_dir/pkgs`` is used.

**Example:**

.. code-block:: yaml

  envs_dirs:
    - ~/my-envs
    - /opt/anaconda/envs

The ``CONDA_ENVS_PATH`` environment variable overwrites the ``envs_dirs`` setting.
``CONDA_ENVS_DIRS`` is accepted as well. Directories are separated with the
path separator of your operating system:

* For macOS and Linux:
  ``CONDA_ENVS_PATH=~/my-envs:/opt/anaconda/envs``

* For Windows:
  ``set CONDA_ENVS_PATH=C:\Users\joe\envs;C:\Anaconda\envs``

.. _specify-pkg-directories:

``pkgs_dirs``: Specify package directories
------------------------------------------

Specify directories in which packages are located. If this
key is set, the root prefix ``pkgs_dirs`` is not used unless
explicitly included.

If the ``pkgs_dirs`` key is not set, then ``envs/pkgs`` is used
as the pkgs cache, except for the standard ``envs`` directory in the root
directory, for which the normal ``root_dir/pkgs`` is used.

**Example:**

.. code-block:: yaml

  pkgs_dirs:
    - /opt/anaconda/pkgs

The ``CONDA_PKGS_DIRS`` environment variable overwrites the
``pkgs_dirs`` setting. Unlike ``CONDA_ENVS_PATH``, multiple directories are
separated with commas on every operating system:

* For macOS and Linux:
  ``CONDA_PKGS_DIRS=/opt/anaconda/pkgs,/shared/pkgs``

* For Windows:
  ``set CONDA_PKGS_DIRS=C:\Anaconda\pkgs,D:\shared\pkgs``

.. _use-only-tar-bz2:

``use_only_tar_bz2``: Force conda to download only .tar.bz2 packages
--------------------------------------------------------------------

Conda 4.7 introduced a new ``.conda`` package file format.
``.conda`` is a more compact and faster alternative to ``.tar.bz2`` packages.
It's thus the preferred file format to use where available.

Nevertheless, it's possible to force conda to only download ``.tar.bz2`` packages
by setting the ``use_only_tar_bz2`` boolean to ``True``.

The default is ``False``.

**Example:**

.. code-block:: yaml

  use_only_tar_bz2: True

You can also set this with the ``CONDA_USE_ONLY_TAR_BZ2`` environment variable.

.. note::

   This is forced to ``True`` if conda-build is installed and older than 3.18.3,
   because older versions of conda break when conda feeds it the new file format.

.. _console:

``console``: Configure display type
---------------------------------------


.. versionadded:: 24.11.0
   the ``console`` setting is only available after this version.

The ``console`` setting allows you to modify the way output is rendered for conda commands.
This setting is primarily used as a way to select new reporter backends made available by plugins.

For example, a plugin may create a new reporter backend called "colors". As a user, you would
configure it in your ``.condarc`` file as shown below:

.. code-block:: yaml

   console: colors

or specify it on the command line with the ``--console`` option

.. code-block:: commandline

   conda info --console=colors

You can also set this with the ``CONDA_CONSOLE`` environment variable.

.. _override-virtual-packages:

``override_virtual_packages``: Set version or build variables for virtual packages
----------------------------------------------------------------------------------

.. note::
   You can also use ``virtual_packages`` for this setting.

The ``override_virtual_packages`` setting is a dictionary that allows you set
specific version or build overrides for virtual package installs.

Conda sets virtual package version and/or build numbers in three ways:

1. By passing an enviroment variable with the ``conda install`` command (highest priority)

   For example: ``CONDA_OVERRIDE_CUDA="12.0" conda install -c conda-forge tensorflow``

1. The ``override_virtual_packages`` dictionary in the ``.condarc`` file

1. The variables set up in the virtual package's code (lowest priority)

For more information on virtual packages, see :ref:`Managing virtual packages <manage-virtual>`.

Your ``override_virtual_packages`` dictionary could look like the following:

.. code-block:: yaml

    override_virtual_packages:
      cuda: "12.8"
      glbc: "2.17"
      osx: "11.0"
      archspec: "x86_64"

.. _repodata-use-shards:

``repodata_use_shards``: Disable sharded repodata
-------------------------------------------------

.. versionadded:: 26.5.0

Sharded repodata splits a channel's package metadata into multiple small files,
one per package name, which dramatically speeds up conda operations. This happens
because conda only fetches the metadata that a solve needs instead of the whole
``repodata.json`` file. This makes environment creation and updates noticeably
faster on channels that provide shards. See `CEP 16 <https://conda.org/learn/ceps/cep-0016>`_ for the
format and the :doc:`developer guide </dev-guide/deep-dives/sharded>`
for how conda uses it.

Sharded repodata is used by default whenever a channel provides it, and channels
without shards fall back to ``repodata.json`` on their own. There is usually
no reason to turn it off. However, if you need to, set ``repodata_use_shards``
to ``false`` to always fetch the full ``repodata.json``:

.. code-block:: yaml

  repodata_use_shards: false

For a single command, pass ``--no-repodata-use-shards`` to any command that
accepts channel options, such as ``conda create``, ``conda install``, or
``conda search``. The matching ``--repodata-use-shards`` option turns it back
on for that command.

Conda-build configuration
=========================

.. _specify-root-dir:

``root-dir``: Specify conda-build output root directory
-------------------------------------------------------

Build output root directory. You can also set this with the
``CONDA_BLD_PATH`` environment variable. The default is
``<CONDA_PREFIX>/conda-bld/``. If you do not have write
permissions to ``<CONDA_PREFIX>/conda-bld/``, the default is
``~/conda-bld/``.

**Example:**

.. code-block:: yaml

  conda-build:
      root-dir: ~/conda-builds
.. _specify-output-folder:

``output_folder``: Specify conda-build build folder (conda-build 3.16.3+)
-------------------------------------------------------------------------

Folder to dump output package to. Packages are moved here if build or test
succeeds. If unset, the output folder corresponds to the same directory as
``root-dir``: the root build directory.
.. code-block:: yaml

   conda-build:
       output_folder: conda-bld

.. _pkg_format:

``pkg_version``: Specify conda-build package version
----------------------------------------------------

Conda package version to create. Use ``2`` for ``.conda`` packages. If not set, conda-build defaults to ``.tar.bz2``.

.. code-block:: yaml

   conda-build:
      pkg_format: 2

.. _auto-upload:

``anaconda_upload``: Automatically upload conda-build packages to Anaconda.org
------------------------------------------------------------------------------

Automatically upload packages built with conda-build to
`Anaconda.org <http://anaconda.org>`_. The default is ``False``.

**Example:**

.. code-block:: yaml

  anaconda_upload: True

.. _anaconda-token:

``anaconda_token``: Token to be used for Anaconda.org uploads (conda-build 3.0+)
--------------------------------------------------------------------------------

Tokens are a means of authenticating with Anaconda.org without logging in.
You can pass your token to conda-build with this ``.condarc`` setting, or with a CLI
argument. This is unset by default. Setting it implicitly enables
``anaconda_upload``.

.. code-block:: yaml

   conda-build:
       anaconda_token: gobbledygook

.. _quiet:

``quiet``: Limit build output verbosity (conda-build 3.0+)
----------------------------------------------------------

Conda-build's output verbosity can be reduced with the ``quiet`` setting. For
more verbosity, use the CLI flag ``--debug``.

.. code-block:: yaml

   conda-build:
       quiet: true

.. _filename-hashing:

``filename_hashing``: Disable filename hashing (conda-build 3.0+)
-----------------------------------------------------------------

Conda-build 3 adds hashes to filenames to allow greater customization of
dependency versions. If you find this disruptive, you can disable the hashing
with the following config entry:

.. code-block:: yaml

   conda-build:
       filename_hashing: false

.. warning::

   Conda-build does not check when clobbering packages. If you
   utilize conda-build 3's build matrices with a build configuration that is not
   reflected in the build string, packages will be missing due to clobbering.

.. _no-verify:

``no_verify``: Disable recipe and package verification (conda-build 3.0+)
-------------------------------------------------------------------------

By default, conda-build enables optional recipe and package verification.
You can disable it:

.. code-block:: yaml

   conda-build:
       no_verify: true

.. _set-build-id:

``set_build_id``: Disable per-build folder creation (conda-build 3.0+)
----------------------------------------------------------------------

By default, conda-build creates a new folder for each build, named for the
package name plus a timestamp. This allows you to do multiple builds at once.
If you have issues with long paths, you may need to disable this behavior.
You should first try to change the build output root directory with the
``root-dir`` setting described above, but fall back to this as necessary:

.. code-block:: yaml

   conda-build:
       set_build_id: false

.. _skip-existing:

``skip_existing``: Skip building packages that already exist (conda-build 3.0+)
-------------------------------------------------------------------------------

By default, conda-build builds all recipes that you specify. You can instead
skip recipes that are already built. A recipe is skipped if and only if *all* of
its outputs are available on your currently configured channels.

.. code-block:: yaml

   conda-build:
       skip_existing: true

.. _include-recipe:

``include_recipe``: Omit recipe from package (conda-build 3.0+)
---------------------------------------------------------------

By default, conda-build includes the recipe that was used to build the package.
If this contains sensitive or proprietary information, you can omit the recipe.

.. code-block:: yaml

   conda-build:
       include_recipe: false

.. note::

   If you do not include the recipe, you cannot use conda-build to test
   the package after the build completes. This means that you cannot split your
   build and test steps across two distinct CLI commands (``conda build --notest
   recipe`` and ``conda build -t recipe``). If you need to omit the recipe and
   split your steps, your only option is to remove the recipe files from the
   tarball artifacts after your test step. Conda-build does not provide tools for
   doing that.

.. _disable-activation:

``activate``: Disable activation of environments during build/test (conda-build 3.0+)
-------------------------------------------------------------------------------------

By default, conda-build activates the build and test environments prior to
executing the build or test scripts. This adds necessary PATH entries, and also
runs any activate.d scripts you may have. If you disable activation, the PATH
will still be modified, but the activate.d scripts will not run. This is not
recommended, but some people prefer this.

.. code-block:: yaml

   conda-build:
       activate: false

.. _long-test-prefix:

``long_test_prefix``: Disable long prefix during test (conda-build 3.16.3+)
---------------------------------------------------------------------------

By default, conda-build uses a long prefix for the test prefix. If you have recipes
that fail in long prefixes but would still like to test them in short prefixes, you
can disable the long test prefix. This is not recommended.

.. code-block:: yaml

   conda-build:
       long_test_prefix: false

The default is ``true``.

.. _pypi-upload-settings:

``pypirc``: PyPI upload settings (conda-build 3.0+)
---------------------------------------------------

Unset by default. If you have wheel outputs in your recipe, conda-build will
try to upload them to the PyPI repository specified by the ``pypi_repository``
setting using credentials from this file path.

.. code-block:: yaml

   conda-build:
       pypirc: ~/.pypirc

.. _pypi-repository:

``pypi_repository``: PyPI repository to upload to (conda-build 3.0+)
--------------------------------------------------------------------

Unset by default. If you have wheel outputs in your recipe, conda-build will
try to upload them to this PyPI repository using credentials from the file
specified by the ``pypirc`` setting.

.. code-block:: yaml

   conda-build:
       pypi_repository: pypi

Expansion of environment variables
==================================

Conda expands environment variables in a subset of configuration settings.
These are:

- ``channel``
- ``channel_alias``
- ``channels``
- ``client_cert_key``
- ``client_cert``
- ``custom_channels``
- ``custom_multichannels``
- ``default_channels``
- ``envs_dirs``
- ``envs_path``
- ``migrated_custom_channels``
- ``pkgs_dirs``
- ``proxy_servers``
- ``verify_ssl``
- ``allowlist_channels``
- ``denylist_channels``

This allows you to store the credentials of a private repository in an
environment variable, like so:

.. code-block:: yaml

  channels:
    - https://${USERNAME}:${PASSWORD}@my.private.conda.channel
.. _threads:

Configuring number of threads
=============================

You can use your ``.condarc`` file or environment variables to
add configuration to control the number of threads. You may
want to do this to tweak conda to better utilize your system.
If you have a very fast SSD, you might increase the number
of threads to shorten the time it takes for conda to create
environments and install/remove packages.

``repodata_threads``
--------------------

* Default number of threads: None
* Threads used when downloading, parsing, and creating repodata
  structures from ``repodata.json`` files. Multiple downloads from
  different channels may occur simultaneously. This speeds up the
  time it takes to start solving.

``verify_threads``
------------------

* Default number of threads: 1
* Threads used when verifying the integrity of packages and files
  to be installed in your environment. Defaults to 1, as using
  multiple threads here can run into problems with slower hard
  drives.

``execute_threads``
-------------------

* Default number of threads: 1
* Threads used to unlink, remove, link, or copy files into your
  environment. Defaults to 1, as using multiple threads here can
  run into problems with slower hard drives.

``default_threads``
-------------------

* Default number of threads: None
* When set, this value is used for all of the above thread
  settings. With its default setting (None), it does not affect
  the other settings.

Setting any of the above can be done in ``.condarc`` or with
conda config:

At your terminal::

  conda config --set repodata_threads 2

In ``.condarc``::

  verify_threads: 4
