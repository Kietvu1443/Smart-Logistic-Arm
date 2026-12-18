from alembic import context
from sqlalchemy import create_engine, pool

from app.config import database_url
from app.models import Base


url = database_url(test=context.get_x_argument(as_dictionary=True).get("test") == "1", migrate=True)
if context.is_offline_mode():
    context.configure(url=url, target_metadata=Base.metadata, literal_binds=True)
    with context.begin_transaction():
        context.run_migrations()
else:
    engine = create_engine(url, poolclass=pool.NullPool)
    with engine.connect() as connection:
        context.configure(connection=connection, target_metadata=Base.metadata)
        with context.begin_transaction():
            context.run_migrations()
