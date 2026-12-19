"""Select shared PostgreSQL or durable SQLite institutional continuity."""
from __future__ import annotations
import os
from typing import Mapping,Any
from institutional_continuity import InstitutionalContinuity

def create_institutional_continuity(environ:Mapping[str,str]|None=None)->Any:
    env=os.environ if environ is None else environ
    backend=str(env.get("GEOLINK_CONTINUITY_BACKEND","auto")).strip().lower()
    url=str(env.get("GEOLINK_DATABASE_URL","")).strip()
    if backend not in {"auto","sqlite","postgresql"}:raise ValueError("GEOLINK_CONTINUITY_BACKEND must be auto, sqlite, or postgresql")
    use_pg=backend=="postgresql" or (backend=="auto" and url.startswith(("postgresql://","postgresql+","postgres://")))
    if use_pg:
        if not url.startswith(("postgresql://","postgresql+psycopg://","postgres://")):
            raise RuntimeError("PostgreSQL continuity requires GEOLINK_DATABASE_URL")
        from postgres_institutional_continuity import PostgreSQLInstitutionalContinuity
        return PostgreSQLInstitutionalContinuity(url)
    path=str(env.get("GEOLINK_CONTINUITY_DB","state/institutional_continuity.sqlite3")).strip()
    if not path or path==":memory:":raise ValueError("GEOLINK_CONTINUITY_DB must be a durable file path")
    return InstitutionalContinuity(path)
