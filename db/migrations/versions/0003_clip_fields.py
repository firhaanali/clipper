from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '0003'
down_revision: Union[str, None] = '0002'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('videos', sa.Column('campaign', sa.String(length=64), nullable=True))
    op.add_column('videos', sa.Column('parent_id', sa.Integer(), sa.ForeignKey('videos.id'), nullable=True))
    op.add_column('videos', sa.Column('clip_start', sa.Float(), nullable=True))
    op.add_column('videos', sa.Column('clip_end', sa.Float(), nullable=True))
    op.add_column('videos', sa.Column('clip_score', sa.Float(), nullable=True))
    op.add_column('videos', sa.Column('clip_reason', sa.Text(), nullable=True))
    op.create_index('ix_videos_campaign', 'videos', ['campaign'])
    op.create_index('ix_videos_parent_id', 'videos', ['parent_id'])


def downgrade() -> None:
    op.drop_index('ix_videos_parent_id', table_name='videos')
    op.drop_index('ix_videos_campaign', table_name='videos')
    for col in ('clip_reason', 'clip_score', 'clip_end', 'clip_start', 'parent_id', 'campaign'):
        op.drop_column('videos', col)
