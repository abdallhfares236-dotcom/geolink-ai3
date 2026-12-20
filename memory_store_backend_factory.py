"""Select shared PostgreSQL or durable SQLite GeoLink project memory."""
from __future__ import annotations
import os
from typing import Mapping,Any
from memory_store import GeoLinkMemoryStore
from github_self_evolver import GitHubSelfEvolver

def create_memory_store(environ:Mapping[str,str]|None=None,*,evolver:GitHubSelfEvolver|None=None)->Any:
    env=os.environ if environ is None else environ
    backend=str(env.get("GEOLINK_MEMORY_BACKEND","auto")).strip().lower()
    url=str(env.get("GEOLINK_DATABASE_URL","")).strip()
    if backend not in {"auto","sqlite","postgresql"}:raise ValueError("GEOLINK_MEMORY_BACKEND must be auto, sqlite, or postgresql")
    use_pg=backend=="postgresql" or (backend=="auto" and url.startswith(("postgresql://","postgresql+","postgres://")))
    if use_pg:
        if not url.startswith(("postgresql://","postgresql+psycopg://","postgres://")):
            raise RuntimeError("PostgreSQL memory store requires GEOLINK_DATABASE_URL")
        from postgres_memory_store import PostgreSQLGeoLinkMemoryStore
        return PostgreSQLGeoLinkMemoryStore(url,evolver=evolver)
    path=str(env.get("GEOLINK_MEMORY_DB","data/platform_memory.sqlite3")).strip()
    if not path or path==":memory:":raise ValueError("GEOLINK_MEMORY_DB must be a durable file path")
    return GeoLinkMemoryStore(evolver=evolver,database_path=path)
