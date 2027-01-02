==========
Formatters
==========

The ``conda_formatters`` plugin hook registers named functions that convert raw
values to strings for display. Conda provides these formatters:

- ``human_bytes``: a byte count as a human-readable size
- ``utc``: an ISO 8601 string or epoch seconds as a UTC timestamp
- ``local``: an ISO 8601 string or epoch seconds in the local time zone
- ``mapping``: the string a value maps to in a given dictionary

Example
=======

.. code-block:: python

   from conda import plugins


   @plugins.hookimpl
   def conda_formatters():
       yield plugins.types.CondaFormatter(
           name="upper",
           formatter=lambda value: str(value).upper(),
       )

API Reference
=============

.. autoapiclass:: conda.plugins.types.CondaFormatter
   :members:
   :undoc-members:

.. autoapifunction:: conda.plugins.hookspec.CondaSpecs.conda_formatters
