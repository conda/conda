=======================
Environment List Fields
=======================

The ``conda_envs_list_fields`` plugin hook registers extra fields for the
environment list. A field's ``action`` receives the environment prefix and the
row collected so far, and returns the value for that environment.

Conda registers one built-in field, ``size``. Fields are opt-in: they are only
computed when requested.

Example
=======

.. code-block:: python

   from pathlib import Path

   from conda import plugins


   def has_pins(prefix: str, row: dict) -> bool:
       return Path(prefix, "conda-meta", "pinned").is_file()


   @plugins.hookimpl
   def conda_envs_list_fields():
       yield plugins.types.CondaEnvsListField(name="pinned", action=has_pins)

Each field gets a matching command line flag, and ``--all`` includes every field:

.. code-block:: bash

   conda env list --pinned
   conda info --envs --pinned
   conda env list --all

If an ``action`` raises an exception, conda logs it at DEBUG level and leaves the
value empty (``null`` in ``--json`` output).

API Reference
=============

.. autoapiclass:: conda.plugins.types.CondaEnvsListField
   :members:
   :undoc-members:

.. autoapifunction:: conda.plugins.hookspec.CondaSpecs.conda_envs_list_fields
