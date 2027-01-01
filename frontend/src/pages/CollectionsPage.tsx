import React, { useCallback, useEffect, useState } from 'react';
import { Edit3, FolderPlus, Heart, Sparkles, Trash2 } from 'lucide-react';
import { api } from '../api';
import { useAuth } from '../AuthContext';
import { AssetCard } from '../components/AssetCard';
import { ConfirmDialog, Modal } from '../components/Modal';
import { AssetSummary, CollectionSummary, SmartCollection } from '../types';

export const CollectionsPage: React.FC = () => {
  const { user, isGuest, canEditCollections, notify } = useAuth();
  const [collections, setCollections] = useState<CollectionSummary[]>([]);
  const [smartCollections, setSmartCollections] = useState<SmartCollection[]>([]);
  const [favorites, setFavorites] = useState<AssetSummary[]>([]);
  const [activeId, setActiveId] = useState<string>(isGuest ? '' : '__favorites__');
  const [activeIsSmart, setActiveIsSmart] = useState(false);
  const [activeAssets, setActiveAssets] = useState<AssetSummary[]>([]);
  const [activeMeta, setActiveMeta] = useState<CollectionSummary | null>(null);
  const [activeSmartMeta, setActiveSmartMeta] = useState<SmartCollection | null>(null);
  const [deleteTarget, setDeleteTarget] = useState<CollectionSummary | null>(null);
  const [deleteSmartTarget, setDeleteSmartTarget] = useState<SmartCollection | null>(null);

  const [createOpen, setCreateOpen] = useState(false);
  const [editTarget, setEditTarget] = useState<CollectionSummary | null>(null);
  const [savingCollection, setSavingCollection] = useState(false);
  const [smartCreateOpen, setSmartCreateOpen] = useState(false);
  const [name, setName] = useState('');
  const [description, setDescription] = useState('');
  const [scope, setScope] = useState<'team' | 'project' | 'personal'>('team');
  const [projectCode, setProjectCode] = useState('');
  const [smartQuery, setSmartQuery] = useState('');
  const [smartCategory, setSmartCategory] = useState('');
  const [smartKind, setSmartKind] = useState('');
  const [smartFormat, setSmartFormat] = useState('');
  const [smartMode, setSmartMode] = useState<'keyword' | 'hybrid' | 'semantic'>('keyword');

  const loadAll = useCallback(async () => {
    try {
      const [colRes, smartRes, favRes] = await Promise.all([
        api<{ items: CollectionSummary[] }>('/api/collections'),
        api<{ items: SmartCollection[] }>('/api/smart-collections'),
        api<{ items: AssetSummary[] }>('/api/favorites?group_photos=true'),
      ]);
      setCollections(colRes.items);
      setSmartCollections(smartRes.items);
      setFavorites(favRes.items);
      if (isGuest && colRes.items.length > 0) {
        setActiveId((cur) => (cur && cur !== '__favorites__' ? cur : colRes.items[0].id));
      } else if (isGuest && smartRes.items.length > 0) {
        setActiveIsSmart(true);
        setActiveId((cur) => (cur && cur !== '__favorites__' ? cur : smartRes.items[0].id));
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
      setActiveSmartMeta(null);
      setActiveAssets([]);
      return;
    }
    if (activeId === '__favorites__') {
      setActiveMeta(null);
      setActiveSmartMeta(null);
      setActiveAssets(favorites);
      return;
    }
    if (activeIsSmart) {
      setActiveMeta(null);
      api<SmartCollection & { items: AssetSummary[] }>(`/api/smart-collections/${activeId}`)
        .then((res) => {
          setActiveSmartMeta(res);
          setActiveAssets(res.items);
        })
        .catch((err: any) => {
          notify(err.message || 'Failed loading smart collection', 'error');
        });
      return;
    }
    setActiveSmartMeta(null);
    api<CollectionSummary & { items: AssetSummary[] }>(`/api/collections/${activeId}`)
      .then((res) => {
        setActiveMeta(res);
        setActiveAssets(res.items);
      })
      .catch((err: any) => {
        notify(err.message || 'Failed loading collection', 'error');
      });
  }, [activeId, activeIsSmart, favorites, notify]);

  const openCollectionForm = (collection?: CollectionSummary) => {
    setEditTarget(collection ?? null);
    setName(collection?.name ?? '');
    setDescription(collection?.description ?? '');
    setScope(collection?.scope ?? 'team');
    setProjectCode(collection?.project_code ?? '');
    setCreateOpen(true);
  };

  const handleSaveCollection = async (e: React.FormEvent) => {
    e.preventDefault();
    setSavingCollection(true);
    try {
      const info = { name, description, project_code: scope === 'project' ? projectCode || null : null };
      const saved = await api<CollectionSummary>(editTarget ? `/api/collections/${editTarget.id}` : '/api/collections', {
        method: editTarget ? 'PATCH' : 'POST',
        body: JSON.stringify(editTarget ? info : { ...info, scope }),
      });
      setCreateOpen(false);
      if (editTarget) {
        setActiveMeta((current) => current?.id === saved.id ? { ...current, ...saved } : current);
      } else {
        setActiveIsSmart(false);
        setActiveId(saved.id);
      }
      await loadAll();
      notify(editTarget ? 'Collection updated' : 'Collection created', 'success');
    } catch (err: any) {
      notify(err.message || 'Failed to save collection', 'error');
    } finally {
      setSavingCollection(false);
    }
  };

  const handleCreateSmart = async (e: React.FormEvent) => {
    e.preventDefault();
    try {
      const created = await api<SmartCollection>('/api/smart-collections', {
        method: 'POST',
        body: JSON.stringify({
          name,
          description,
          scope,
          project_code: projectCode || null,
          definition: {
            query_version: '1',
            q: smartQuery.trim() || null,
            category: smartCategory.trim() || null,
            kind: smartKind.trim() || null,
            package_format: smartFormat.trim() || null,
            mode: smartMode,
          },
        }),
      });
      setSmartCreateOpen(false);
      setName('');
      setDescription('');
      setProjectCode('');
      setSmartQuery('');
      setSmartCategory('');
      setSmartKind('');
      setSmartFormat('');
      await loadAll();
      setActiveIsSmart(true);
      setActiveId(created.id);
      notify('Smart collection created', 'success');
    } catch (err: any) {
      notify(err.message || 'Failed to create smart collection', 'error');
    }
  };

  const confirmDelete = async () => {
    if (!deleteTarget) return;
    try {
      await api(`/api/collections/${deleteTarget.id}`, { method: 'DELETE' });
      setActiveIsSmart(false);
      setActiveId('__favorites__');
      setDeleteTarget(null);
      loadAll();
      notify('Collection removed (source assets untouched)', 'info');
    } catch (err: any) {
      notify(err.message || 'Failed to delete collection', 'error');
    }
  };

  const confirmDeleteSmart = async () => {
    if (!deleteSmartTarget) return;
    try {
      await api(`/api/smart-collections/${deleteSmartTarget.id}`, { method: 'DELETE' });
      setActiveIsSmart(false);
      setActiveId('__favorites__');
      setDeleteSmartTarget(null);
      loadAll();
      notify('Smart collection removed (source assets untouched)', 'info');
    } catch (err: any) {
      notify(err.message || 'Failed to delete smart collection', 'error');
    }
  };

  const cardKey = (asset: AssetSummary) => asset.photo_group?.id ?? asset.id;

  const toggleFavorite = async (asset: AssetSummary) => {
    try {
      const url = asset.photo_group ? `/api/photos/${asset.photo_group.id}/favorite` : `/api/favorites/${asset.id}`;
      const res = await api<{ is_favorite: boolean }>(url, { method: 'POST' });
      await loadAll();
      notify(res.is_favorite ? 'Added to favorites' : 'Removed from favorites', 'success');
    } catch (err: any) {
      notify(err.message || 'Failed to update favorite', 'error');
    }
  };

  const removeFromCollection = async (asset: AssetSummary) => {
    if (!activeMeta) return;
    try {
      const url = asset.photo_group ? `/api/photos/${asset.photo_group.id}/collections/${activeMeta.id}`
        : `/api/collections/${activeMeta.id}/assets/${asset.id}`;
      await api(url, { method: 'DELETE' });
      setActiveAssets((prev) => prev.filter((a) => cardKey(a) !== cardKey(asset)));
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

  const canManageActive = Boolean(activeMeta && user && (
    user.role === 'admin' || activeMeta.owner_id === user.id
  ));
  const canEditActive = Boolean(activeMeta && canEditCollections && (
    isGuest ? activeMeta.scope !== 'personal' : canManageActive
  ));

  return (
    <div className="page-container">
      <div className="page-header">
        <div>
          <h1 className="page-title">{isGuest ? 'Collections' : 'Collections & Favorites'}</h1>
          <p className="page-subtitle">
            Organize assets virtually without moving or duplicating files on storage.
          </p>
        </div>
        {canEditCollections && (
          <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
            {!isGuest && (
              <button type="button" className="btn" onClick={() => setSmartCreateOpen(true)}>
                <Sparkles size={15} /> New Smart Collection
              </button>
            )}
            <button type="button" className="btn btn-primary" onClick={() => openCollectionForm()}>
              <FolderPlus size={15} /> New Collection
            </button>
          </div>
        )}
      </div>

      <div className="collections-layout">
        <div className="panel" style={{ padding: 12 }}>
          {!isGuest && (
            <button
              type="button"
              className={`filter-item ${activeId === '__favorites__' ? 'active' : ''}`}
              onClick={() => { setActiveIsSmart(false); setActiveId('__favorites__'); }}
            >
              <span style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
                <Heart size={14} color="#fbbf24" /> Favorites
              </span>
              <span className="filter-count">{favorites.length}</span>
            </button>
          )}
          {isGuest && collections.length === 0 && smartCollections.length === 0 && (
            <div style={{ fontSize: 12.5, color: 'var(--text-muted)', padding: '6px 8px' }}>
              No shared collections yet.
            </div>
          )}

          {smartCollections.length > 0 && (
            <div style={{ marginTop: 14 }}>
              <div className="filter-title" style={{ paddingLeft: 8 }}>Smart Collections</div>
              {smartCollections.map((sc) => (
                <button
                  key={sc.id}
                  type="button"
                  className={`filter-item ${activeIsSmart && activeId === sc.id ? 'active' : ''}`}
                  onClick={() => { setActiveIsSmart(true); setActiveId(sc.id); }}
                >
                  <span style={{ display: 'flex', alignItems: 'center', gap: 6, overflow: 'hidden' }}>
                    <Sparkles size={12} color="var(--cyan)" />
                    <span style={{ overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>{sc.name}</span>
                  </span>
                  <span className="filter-count">{sc.asset_count}</span>
                </button>
              ))}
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
                    className={`filter-item ${!activeIsSmart && activeId === c.id ? 'active' : ''}`}
                    onClick={() => { setActiveIsSmart(false); setActiveId(c.id); }}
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
              <h2 style={{ margin: 0, fontSize: 19, display: 'flex', alignItems: 'center', gap: 8 }}>
                {activeSmartMeta ? (
                  <>
                    {activeSmartMeta.name}
                    <span className="badge badge-cyan">Dynamic</span>
                  </>
                ) : activeMeta ? activeMeta.name : isGuest ? 'Shared Collections' : 'Favorites'}
              </h2>
              {(activeSmartMeta?.description || activeMeta?.description) && (
                <p style={{ margin: '3px 0 0', color: 'var(--text-secondary)', fontSize: 13 }}>
                  {activeSmartMeta?.description || activeMeta?.description}
                </p>
              )}
            </div>
            {activeMeta && (canEditActive || (!isGuest && canManageActive)) && (
              <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8 }}>
                {canEditActive && (
                  <button type="button" className="btn btn-sm" onClick={() => openCollectionForm(activeMeta)}>
                    <Edit3 size={13} /> Edit Collection
                  </button>
                )}
                {!isGuest && canManageActive && (
                  <button type="button" className="btn btn-sm btn-danger" onClick={() => setDeleteTarget(activeMeta)}>
                    <Trash2 size={13} /> Delete
                  </button>
                )}
              </div>
            )}
            {!isGuest && activeSmartMeta && (
              <button type="button" className="btn btn-sm btn-danger" onClick={() => setDeleteSmartTarget(activeSmartMeta)}>
                <Trash2 size={13} /> Delete
              </button>
            )}
          </div>

          {activeAssets.length === 0 ? (
            <div className="panel empty-state">
              {isGuest && !canEditCollections
                ? 'No shared team collections have been curated yet. Sign in to create or edit collections.'
                : 'No assets here yet. Add assets from the Library or any Asset Detail view.'}
            </div>
          ) : (
            <div className="asset-grid size-md">
              {activeAssets.map((a) => (
                <AssetCard
                  key={cardKey(a)}
                  asset={a}
                  showSelect={false}
                  onToggleFavorite={isGuest ? undefined : () => toggleFavorite(a)}
                  onCopyPath={copyPath}
                  onRemoveFromCollection={canEditCollections && activeMeta && (!isGuest || activeMeta.scope !== 'personal')
                    ? () => removeFromCollection(a) : undefined}
                />
              ))}
            </div>
          )}
        </div>
      </div>

      <Modal
        open={createOpen}
        onClose={() => setCreateOpen(false)}
        title={editTarget ? 'Edit Collection' : 'Create Collection'}
        footer={
          <>
            <button type="button" className="btn" onClick={() => setCreateOpen(false)}>Cancel</button>
            <button type="submit" form="collection-form" className="btn btn-primary" disabled={savingCollection}>
              {editTarget ? 'Save Changes' : 'Create'}
            </button>
          </>
        }
      >
        <form id="collection-form" onSubmit={handleSaveCollection} style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
          <div className="field">
            <label htmlFor="col-name">Name</label>
            <input id="col-name" className="input" placeholder="e.g. Desert Environments" value={name}
              onChange={(e) => setName(e.target.value)} minLength={2} maxLength={140} required />
          </div>
          {!editTarget && (
            <div className="field">
              <label htmlFor="col-scope">Scope</label>
              <select id="col-scope" className="select" value={scope} onChange={(e) => setScope(e.target.value as CollectionSummary['scope'])}>
                <option value="team">Shared Team Collection</option>
                <option value="project">Project-Specific Collection</option>
                {!isGuest && <option value="personal">Personal Collection</option>}
              </select>
            </div>
          )}
          {scope === 'project' && (
            <div className="field">
              <label htmlFor="col-code">Project Code (optional)</label>
              <input id="col-code" className="input" placeholder="e.g. PROJ-2026" maxLength={64} value={projectCode} onChange={(e) => setProjectCode(e.target.value)} />
            </div>
          )}
          <div className="field">
            <label htmlFor="col-desc">Description</label>
            <textarea id="col-desc" className="textarea" value={description} onChange={(e) => setDescription(e.target.value)} />
          </div>
        </form>
      </Modal>

      <Modal
        open={smartCreateOpen}
        onClose={() => setSmartCreateOpen(false)}
        title="Create Smart Collection"
        footer={
          <>
            <button type="button" className="btn" onClick={() => setSmartCreateOpen(false)}>Cancel</button>
            <button type="submit" form="create-smart-form" className="btn btn-primary">Create</button>
          </>
        }
      >
        <form id="create-smart-form" onSubmit={handleCreateSmart} style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
          <div className="field">
            <label htmlFor="sc-name">Name</label>
            <input id="sc-name" className="input" placeholder="e.g. Stock Footage" value={name} onChange={(e) => setName(e.target.value)} required />
          </div>
          <div className="field">
            <label htmlFor="sc-scope">Scope</label>
            <select id="sc-scope" className="select" value={scope} onChange={(e) => setScope(e.target.value as any)}>
              <option value="team">Team (re-evaluated per viewer)</option>
              <option value="project">Project</option>
              <option value="personal">Personal</option>
            </select>
          </div>
          <div className="field">
            <label htmlFor="sc-query">Query</label>
            <input id="sc-query" className="input" placeholder="Keyword or description…" value={smartQuery} onChange={(e) => setSmartQuery(e.target.value)} />
          </div>
          <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 10 }}>
            <div className="field">
              <label htmlFor="sc-cat">Category slug</label>
              <input id="sc-cat" className="input" placeholder="e.g. materials" value={smartCategory} onChange={(e) => setSmartCategory(e.target.value)} />
            </div>
            <div className="field">
              <label htmlFor="sc-kind">Kind</label>
              <input id="sc-kind" className="input" placeholder="e.g. video" value={smartKind} onChange={(e) => setSmartKind(e.target.value)} />
            </div>
            <div className="field">
              <label htmlFor="sc-fmt">Format</label>
              <input id="sc-fmt" className="input" placeholder="e.g. mp4" value={smartFormat} onChange={(e) => setSmartFormat(e.target.value)} />
            </div>
            <div className="field">
              <label htmlFor="sc-mode">Search mode</label>
              <select id="sc-mode" className="select" value={smartMode} onChange={(e) => setSmartMode(e.target.value as any)}>
                <option value="keyword">Keyword</option>
                <option value="hybrid">Hybrid</option>
                <option value="semantic">Semantic</option>
              </select>
            </div>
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

      <ConfirmDialog
        open={Boolean(deleteSmartTarget)}
        onClose={() => setDeleteSmartTarget(null)}
        onConfirm={confirmDeleteSmart}
        title="Delete Smart Collection"
        message={
          <>
            Delete the smart collection <strong>&ldquo;{deleteSmartTarget?.name}&rdquo;</strong>? No assets or source files will be deleted.
          </>
        }
        confirmLabel="Delete Smart Collection"
        danger
      />
    </div>
  );
};
