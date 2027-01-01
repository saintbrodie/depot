import React from 'react';
import { Check, Copy, Film, FolderMinus, Heart, Pause, Play, Volume2 } from 'lucide-react';
import { Link } from 'react-router-dom';
import { formatBytes, formatFormatLabel, STREAMABLE_AUDIO_FORMATS } from '../api';
import { assetPagePath } from '../assetLinks';
import { AssetSummary } from '../types';

interface Props {
  asset: AssetSummary;
  selected?: boolean;
  showSelect?: boolean;
  backdrop?: 'dark' | 'mid' | 'checker';
  isPlayingAudio?: boolean;
  onToggleAudio?: (asset: AssetSummary) => void;
  onToggleSelect?: (id: string, shiftKey?: boolean) => void;
  onToggleFavorite?: (id: string) => void;
  onCopyPath?: (path: string) => void;
  onRemoveFromCollection?: (id: string) => void;
}

export const AssetCard: React.FC<Props> = ({
  asset,
  selected = false,
  showSelect = true,
  backdrop = 'dark',
  isPlayingAudio = false,
  onToggleAudio,
  onToggleSelect,
  onToggleFavorite,
  onCopyPath,
  onRemoveFromCollection,
}) => {
  const glowColor = asset.category?.color ? `${asset.category.color}30` : 'rgba(56,189,248,0.18)';
  const fmtLower = (asset.package_format || '').toLowerCase();
  const isVector = fmtLower === 'svg';
  const isStreamableAudio = STREAMABLE_AUDIO_FORMATS.has(fmtLower) && asset.availability_status === 'available';

  const favorite = asset.photo_group?.is_favorite ?? asset.is_favorite;
  return (
    <article className={`asset-card ${selected ? 'selected' : ''}`}>
      <div className={`asset-thumb thumb-bg-${backdrop} ${isVector ? 'is-vector' : ''}`}>
        <Link to={assetPagePath(asset)} style={{ width: '100%', height: '100%', display: 'block' }}>
          {asset.primary_preview_url ? (
            <img src={asset.primary_preview_url} alt={asset.title} loading="lazy" />
          ) : (
            <div className="asset-thumb-fallback" style={{ ['--tile-glow' as string]: glowColor }}>
              {isStreamableAudio && (
                <Volume2 size={24} style={{ color: asset.category?.color || 'var(--accent)', zIndex: 1 }} />
              )}
              <span
                className="fallback-cat"
                style={{ color: asset.category?.color || 'var(--text-muted)' }}
              >
                {asset.category?.name || 'Uncategorized'}
              </span>
              <span
                style={{
                  fontWeight: 600,
                  fontSize: 13,
                  color: 'var(--text-primary)',
                  zIndex: 1,
                  display: '-webkit-box',
                  WebkitLineClamp: 2,
                  WebkitBoxOrient: 'vertical',
                  overflow: 'hidden',
                }}
              >
                {asset.title}
              </span>
            </div>
          )}
        </Link>

        {isStreamableAudio && asset.audio_preview_url && onToggleAudio && (
          <button
            type="button"
            className={`audio-play-btn ${isPlayingAudio ? 'playing' : ''}`}
            title={isPlayingAudio ? `Pause ${asset.title}` : `Play ${asset.title}`}
            aria-label={isPlayingAudio ? `Pause ${asset.title}` : `Play ${asset.title}`}
            aria-pressed={isPlayingAudio}
            onClick={(e) => {
              e.preventDefault();
              e.stopPropagation();
              onToggleAudio(asset);
            }}
          >
            {isPlayingAudio ? <Pause size={15} fill="currentColor" /> : <Play size={15} fill="currentColor" style={{ marginLeft: 2 }} />}
          </button>
        )}

        <div className="asset-overlay-top">
          {showSelect && onToggleSelect ? (
            <button
              type="button"
              className="card-select-btn"
              title={selected ? 'Deselect' : 'Select (Shift+Click for range)'}
              aria-label={selected ? `Deselect ${asset.title}` : `Select ${asset.title}`}
              aria-pressed={selected}
              onClick={(e) => {
                e.preventDefault();
                onToggleSelect(asset.id, e.shiftKey);
              }}
              style={selected ? { background: 'var(--accent)', color: '#0b0d11', borderColor: 'var(--accent)' } : undefined}
            >
              {selected ? <Check size={14} strokeWidth={3} /> : null}
            </button>
          ) : (
            <span />
          )}

          <div style={{ display: 'flex', gap: 5 }}>
            {onRemoveFromCollection && (
              <button
                type="button"
                className="card-action-btn"
                title="Remove from collection"
                aria-label={`Remove ${asset.title} from collection`}
                onClick={(e) => {
                  e.preventDefault();
                  onRemoveFromCollection(asset.id);
                }}
              >
                <FolderMinus size={14} />
              </button>
            )}
            {onCopyPath && asset.display_path && (
              <button
                type="button"
                className="card-action-btn"
                title="Copy network path"
                aria-label={`Copy network path for ${asset.title}`}
                onClick={(e) => {
                  e.preventDefault();
                  onCopyPath(asset.display_path);
                }}
              >
                <Copy size={14} />
              </button>
            )}
            {onToggleFavorite && (
              <button
                type="button"
                className={`card-action-btn ${favorite ? 'fav-active' : ''}`}
                title={favorite ? 'Remove favorite' : 'Add to favorites'}
                aria-label={favorite ? `Remove ${asset.title} from favorites` : `Add ${asset.title} to favorites`}
                aria-pressed={favorite}
                onClick={(e) => {
                  e.preventDefault();
                  onToggleFavorite(asset.id);
                }}
              >
                <Heart size={14} fill={favorite ? 'currentColor' : 'none'} />
              </button>
            )}
          </div>
        </div>

        <div className="asset-overlay-bottom">
          <span className="badge badge-neutral" style={{ background: 'rgba(11,13,17,0.82)', backdropFilter: 'blur(4px)' }}>
            {formatFormatLabel(asset.package_format)}
            {asset.photo_group && asset.photo_group.files.filter((file) => file.role === 'original' || file.role === 'camera_jpeg').length > 1
              ? ' · Originals' : ''}
          </span>
          <div style={{ display: 'flex', gap: 4 }}>
            {asset.retrieval_evidence?.source === 'unreviewed_local_observation' && (
              <span
                className="badge badge-accent"
                title="Matched via unreviewed local model observation"
                style={{ background: 'rgba(11,13,17,0.86)' }}
              >
                Unreviewed AI
              </span>
            )}
            {asset.has_video && (
              <span className="badge badge-accent" style={{ background: 'rgba(11,13,17,0.82)' }}>
                <Film size={11} /> Video
              </span>
            )}
            {asset.availability_status !== 'available' && (
              <span className="badge badge-danger" style={{ background: 'rgba(30,10,16,0.9)' }}>
                {asset.availability_status}
              </span>
            )}
          </div>
        </div>
      </div>

      <div className="asset-body">
        <Link to={assetPagePath(asset)} className="asset-title" title={asset.title}>
          {asset.title}
        </Link>

        {asset.parent_context && (
          <div style={{ fontSize: 11.5, color: 'var(--text-muted)', marginTop: 2, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
            In{' '}
            <Link
              to={asset.parent_context.asset_id ? `/assets/${asset.parent_context.asset_id}` : `/items/${asset.parent_context.item_id}`}
              style={{ color: 'var(--accent)', textDecoration: 'none' }}
            >
              {asset.parent_context.title}
            </Link>
          </div>
        )}

        {asset.ue_versions.length > 0 && (
          <div className="asset-versions">
            {asset.ue_versions.slice(0, 4).map((v) => (
              <span key={v} className="ue-pill">
                UE {v}
              </span>
            ))}
            {asset.ue_versions.length > 4 && (
              <span className="ue-pill">+{asset.ue_versions.length - 4}</span>
            )}
          </div>
        )}

        {asset.matching_members && asset.matching_members.length > 0 && (
          <div
            style={{
              marginTop: 6,
              paddingTop: 6,
              borderTop: '1px solid var(--border-subtle)',
              fontSize: 11.5,
              color: 'var(--text-secondary)',
              display: 'flex',
              flexDirection: 'column',
              gap: 3,
            }}
          >
            <div style={{ fontSize: 11, color: 'var(--text-muted)' }}>
              {asset.matched_member_count || asset.matching_members.length} matching{' '}
              {(asset.matched_member_count || asset.matching_members.length) === 1 ? 'item' : 'items'}
            </div>
            {asset.matching_members.slice(0, 3).map((m) => (
              <Link
                key={m.item_id}
                to={m.asset_id ? `/assets/${m.asset_id}` : `/items/${m.item_id}`}
                style={{
                  color: 'var(--text-primary)',
                  textDecoration: 'none',
                  overflow: 'hidden',
                  textOverflow: 'ellipsis',
                  whiteSpace: 'nowrap',
                }}
                title={m.original_name}
              >
                · {m.original_name}
              </Link>
            ))}
          </div>
        )}

        <div className="asset-meta">
          <span style={{ overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
            {asset.publisher || asset.category?.name || 'Uncategorized'}
          </span>
          <span className="mono" style={{ flexShrink: 0 }}>
            {formatBytes(asset.total_size_bytes)}
          </span>
        </div>
      </div>
    </article>
  );
};
