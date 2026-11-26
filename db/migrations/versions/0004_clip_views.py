from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '0004'
down_revision: Union[str, None] = '0003'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'clip_views',
        sa.Column('video_id', sa.Integer(), sa.ForeignKey('videos.id'), primary_key=True),
        sa.Column('platform', sa.String(length=32), primary_key=True),
        sa.Column('views', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    op.drop_table('clip_views')
