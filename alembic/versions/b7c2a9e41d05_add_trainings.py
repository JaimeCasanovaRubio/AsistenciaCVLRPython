"""add manual chunks and training exercises

Revision ID: b7c2a9e41d05
Revises: 8e4d5efb6a1f
Create Date: 2026-11-26 00:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from pgvector.sqlalchemy import Vector

# revision identifiers, used by Alembic.
revision: str = 'b7c2a9e41d05'
down_revision: Union[str, Sequence[str], None] = '8e4d5efb6a1f'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Tablas nuevas para el módulo de entrenos (no toca las existentes)."""
    op.create_table(
        'manual_chunks',
        sa.Column('id', sa.String(36), primary_key=True),
        sa.Column('source', sa.String(255), nullable=False),
        sa.Column('position', sa.Integer(), nullable=False),
        sa.Column('page', sa.Integer(), nullable=True),
        sa.Column('content', sa.Text(), nullable=False),
        sa.Column('embedding', Vector(3072), nullable=True),
        sa.Column('created_at', sa.DateTime(), nullable=False),
    )
    op.create_index('ix_manual_chunks_source', 'manual_chunks', ['source'])

    op.create_table(
        'training_exercises',
        sa.Column('id', sa.String(36), primary_key=True),
        sa.Column('title', sa.String(200), nullable=False),
        sa.Column('objective', sa.String(500), nullable=True),
        sa.Column('duration_min', sa.Integer(), nullable=True),
        sa.Column('material', sa.String(500), nullable=True),
        sa.Column('description', sa.Text(), nullable=False),
        sa.Column('source', sa.String(20), nullable=False, server_default='foto'),
        sa.Column('created_by', sa.String(36), sa.ForeignKey('users.id', ondelete='SET NULL'), nullable=True),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('embedding', Vector(3072), nullable=True),
    )


def downgrade() -> None:
    op.drop_table('training_exercises')
    op.drop_index('ix_manual_chunks_source', table_name='manual_chunks')
    op.drop_table('manual_chunks')
