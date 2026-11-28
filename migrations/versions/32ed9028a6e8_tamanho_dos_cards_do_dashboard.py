"""tamanho_dos_cards_do_dashboard

Revision ID: 32ed9028a6e8
Revises: ef89b828ee38
Create Date: 2026-11-28 20:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '32ed9028a6e8'
down_revision: Union[str, Sequence[str], None] = 'ef89b828ee38'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column('gabinetes', sa.Column('dashboard_cards_tamanho', sa.Text(), nullable=True))


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_column('gabinetes', 'dashboard_cards_tamanho')
