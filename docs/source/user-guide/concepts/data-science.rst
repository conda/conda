=========================
Conda for data scientists
=========================

Conda manages packages and environments for data science workflows. It can
install tools and their dependencies together, and it helps keep the software
used by different projects separate.

Conda’s benefits include:

* Providing prebuilt packages, so you can install many scientific tools
  without compiling them yourself. For example, an analysis environment can
  include Python, NumPy, pandas, and JupyterLab.
* Managing packages and dependencies across languages. A research workflow
  can use R, Python, command-line tools, and the libraries they need in the
  same environment.
* Keeping projects separate. You can maintain an existing analysis with its
  required package versions while trying newer versions in another
  environment.
* Helping collaborators set up similar environments on Windows, macOS, and
  Linux using a shared environment file. Package availability and resolved
  versions can vary by platform, so a shared file alone does not guarantee
  identical results.
* Allowing the use of other package management tools, such as pip, inside
  conda environments when a Python package is unavailable from your conda
  channels.
* Providing packages that use optimized libraries or support hardware
  acceleration. Available builds and hardware requirements depend on the
  package and platform.

For example, a team can create an environment for a notebook-based analysis,
keep its environment file with the project, and use that file to set up
the software on another computer. Later, the team can create a separate
environment to test an updated version of a library before changing the
original analysis.

Getting started
===============

Create and activate an environment for a Python analysis:

.. code-block:: shell

   conda create --name analysis python numpy pandas jupyterlab
   conda activate analysis

You can then start JupyterLab with ``jupyter lab`` and use the installed
packages in your notebooks. To share the packages you explicitly requested,
export an environment file:

.. code-block:: shell

   conda export --from-history --file environment.yaml

Someone else can create an environment from the file:

.. code-block:: shell

   conda create --file environment.yaml

The export records requested packages rather than every resolved dependency,
so the other computer may get newer versions. For an analysis you need to
reproduce exactly, keep :ref:`a lockfile <multi-platform-lockfiles>` with the
project as well. For other ways to share an environment, see
:doc:`../tasks/manage-environments`. For guidance on choosing
package sources, see :doc:`channels`.
