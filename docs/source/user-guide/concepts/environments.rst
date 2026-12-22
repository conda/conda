.. _concepts-conda-environments:

============
Environments
============

A conda environment is a directory containing a collection of packages and
their dependencies. Dependencies are the other packages a program needs to
run. Each environment has its own installed packages, so you can change the
packages in one environment without changing those in another.

For example, you might use one environment for a data analysis project and
another for a different project that requires a different version of Python
or NumPy. You can also create an environment to try a new tool or test your
project with another dependency version, then remove it when you are done.

Conda creates a ``base`` environment when it is installed. Creating separate
environments for your projects helps keep their dependencies organized.

Where environments live
=======================

Conda environments are directories that contain the packages installed for
each environment. Their contents depend on the packages and operating system,
but can include directories for executables, libraries, and shared files.
By default, named environments are stored in an ``envs`` directory, although
you can configure other locations or create an environment at a specific path.

Conda also keeps a package cache, commonly in a ``pkgs`` directory. It stores
downloaded and extracted packages that conda can use when creating or updating
environments. See :doc:`../tasks/manage-pkgs` for more about the package cache.

Working with environments
=========================

Create an environment named ``myproject`` with Python and NumPy:

.. code-block:: shell

   conda create --name myproject python numpy

Conda shows the packages it plans to install and asks you to confirm. Type
``y`` to proceed. To use the new environment, activate it:

.. code-block:: shell

   conda activate myproject

While the environment is active, commands such as ``python`` use the packages
installed in that environment. You can install more packages with
``conda install``. To leave the environment, run ``conda deactivate``.

To see your environments, run:

.. code-block:: shell

   conda env list

To remove an environment and its installed packages, deactivate it first and
then run:

.. code-block:: shell

   conda remove --name myproject --all

Sharing environments
====================

There are two kinds of files for sharing an environment:

- An environment file, such as ``environment.yml``, lists the packages you
  asked for. Conda solves it again each time you use it, so it adapts to
  other platforms, but package versions can change over time.
- A lockfile records the exact packages of a solved environment, for one or
  more platforms. Conda installs them without solving again, so keeping a
  lockfile with your project lets anyone recreate the same environment later.
  See :ref:`multi-platform-lockfiles`.

An ``environment.yml`` file describes an environment's name, channels, and
dependencies. For example:

.. code-block:: yaml

   name: myproject
   channels:
     - conda-forge
   dependencies:
     - python
     - numpy

Create an environment from the file with:

.. code-block:: shell

   conda create --file environment.yml

The packages available and selected may differ across platforms. See
:doc:`../tasks/manage-environments` for more about creating, sharing, and
managing environments.

How do conda environments differ from Python virtual environments?
==================================================================

Both conda environments and Python virtual environments created with
``venv`` help keep project dependencies separate. A ``venv`` uses an existing
Python installation and provides a place to install Python packages, commonly
with pip.

Conda can install Python itself into an environment, along with Python packages
and other software. A conda environment does not need to contain Python.

.. list-table::
   :widths: 25 37 38
   :header-rows: 1

   * -
     - Python virtual environment
     - Conda environment
   * - **Python**
     - Uses an existing Python installation.
     - Can install a chosen Python version as a package.
   * - **Packages**
     - Commonly uses pip to install Python packages.
     - Uses conda to install packages from channels.
   * - **Other software**
     - Wheels may bundle external libraries. Other dependencies may need to be
       installed separately, for example with an operating system package manager.
     - Can manage libraries, command-line tools, and other languages such as R.

Conda can also install supported pure Python wheels from PyPI through the
``conda-pypi`` channel. See :doc:`../tasks/install-packages-from-pypi` for
requirements and setup.

Workflow considerations
=======================

When deciding how to organize your environments, consider these questions:

- Will an environment be shared across multiple projects, or used for one?
- Should it live alongside your project or in a separate location?
- Does your project need libraries or tools beyond Python packages?
- Do you need to share an environment definition with others?
