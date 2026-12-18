API reference
=============

Client
------

.. automodule:: istat.client

.. autoclass:: istat.Istat
   :members:
   :undoc-members:
   :show-inheritance:
   :exclude-members: distribution, project_url, default_base_url,
      default_timeout, rate_limit, default_rate, throttle_key, retry_policy,
      logger, error_class, key_env, key_params, key_header, key_required,
      missing_key_message, response_encoding, default_cache_ttl,
      force_user_agent, announce_each_attempt, default_connect_timeout

.. class:: istat.Availability

   What a dataflow holds: ``flow``, ``updated`` (the last update, UTC),
   ``observations``, ``series``, ``start`` and ``end`` (the first and last
   period) and ``codes`` (each dimension's codes with data). It is
   :class:`wrapkit.sdmx.Availability`.

Keys and periods
----------------

.. automodule:: istat.parsing

.. function:: istat.build_key(dimensions, values)

   Build a series key from dimension values, in the data structure's order
   (:func:`wrapkit.sdmx.build_key`). Dimension ids match ignoring case; a
   dimension left out, or given ``None``, is a wildcard.

.. function:: istat.parse_period(label)

   Turn a period label (``2026``, ``2026-Q3``, ``2026-10``, ``2026-10-31``)
   into the first day of the period (:func:`wrapkit.sdmx.parse_period`).

.. data:: istat.KeySpec

   What a ``key`` argument accepts: a key string such as
   ``M.IT.UNEM_R.Y.1+2.Y15-74.`` (an empty part is a wildcard, ``+`` joins
   alternatives), a mapping of dimension ids to a code, a ``+``-joined
   string, a list of codes or ``None`` (wildcard), or ``None`` for every
   series of the dataflow.

Errors
------

.. automodule:: istat.exceptions

.. autoclass:: istat.IstatError

.. autoclass:: istat.BotChallengeError

Constants
---------

.. data:: istat.BASE_URL

   Root of the Istat SDMX REST web service,
   ``https://esploradati.istat.it/SDMXWS/rest``.

.. data:: istat.AGENCY

   ``IT1``, the agency of every IstatData dataflow; a bare dataflow id
   belongs to it.

.. data:: istat.RATE_LIMIT

   The request limit every client keeps to: 4 requests a minute (one every
   15 s), under Istat's 5 queries a minute per address, counted over every
   request. A client built with a faster ``requests_per_second`` raises
   ``istat.RateLimitError``.

Reshaping and incremental updates
---------------------------------

.. automodule:: istat.frames

.. automodule:: istat.incremental

Command line
------------

.. automodule:: istat.cli

.. autofunction:: istat.cli.cli

.. autofunction:: istat.main
