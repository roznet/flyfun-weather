"""3D atmosphere snapshot (#1071, P1 of the 3D Synoptic view #1070).

One compact binary file per ECMWF step (``fHHH.a3d``), built on the compute
node in the Hewson loop, shipped through an inbox, served by
``/api/atmos3d/*``. Everything the scene draws is derived here, on the server.

Modules: ``frame`` (lattices, levels, steps), ``fields`` (GRIB read),
``heights`` (model orography, AGL→MSL), ``rates`` (de-accumulation),
``clouds`` (phase, icing proxy), ``centres`` (H/L), ``convection`` (towers),
``fronts`` (Hewson lines, level links, symbols), ``wide_msl`` (wide pressure
frame), ``encode`` (file format), ``build`` (one run), ``inbox`` (ingest).
Design: ``designs/atmos3d.md``.
"""
