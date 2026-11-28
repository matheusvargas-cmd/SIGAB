"""mensagens_whatsapp_personalizadas

Revision ID: ef89b828ee38
Revises: d5035257d20f
Create Date: 2026-11-28 18:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'ef89b828ee38'
down_revision: Union[str, Sequence[str], None] = 'd5035257d20f'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column('gabinetes', sa.Column('mensagem_whatsapp_aniversario', sa.Text(), nullable=True))
    op.add_column('gabinetes', sa.Column('mensagem_whatsapp_demanda', sa.Text(), nullable=True))


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_column('gabinetes', 'mensagem_whatsapp_demanda')
    op.drop_column('gabinetes', 'mensagem_whatsapp_aniversario')
