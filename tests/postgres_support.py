"""Integration tests must never create schemas inside the running app database."""
import os
from dotenv import dotenv_values
from sqlalchemy.engine import make_url


def resolve_postgres_dsn(repository_root):
    file_values=dotenv_values(repository_root/'.env')
    live=os.getenv('HARNESS_POSTGRES_DSN') or file_values.get('HARNESS_POSTGRES_DSN')
    selected=os.getenv('HARNESS_TEST_POSTGRES_DSN') or file_values.get('HARNESS_TEST_POSTGRES_DSN')
    if not selected:
        if not live:raise ValueError('Configure HARNESS_TEST_POSTGRES_DSN for database integration tests')
        url=make_url(live)
        if not url.database:raise ValueError('Service database name is required to derive a separate test database')
        selected=url.set(database=url.database+'_test').render_as_string(hide_password=False)
    target=make_url(selected)
    if not target.database:raise ValueError('Test database must have an explicit database name')
    if live:
        service=make_url(live)
        identity=lambda url:(url.host or 'localhost',url.port or 5432,url.database)
        if identity(target)==identity(service):raise ValueError('Integration tests cannot use the live service database')
    return str(selected)


def require_postgres_dsn(repository_root):
    """Skip only an unconfigured integration fixture, never an unsafe target."""
    import pytest
    values = dotenv_values(repository_root / '.env')
    if not any(os.getenv(name) or values.get(name)
               for name in ('HARNESS_POSTGRES_DSN', 'HARNESS_TEST_POSTGRES_DSN')):
        pytest.skip('Set HARNESS_TEST_POSTGRES_DSN to enable PostgreSQL integration tests')
    return resolve_postgres_dsn(repository_root)
