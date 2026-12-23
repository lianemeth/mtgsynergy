"""PostgreSQL storage for parsed and lowered cards.

Architecture, from the outside in:

    importer.Importer     brings the database up to date with a Forge clone (write side)
    models.Snapshot       one import; answers every query about it (read side)
    models.*Record        one mapped class per table; each converts itself to and from the
                          domain objects in `forge` and `lowering`
    filters.CardFilter    translates Forge card filters into SQL conditions
    forge_clone.ForgeClone  lists, hashes and parses the scripts of a Forge git clone
    database.Database     engine, sessions and schema migrations

The domain modules (`forge`, `lowering`, `engine`) know nothing about the database. Records exist
only at the boundary: callers get plain `LoweredCard` and `Dataset` objects back.
"""
