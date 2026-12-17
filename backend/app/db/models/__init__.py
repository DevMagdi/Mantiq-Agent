from app.db.models.contracts import CONTRACT_MODELS
from app.db.models.entities import *  # noqa: F403
from app.db.models.entities import ALL_MODELS as _ENTITY_MODELS

# Contracts live in their own module (migration 0040) because they are a separate aggregate with
# their own lifecycle; they are registered here so `Base.metadata` carries them and `alembic check`
# compares the migration against them.
ALL_MODELS = [*_ENTITY_MODELS, *CONTRACT_MODELS]

__all__ = ["ALL_MODELS"]
