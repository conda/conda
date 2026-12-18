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

Working with environments
=========================

Create an environment named ``myproject`` with Python and NumPy:

.. code-block:: shell

   conda create --name myproject python numpy

Conda installs the requested packages and their dependencies into the new
environment. To use it, activate it:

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

An ``environment.yaml`` file describes an environment's name, channels, and
dependencies. You can share the file with someone who needs a similar setup,
or keep it with a project so that you can recreate the environment later.
For example:

.. code-block:: yaml

   name: myproject
   channels:
     - conda-forge
   dependencies:
     - python
     - numpy

Create an environment from the file with:

.. code-block:: shell

   conda create --file environment.yaml

The packages available and selected may differ across platforms. See
:doc:`../tasks/manage-environments` for more about creating, sharing, and
managing environments.

How do conda environments differ from Python virtual environments?
==================================================================

Both conda environments and Python virtual environments created with
``venv`` help keep project dependencies separate. A ``venv`` uses an existing
Python installation and provides a place to install Python packages, commonly
with pip.

Conda can install Python itself into an environment, along with Python
packages and other software such as R, command-line tools, and libraries. A
conda environment does not need to contain Python. Conda manages packages from
conda channels, and pip can also be used to install Python packages in a conda
environment. See :doc:`../tasks/manage-environments` for guidance on using
pip in an environment.
