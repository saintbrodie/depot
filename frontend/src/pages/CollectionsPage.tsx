import React, { useCallback, useEffect, useState } from 'react';
import { FolderPlus, Heart, Trash2 } from 'lucide-react';
import { api } from '../api';
import { useAuth } from '../AuthContext';
import { AssetCard } from '../components/AssetCard';
import { ConfirmDialog, Modal } from '../components/Modal';
import { AssetSummary, CollectionSummary } from '../types';

export const CollectionsPage: React.FC = () => {
  const { isGuest, notify } = useAuth();
  const [collections, setCollections] = useState<CollectionSummary[]>([]);
  const [favorites, setFavorites] = useState<AssetSummary[]>([]);
  const [activeId, setActiveId] = useState<string>(isGuest ? '' : '__favorites__');
  const [activeAssets, setActiveAssets] = useState<AssetSummary[]>([]);
  const [activeMeta, setActiveMeta] = useState<CollectionSummary | null>(null);
  const [deleteTarget, setDeleteTarget] = useState<CollectionSummary | null>(null);

  const [createOpen, setCreateOpen] = useState(false);
  const [name, setName] = useState('');
  const [description, setDescription] = useState('');
  const [scope, setScope] = useState<'team' | 'project' | 'personal'>('team');
  const [projectCode, setProjectCode] = useState('');

  const loadAll = useCallback(async () => {
    try {
      const [colRes, favRes] = await Promise.all([
        api<{ items: CollectionSummary[] }>('/api/collections'),
        api<{ items: AssetSummary[] }>('/api/favorites'),
      ]);
      setCollections(colRes.items);
      setFavorites(favRes.items);
      if (isGuest && colRes.items.length > 0) {
        setActiveId((cur) => (cur && cur !== '__favorites__' ? cur : colRes.items[0].id));
      }
    } catch (err: any) {
      notify(err.message || 'Failed loading collections', 'error');
    }
  }, [isGuest, notify]);

  useEffect(() => {
    loadAll();
  }, [loadAll]);

  useEffect(() => {
    if (!activeId) {
      setActiveMeta(null);
      setActiveAssets([]);
      return;
    }
    if (activeId === '__favorites__') {
      setActiveMeta(null);
      setActiveAssets(favorites);
      return;
    }
    api<{
      id: string;
      name: string;
      scope: any;
      description: string;
      project_code: string | null;
      color: string;
      items: AssetSummary[];
    }>(`/api/collections/${activeId}`)
      .then((res) => {
        setActiveMeta(res);
        setActiveAssets(res.items);
      })
      .catch((err: any) => {
        notify(err.message || 'Failed loading collection', 'error');
      });
  }, [activeId, favorites, notify]);

  const handleCreate = async (e: React.FormEvent) => {
    e.preventDefault();
    try {
      const created = await api<CollectionSummary>('/api/collections', {
        method: 'POST',
        body: JSON.stringify({ name, description, scope, project_code: projectCode || null }),
      });
      setCreateOpen(false);
      setName('');
      setDescription('');
      setProjectCode('');
      await loadAll();
      setActiveId(created.id);
      notify('Collection created', 'success');
    } catch (err: any) {
      notify(err.message || 'Failed to create collection', 'error');
    }
  };

  const confirmDelete = async () => {
    if (!deleteTarget) return;
    try {
      await api(`/api/collections/${deleteTarget.id}`, { method: 'DELETE' });
      setActiveId('__favorites__');
      setDeleteTarget(null);
      loadAll();
      notify('Collection removed (source assets untouched)', 'info');
    } catch (err: any) {
      notify(err.message || 'Failed to delete collection', 'error');
    }
  };

  const toggleFavorite = async (id: string) => {
    try {
      const res = await api<{ is_favorite: boolean }>(`/api/favorites/${id}`, { method: 'POST' });
      setActiveAssets((prev) =>
        activeId === '__favorites__' && !res.is_favorite
          ? prev.filter((a) => a.id !== id)
          : prev.map((a) => (a.id === id ? { ...a, is_favorite: res.is_favorite } : a))
      );
      if (activeId === '__favorites__' && !res.is_favorite) {
        setFavorites((prev) => prev.filter((a) => a.id !== id));
      } else {
        setFavorites((prev) => prev.map((a) => (a.id === id ? { ...a, is_favorite: res.is_favorite } : a)));
      }
      notify(res.is_favorite ? 'Added to favorites' : 'Removed from favorites', 'success');
    } catch (err: any) {
      notify(err.message || 'Failed to update favorite', 'error');
    }
  };

  const removeFromCollection = async (assetId: string) => {
    if (!activeMeta) return;
    try {
      await api(`/api/collections/${activeMeta.id}/assets/${assetId}`, { method: 'DELETE' });
      setActiveAssets((prev) => prev.filter((a) => a.id !== assetId));
      setCollections((prev) =>
        prev.map((c) => (c.id === activeMeta.id ? { ...c, asset_count: Math.max(0, (c.asset_count || 1) - 1) } : c))
      );
      notify(`Removed asset from "${activeMeta.name}"`, 'info');
    } catch (err: any) {
      notify(err.message || 'Failed to remove asset from collection', 'error');
    }
  };

  const copyPath = async (p: string) => {
    try {
      await navigator.clipboard.writeText(p);
      notify('Copied network path to clipboard', 'success');
    } catch {
      notify('Could not copy path to clipboard', 'error');
    }
  };

  return (
    <div className="page-container">
      <div className="page-header">
        <div>
          <h1 className="page-title">Collections &amp; Favorites</h1>
          <p className="page-subtitle">
            Organize assets virtually without moving or duplicating files on storage.
          </p>
        </div>
        {!isGuest && (
          <button type="button" className="btn btn-primary" onClick={() => setCreateOpen(true)}>
            <FolderPlus size={15} /> New Collection
          </button>
        )}
      </div>

      <div className="collections-layout">
        <div className="panel" style={{ padding: 12 }}>
          {!isGuest && (
            <button
              type="button"
              className={`filter-item ${activeId === '__favorites__' ? 'active' : ''}`}
              onClick={() => setActiveId('__favorites__')}
            >
              <span style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
                <Heart size={14} color="#fbbf24" /> Favorites
              </span>
              <span className="filter-count">{favorites.length}</span>
            </button>
          )}
          {isGuest && collections.length === 0 && (
            <div style={{ fontSize: 12.5, color: 'var(--text-muted)', padding: '6px 8px' }}>
              No shared collections yet.
            </div>
          )}

          {(['team', 'project', 'personal'] as const).map((sc) => {
            const list = collections.filter((c) => c.scope === sc);
            if (!list.length) return null;
            return (
              <div key={sc} style={{ marginTop: 14 }}>
                <div className="filter-title" style={{ paddingLeft: 8 }}>{sc} Collections</div>
                {list.map((c) => (
                  <button
                    key={c.id}
                    type="button"
                    className={`filter-item ${activeId === c.id ? 'active' : ''}`}
                    onClick={() => setActiveId(c.id)}
                  >
                    <span style={{ overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>{c.name}</span>
                    <span className="filter-count">{c.asset_count || 0}</span>
                  </button>
                ))}
              </div>
            );
          })}
        </div>

        <div style={{ minWidth: 0 }}>
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 14, gap: 12, flexWrap: 'wrap' }}>
            <div>
              <h2 style={{ margin: 0, fontSize: 19 }}>
                {activeMeta ? activeMeta.name : isGuest ? 'Shared Collections' : 'Favorites'}
              </h2>
              {activeMeta?.description && (
                <p style={{ margin: '3px 0 0', color: 'var(--text-secondary)', fontSize: 13 }}>{activeMeta.description}</p>
              )}
            </div>
            {!isGuest && activeMeta && (
              <button type="button" className="btn btn-sm btn-danger" onClick={() => setDeleteTarget(activeMeta)}>
                <Trash2 size={13} /> Delete
              </button>
            )}
          </div>

          {activeAssets.length === 0 ? (
            <div className="panel empty-state">
              {isGuest
                ? 'No shared team collections have been curated yet. Sign in to create or edit collections.'
                : 'No assets here yet. Add assets from the Library or any Asset Detail view.'}
            </div>
          ) : (
            <div className="asset-grid size-md">
              {activeAssets.map((a) => (
                <AssetCard
                  key={a.id}
                  asset={a}
                  showSelect={false}
                  onToggleFavorite={isGuest ? undefined : toggleFavorite}
                  onCopyPath={copyPath}
                  onRemoveFromCollection={!isGuest && activeMeta ? removeFromCollection : undefined}
                />
              ))}
            </div>
          )}
        </div>
      </div>

      <Modal
        open={createOpen}
        onClose={() => setCreateOpen(false)}
        title="Create Collection"
        footer={
          <>
            <button type="button" className="btn" onClick={() => setCreateOpen(false)}>Cancel</button>
            <button type="submit" form="create-collection-form" className="btn btn-primary">Create</button>
          </>
        }
      >
        <form id="create-collection-form" onSubmit={handleCreate} style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
          <div className="field">
            <label htmlFor="col-name">Name</label>
            <input id="col-name" className="input" placeholder="e.g. Desert Environments" value={name} onChange={(e) => setName(e.target.value)} required />
          </div>
          <div className="field">
            <label htmlFor="col-scope">Scope</label>
            <select id="col-scope" className="select" value={scope} onChange={(e) => setScope(e.target.value as any)}>
              <option value="team">Shared Team Collection</option>
              <option value="project">Project-Specific Collection</option>
              <option value="personal">Personal Collection</option>
            </select>
          </div>
          {scope === 'project' && (
            <div className="field">
              <label htmlFor="col-code">Project Code (optional)</label>
              <input id="col-code" className="input" placeholder="e.g. PROJ-2026" value={projectCode} onChange={(e) => setProjectCode(e.target.value)} />
            </div>
          )}
          <div className="field">
            <label htmlFor="col-desc">Description</label>
            <textarea id="col-desc" className="textarea" value={description} onChange={(e) => setDescription(e.target.value)} />
          </div>
        </form>
      </Modal>

      <ConfirmDialog
        open={Boolean(deleteTarget)}
        onClose={() => setDeleteTarget(null)}
        onConfirm={confirmDelete}
        title="Delete Collection"
        message={
          <>
            Delete the virtual collection <strong>&ldquo;{deleteTarget?.name}&rdquo;</strong>? No assets or source files will be deleted.
          </>
        }
        confirmLabel="Delete Collection"
        danger
      />
    </div>
  );
};
