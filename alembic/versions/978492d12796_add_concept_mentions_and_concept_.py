"""add concept_mentions and concept_cooccurrence for track 0

Revision ID: 978492d12796
Revises: 4b36ddadb494
Create Date: 2026-07-30 19:21:11.822221

NOTE — autogenerate output was edited by hand before committing.

Alembic additionally emitted `op.drop_table('paper_embeddings')` plus a drop of its
ivfflat index, because `paper_embeddings` is managed by raw SQL migrations and has no
SQLAlchemy model to diff against. Executing that would have destroyed the live
embedding rows. Both statements were removed from `upgrade()`, and the corresponding
`create_table` (which autogenerate rendered with `sa.NullType()` for the vector column,
and so could not have restored it correctly anyway) was removed from `downgrade()`.

Do not re-run `--autogenerate` and blindly accept its output while `paper_embeddings`
lacks a model.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision: str = '978492d12796'
down_revision: Union[str, Sequence[str], None] = '4b36ddadb494'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        'concept_cooccurrence',
        sa.Column('concept_a', sa.Text(), nullable=False),
        sa.Column('concept_b', sa.Text(), nullable=False),
        sa.Column('weight', sa.Integer(), nullable=False),
        sa.Column('computed_at', sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint('concept_a', 'concept_b'),
    )
    op.create_index(
        'ix_concept_cooccurrence_concept_a', 'concept_cooccurrence', ['concept_a'],
        unique=False,
    )
    op.create_index(
        'ix_concept_cooccurrence_weight', 'concept_cooccurrence', ['weight'],
        unique=False,
    )
    op.create_table(
        'concept_mentions',
        sa.Column('id', sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column('arxiv_id', sa.String(length=64), nullable=False),
        sa.Column('concept_raw', sa.Text(), nullable=False),
        sa.Column('concept_key', sa.Text(), nullable=False),
        sa.Column('published_at', sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint(
            'arxiv_id', 'concept_key', name='uq_concept_mentions_paper_concept'
        ),
    )
    op.create_index(
        'ix_concept_mentions_concept_key', 'concept_mentions', ['concept_key'],
        unique=False,
    )
    op.create_index(
        'ix_concept_mentions_key_published', 'concept_mentions',
        ['concept_key', 'published_at'], unique=False,
    )
    op.create_index(
        'ix_concept_mentions_published_at', 'concept_mentions', ['published_at'],
        unique=False,
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index('ix_concept_mentions_published_at', table_name='concept_mentions')
    op.drop_index('ix_concept_mentions_key_published', table_name='concept_mentions')
    op.drop_index('ix_concept_mentions_concept_key', table_name='concept_mentions')
    op.drop_table('concept_mentions')
    op.drop_index('ix_concept_cooccurrence_weight', table_name='concept_cooccurrence')
    op.drop_index('ix_concept_cooccurrence_concept_a', table_name='concept_cooccurrence')
    op.drop_table('concept_cooccurrence')
