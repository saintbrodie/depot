import React, { useState } from 'react';
import { Download, Heart, X } from 'lucide-react';
import { Link } from 'react-router-dom';
import { api, formatFormatLabel } from '../api';
import { assetPagePath } from '../assetLinks';
import { useAuth } from '../AuthContext';
import { CollectionSummary, PhotoFile, PhotoGroup } from '../types';

const roleLabels: Record<PhotoFile['role'], string> = {
  original: 'Original',
  camera_jpeg: 'Camera JPEG',
  sidecar: 'XMP sidecar',
  finished_edit: 'Finished edit',
};

export function PhotoGroupPanel({ group, selectedId, role, collections, onChange }: {
  group: PhotoGroup;
  selectedId: string;
  role?: PhotoFile['role'];
  collections: CollectionSummary[];
  onChange: () => Promise<void>;
}) {
  const { isGuest, canEditCollections, notify } = useAuth();
  const [name, setName] = useState('');
  const [collection, setCollection] = useState('');
  const [pending, setPending] = useState(false);
  const endpoint = `/api/photos/${group.id}`;
  const editing = !isGuest && role !== 'finished_edit';
  const editingCollections = canEditCollections && role !== 'finished_edit';
  const availableCollections = collections.filter((item) => group.collections.every((member) => member.id !== item.id));

  const perform = async (suffix: string, method: string, body?: string) => {
    setPending(true);
    try {
      await api(endpoint + suffix, { method, body });
      await onChange();
      return true;
    } catch (error) {
      notify(error instanceof Error ? error.message : 'Photograph could not be updated', 'error');
      return false;
    } finally {
      setPending(false);
    }
  };

  return (
    <section aria-label="Photograph files and organization" className="photo-group-panel">
      <h2>{role === 'finished_edit' ? 'Original photograph' : 'Photograph'}</h2>
      <ul className="photo-files">
        {group.files.map((file) => (
          <li key={file.id}>
            <div>
              <Link to={assetPagePath(file)} aria-current={file.id === selectedId ? 'page' : undefined}>
                {file.original_name}
              </Link>
              <span>{roleLabels[file.role]} · {formatFormatLabel(file.package_format)}</span>
            </div>
            {file.download_url && (
              <a className="btn btn-sm" href={file.download_url} aria-label={`Download ${file.original_name}`}>
                <Download size={14} /> Download
              </a>
            )}
          </li>
        ))}
      </ul>
      {role !== 'finished_edit' && (editing || editingCollections || group.tags.length > 0 || group.collections.length > 0) && (
        <div className="photo-organization">
          {editing && (
            <button className="btn btn-sm" type="button" aria-pressed={group.is_favorite}
              disabled={pending} onClick={() => perform('/favorite', 'POST')}>
              <Heart size={14} fill={group.is_favorite ? 'currentColor' : 'none'} /> Favorite photograph
            </button>
          )}
          {(editing || group.tags.length > 0) && <div>
            <h3>Photograph tags</h3>
            <div className="photo-tags">
              {group.tags.map((tag) => (
                <span className="badge badge-cyan" key={tag.id}>{tag.name}
                  {editing && (
                    <button className="btn btn-ghost btn-icon btn-sm" type="button"
                      aria-label={`Remove photograph tag ${tag.name}`} disabled={pending}
                      onClick={() => perform(`/tags/${tag.id}`, 'DELETE')}>
                      <X size={12} />
                    </button>
                  )}
                </span>
              ))}
            </div>
            {editing && (
              <form className="photo-control-row" onSubmit={async (event) => {
                event.preventDefault();
                if (await perform('/tags', 'POST', JSON.stringify({ name }))) setName('');
              }}>
                <input className="input" aria-label="Photograph tag" placeholder="Add a photograph tag"
                  maxLength={80} value={name} onChange={(event) => setName(event.target.value)} />
                <button className="btn btn-sm" type="submit" disabled={pending || !name.trim()}>Add tag</button>
              </form>
            )}
          </div>}
          <div>
            <h3>Photograph collections</h3>
            <div className="photo-tags">
              {group.collections.map((item) => (
                <span className="badge badge-accent" key={item.id}>{item.name}
                  {editingCollections && (!isGuest || collections.some((collection) => collection.id === item.id)) && (
                    <button className="btn btn-ghost btn-icon btn-sm" type="button"
                      aria-label={`Remove photograph from ${item.name}`} disabled={pending}
                      onClick={() => perform(`/collections/${item.id}`, 'DELETE')}>
                      <X size={12} />
                    </button>
                  )}
                </span>
              ))}
            </div>
            {editingCollections && availableCollections.length > 0 && (
              <form className="photo-control-row" onSubmit={async (event) => {
                event.preventDefault();
                if (await perform(`/collections/${collection}`, 'PUT')) setCollection('');
              }}>
                <select className="input" aria-label="Photograph collection" value={collection}
                  onChange={(event) => setCollection(event.target.value)}>
                  <option value="">Select a collection</option>
                  {availableCollections.map((item) => <option key={item.id} value={item.id}>{item.name}</option>)}
                </select>
                <button className="btn btn-sm" type="submit" disabled={pending || !collection}>Add to collection</button>
              </form>
            )}
          </div>
        </div>
      )}
    </section>
  );
}
