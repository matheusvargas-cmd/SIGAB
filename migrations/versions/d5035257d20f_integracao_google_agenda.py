"""integracao_google_agenda

Revision ID: d5035257d20f
Revises: 24aa726361b0
Create Date: 2026-11-28 15:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'd5035257d20f'
down_revision: Union[str, Sequence[str], None] = '24aa726361b0'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column('gabinetes', sa.Column('google_calendar_refresh_token', sa.Text(), nullable=True))
    op.add_column('gabinetes', sa.Column('google_calendar_email', sa.String(length=150), nullable=True))
    op.add_column('gabinetes', sa.Column('google_calendar_conectado_em', sa.DateTime(), nullable=True))
    op.add_column('gabinetes', sa.Column('google_calendar_conectado_por_id', sa.Integer(), nullable=True))
    op.create_foreign_key(
        'gabinetes_google_calendar_conectado_por_id_fkey',
        'gabinetes', 'usuarios',
        ['google_calendar_conectado_por_id'], ['id'],
    )
    op.add_column('agenda', sa.Column('google_calendar_event_id', sa.String(length=255), nullable=True))
    op.add_column('agenda', sa.Column('google_calendar_link', sa.String(length=512), nullable=True))


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_column('agenda', 'google_calendar_link')
    op.drop_column('agenda', 'google_calendar_event_id')
    op.drop_constraint(
        'gabinetes_google_calendar_conectado_por_id_fkey', 'gabinetes', type_='foreignkey'
    )
    op.drop_column('gabinetes', 'google_calendar_conectado_por_id')
    op.drop_column('gabinetes', 'google_calendar_conectado_em')
    op.drop_column('gabinetes', 'google_calendar_email')
    op.drop_column('gabinetes', 'google_calendar_refresh_token')
