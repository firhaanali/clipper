from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '0001'
down_revision: Union[str, None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table('assets',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('type', sa.Enum('music', 'broll', 'sfx', 'lut', 'logo', name='assettype', native_enum=False, length=32), nullable=False),
    sa.Column('tags', sa.JSON(), nullable=False),
    sa.Column('license_ref', sa.String(length=300), nullable=True),
    sa.Column('path', sa.String(length=500), nullable=False),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_table('platform_accounts',
    sa.Column('platform', sa.Enum('youtube', 'instagram', 'shopee', name='platform', native_enum=False, length=32), nullable=False),
    sa.Column('account_id', sa.String(length=100), nullable=False),
    sa.Column('token_encrypted', sa.Text(), nullable=False),
    sa.Column('expires_at', sa.DateTime(timezone=True), nullable=True),
    sa.PrimaryKeyConstraint('platform')
    )
    op.create_table('products',
    sa.Column('sku', sa.String(length=64), nullable=False),
    sa.Column('name', sa.String(length=200), nullable=False),
    sa.Column('price', sa.Numeric(precision=12, scale=0), nullable=False),
    sa.Column('product_url', sa.String(length=500), nullable=True),
    sa.Column('synced_at', sa.DateTime(timezone=True), nullable=False),
    sa.PrimaryKeyConstraint('sku')
    )
    op.create_table('videos',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('drive_file_id', sa.String(length=100), nullable=False),
    sa.Column('checksum', sa.String(length=64), nullable=False),
    sa.Column('source_type', sa.Enum('final', 'raw', name='sourcetype', native_enum=False, length=32), nullable=False),
    sa.Column('sku', sa.String(length=64), nullable=True),
    sa.Column('file_name', sa.String(length=300), nullable=False),
    sa.Column('status', sa.Enum('discovered', 'analyzed', 'planned', 'rendered', 'qc_failed', 'awaiting_approval', 'approved', 'rejected', 'completed', 'closed', 'failed', name='videostatus', native_enum=False, length=32), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('checksum'),
    sa.UniqueConstraint('drive_file_id')
    )
    op.create_index(op.f('ix_videos_sku'), 'videos', ['sku'], unique=False)
    op.create_index(op.f('ix_videos_status'), 'videos', ['status'], unique=False)
    op.create_table('edit_plans',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('video_id', sa.Integer(), nullable=False),
    sa.Column('version', sa.Integer(), nullable=False),
    sa.Column('plan_json', sa.JSON(), nullable=False),
    sa.Column('llm_provider', sa.String(length=40), nullable=False),
    sa.Column('llm_model', sa.String(length=80), nullable=False),
    sa.Column('cost_usd', sa.Float(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.ForeignKeyConstraint(['video_id'], ['videos.id'], ),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('video_id', 'version', name='uq_plan_version')
    )
    op.create_index(op.f('ix_edit_plans_video_id'), 'edit_plans', ['video_id'], unique=False)
    op.create_table('job_events',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('video_id', sa.Integer(), nullable=False),
    sa.Column('step', sa.String(length=40), nullable=False),
    sa.Column('status', sa.String(length=32), nullable=False),
    sa.Column('message', sa.Text(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.ForeignKeyConstraint(['video_id'], ['videos.id'], ),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_job_events_video_id'), 'job_events', ['video_id'], unique=False)
    op.create_table('renders',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('video_id', sa.Integer(), nullable=False),
    sa.Column('platform', sa.Enum('youtube', 'instagram', 'shopee', name='platform', native_enum=False, length=32), nullable=False),
    sa.Column('plan_version', sa.Integer(), nullable=False),
    sa.Column('file_path', sa.String(length=500), nullable=False),
    sa.Column('duration_s', sa.Float(), nullable=True),
    sa.Column('qc_status', sa.Enum('pending', 'passed', 'failed', name='qcstatus', native_enum=False, length=32), nullable=False),
    sa.Column('qc_report', sa.JSON(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.ForeignKeyConstraint(['video_id'], ['videos.id'], ),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('video_id', 'platform', 'plan_version', name='uq_render_plan')
    )
    op.create_index(op.f('ix_renders_video_id'), 'renders', ['video_id'], unique=False)
    op.create_table('transcripts',
    sa.Column('video_id', sa.Integer(), nullable=False),
    sa.Column('language', sa.String(length=8), nullable=False),
    sa.Column('srt', sa.Text(), nullable=False),
    sa.Column('words_json', sa.JSON(), nullable=False),
    sa.ForeignKeyConstraint(['video_id'], ['videos.id'], ),
    sa.PrimaryKeyConstraint('video_id')
    )
    op.create_table('approvals',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('render_id', sa.Integer(), nullable=False),
    sa.Column('status', sa.Enum('approved', 'rejected', name='approvalstatus', native_enum=False, length=32), nullable=False),
    sa.Column('decided_by', sa.String(length=64), nullable=False),
    sa.Column('decided_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('note', sa.Text(), nullable=True),
    sa.ForeignKeyConstraint(['render_id'], ['renders.id'], ),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_approvals_render_id'), 'approvals', ['render_id'], unique=False)
    op.create_table('posts',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('video_id', sa.Integer(), nullable=False),
    sa.Column('render_id', sa.Integer(), nullable=False),
    sa.Column('platform', sa.Enum('youtube', 'instagram', 'shopee', name='platform', native_enum=False, length=32), nullable=False),
    sa.Column('external_id', sa.String(length=100), nullable=True),
    sa.Column('scheduled_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('published_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('status', sa.Enum('scheduled', 'published', 'failed', name='poststatus', native_enum=False, length=32), nullable=False),
    sa.Column('attempts', sa.Integer(), nullable=False),
    sa.Column('last_error', sa.Text(), nullable=True),
    sa.Column('ai_label', sa.Boolean(), nullable=False),
    sa.ForeignKeyConstraint(['render_id'], ['renders.id'], ),
    sa.ForeignKeyConstraint(['video_id'], ['videos.id'], ),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('video_id', 'platform', name='uq_post_video_platform')
    )
    op.create_index(op.f('ix_posts_scheduled_at'), 'posts', ['scheduled_at'], unique=False)
    op.create_index(op.f('ix_posts_status'), 'posts', ['status'], unique=False)
    op.create_index(op.f('ix_posts_video_id'), 'posts', ['video_id'], unique=False)


def downgrade() -> None:
    op.drop_index(op.f('ix_posts_video_id'), table_name='posts')
    op.drop_index(op.f('ix_posts_status'), table_name='posts')
    op.drop_index(op.f('ix_posts_scheduled_at'), table_name='posts')
    op.drop_table('posts')
    op.drop_index(op.f('ix_approvals_render_id'), table_name='approvals')
    op.drop_table('approvals')
    op.drop_table('transcripts')
    op.drop_index(op.f('ix_renders_video_id'), table_name='renders')
    op.drop_table('renders')
    op.drop_index(op.f('ix_job_events_video_id'), table_name='job_events')
    op.drop_table('job_events')
    op.drop_index(op.f('ix_edit_plans_video_id'), table_name='edit_plans')
    op.drop_table('edit_plans')
    op.drop_index(op.f('ix_videos_status'), table_name='videos')
    op.drop_index(op.f('ix_videos_sku'), table_name='videos')
    op.drop_table('videos')
    op.drop_table('products')
    op.drop_table('platform_accounts')
    op.drop_table('assets')
