import React from 'react';
import { Folder } from 'lucide-react';
import { formatBytes, formatFormatLabel } from '../api';
import { SubfolderCard } from '../types';

interface Props {
  folder: SubfolderCard;
  onOpen: (path: string) => void;
}

export const FolderCard: React.FC<Props> = ({ folder, onOpen }) => {
  const previews = folder.preview_urls || [];
  const catColor = folder.dominant_category?.color || 'var(--accent)';
  const glowColor = folder.dominant_category?.color
    ? `${folder.dominant_category.color}28`
    : 'rgba(245, 158, 11, 0.16)';

  return (
    <button
      type="button"
      className="asset-card folder-card"
      onClick={() => onOpen(folder.path)}
      title={`Open folder ${folder.path}`}
    >
      <div className="asset-thumb folder-thumb">
        {previews.length >= 3 ? (
          <div className="folder-mosaic mosaic-4">
            {previews.slice(0, 4).map((url, idx) => (
              <div key={url + idx} className="folder-mosaic-cell">
                <img src={url} alt="" loading="lazy" />
              </div>
            ))}
            {previews.length === 3 && (
              <div className="folder-mosaic-cell folder-mosaic-more">
                <Folder size={18} style={{ color: catColor, opacity: 0.85 }} />
                {folder.asset_count > 3 && (
                  <span className="mono">+{(folder.asset_count - 3).toLocaleString()}</span>
                )}
              </div>
            )}
          </div>
        ) : previews.length === 2 ? (
          <div className="folder-mosaic mosaic-2">
            {previews.map((url, idx) => (
              <div key={url + idx} className="folder-mosaic-cell">
                <img src={url} alt="" loading="lazy" />
              </div>
            ))}
          </div>
        ) : previews.length === 1 ? (
          <img src={previews[0]} alt="" loading="lazy" />
        ) : (
          <div
            className="asset-thumb-fallback"
            style={{ ['--tile-glow' as string]: glowColor }}
          >
            <Folder size={30} style={{ color: catColor, zIndex: 1 }} />
            {folder.top_formats.length > 0 && (
              <span className="fallback-cat" style={{ color: 'var(--text-secondary)' }}>
                {folder.top_formats.slice(0, 2).map((f) => formatFormatLabel(f.format)).join(' · ')}
              </span>
            )}
          </div>
        )}

        <div className="asset-overlay-top" style={{ pointerEvents: 'none' }}>
          <span
            className="badge badge-neutral"
            style={{
              background: 'rgba(11,13,17,0.82)',
              backdropFilter: 'blur(4px)',
              gap: 5,
            }}
          >
            <Folder size={11} style={{ color: catColor }} />
            Folder
          </span>
          {folder.subfolder_count > 0 && (
            <span
              className="badge badge-neutral mono"
              style={{
                background: 'rgba(11,13,17,0.82)',
                backdropFilter: 'blur(4px)',
              }}
            >
              {folder.subfolder_count} {folder.subfolder_count === 1 ? 'sub' : 'subs'}
            </span>
          )}
        </div>

        <div className="asset-overlay-bottom" style={{ pointerEvents: 'none' }}>
          <span
            className="badge badge-neutral mono"
            style={{
              background: 'rgba(11,13,17,0.84)',
              backdropFilter: 'blur(4px)',
            }}
          >
            {folder.asset_count.toLocaleString()} {folder.asset_count === 1 ? 'item' : 'items'}
          </span>
          {folder.dominant_category && folder.dominant_category.slug !== 'miscellaneous' && (
            <span
              className="badge badge-neutral"
              style={{
                background: 'rgba(11,13,17,0.84)',
                backdropFilter: 'blur(4px)',
              }}
            >
              <span
                className="filter-dot"
                style={{ background: folder.dominant_category.color, width: 6, height: 6 }}
              />
              {folder.dominant_category.name}
            </span>
          )}
        </div>
      </div>

      <div className="asset-body">
        <div className="asset-title folder-card-title" title={folder.path}>
          <Folder size={14} style={{ color: catColor, flexShrink: 0 }} />
          <span style={{ overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
            {folder.name}
          </span>
        </div>

        <div className="asset-meta">
          <span style={{ overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
            {folder.top_formats.length > 0
              ? folder.top_formats.slice(0, 3).map((f) => formatFormatLabel(f.format)).join(', ')
              : folder.summary}
          </span>
          <span className="mono" style={{ flexShrink: 0 }}>
            {formatBytes(folder.total_size_bytes)}
          </span>
        </div>
      </div>
    </button>
  );
};
