Migrating to 0.5.0
==================

From 0.5.0 a cruise config says how to process a cruise, and a paths file says where its data
are (see :ref:`paths_file`).  Data paths written in a config's ``data:`` block, and
``output.dir``, are still read, with a ``DeprecationWarning`` each, and are no longer read from
0.7.0.

What moved
----------

.. list-table::
   :header-rows: 1
   :widths: 50 50

   * - Config key (deprecated)
     - Paths-file key
   * - ``data.hex_dir``
     - ``hex_dir``
   * - ``data.cnv_dir``
     - ``cnv_dir``
   * - ``data.ladcp_dir``
     - ``ladcp_dir``
   * - ``data.ctd_root``
     - ``proc_dir``
   * - ``data.nc_dir``
     - ``proc_dir``
   * - ``data.ladcp_root``
     - ``ladcp_proc_dir``
   * - ``data.ladcp_nc``
     - ``ladcp_proc_dir``
   * - ``output.dir``
     - ``report_dir``
   * - ``data.gebco_nc``
     - ``bathy_path``
   * - ``data.ship_track``
     - ``ship_track_path``
   * - ``data.profiles_nc``
     - ``profiles_path``
   * - ``data.ladcp_profiles_nc``
     - ``ladcp_profiles_path``

``data.groupings_yaml`` and ``cruise_info.institutions_file`` stay in the config: they are
configuration, not data.

How to move a config
--------------------

``ctdcast paths`` prints the paths file a config's paths become, and the keys to delete::

    ctdcast paths msm142.yaml -o msm142.paths.yaml

Saved beside the config as ``<config stem>.paths.yaml``, it is read without ``--paths``.  The
values are copied as written, and a relative path in either file is relative to that file's
folder, so the paths name the same folders.  Then delete the listed keys from the config: a key
given in both files is an error.  For a paths file shared with other tools, ``--block`` prints
the entries under ``ctdcast:``.

Do I need to reprocess?
-----------------------

No.  Only where the paths are written changes; the outputs are the same.
