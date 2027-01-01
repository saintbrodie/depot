import React, { useId, useState } from 'react';
import { ExternalLink } from 'lucide-react';
import { api, cleanDisplayText } from '../api';
import { useAuth } from '../AuthContext';
import { AssetDetail } from '../types';
import { Modal } from './Modal';

const sourceSites = {
  any: { label: 'Any website', domains: [] },
  fab: { label: 'Fab', domains: ['fab.com'] },
  turbosquid: { label: 'TurboSquid', domains: ['turbosquid.com'] },
  unity: { label: 'Unity Asset Store', domains: ['assetstore.unity.com'] },
  envato: { label: 'Envato', domains: ['envato.com', 'themeforest.net', 'codecanyon.net', 'videohive.net', 'graphicriver.net', '3docean.net'] },
};

type SearchSite = keyof typeof sourceSites;

export function AssetWebSourceModal({ asset, itemLevel = false, allowSearch = true, onClose, onSave }: {
  asset: Pick<AssetDetail, 'id' | 'title' | 'publisher' | 'description'>;
  itemLevel?: boolean;
  allowSearch?: boolean;
  onClose: () => void;
  onSave: () => void;
}) {
  const { user, notify } = useAuth();
  const fields = useId();
  const [query, setQuery] = useState(cleanDisplayText([asset.title, asset.publisher].filter(Boolean).join(' '))
    .split(/\s+/).filter(part => !/[\\/@?=]/.test(part) && !/^[A-Za-z]:/.test(part)).join(' ').slice(0, 280));
  const [site, setSite] = useState<SearchSite>('any');
  const [url, setUrl] = useState('');
  const [summary, setSummary] = useState('');
  const [applyDescription, setApplyDescription] = useState(!asset.description?.trim());
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState('');
  const [search, setSearch] = useState<{ payload: string; browser_url: string }>();
  const [searchError, setSearchError] = useState('');
  async function preview(kind: 'search' | 'images') {
    setSearch(undefined);
    setSearchError('');
    try {
      setSearch(await api('/api/enrichment/preview', {
        method: 'POST', body: JSON.stringify({ item_id: asset.id, terms: query, site, kind }),
      }));
    } catch (err) {
      setSearchError(err instanceof Error ? err.message : 'Public search is unavailable');
    }
  }

  const save = async (event: React.FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    setSaving(true);
    setError('');
    try {
      const result = await api<{ description_applied: boolean }>(`/api/${itemLevel ? 'items' : 'assets'}/${encodeURIComponent(asset.id)}/web-sources`, {
        method: 'POST',
        body: JSON.stringify({ url: url.trim(), summary: summary.trim(), use_as_description: applyDescription && Boolean(summary.trim()) }),
      });
      notify(result.description_applied ? 'Source saved and description updated' : 'Source saved', 'success');
      onSave();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not save the source');
    } finally {
      setSaving(false);
    }
  };

  return (
    <Modal open onClose={() => { if (!saving) onClose(); }} title="Find Online" maxWidth={640}>
      <div style={{ display: 'grid', gap: 10 }}>
        {allowSearch && <><div className="field">
          <label htmlFor={`${fields}-query`}>Search terms</label>
          <input id={`${fields}-query`} className="input" maxLength={280} value={query}
            onChange={(e) => { setQuery(e.target.value); setSearch(undefined); }} />
        </div>
        <div className="field">
          <label htmlFor={`${fields}-store`}>Website</label>
          <select id={`${fields}-store`} className="input" value={site}
            onChange={(e) => { setSite(e.target.value as SearchSite); setSearch(undefined); }}>
            {(Object.keys(sourceSites) as SearchSite[]).map((key) => <option key={key} value={key}>{sourceSites[key].label}</option>)}
          </select>
        </div>
        <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8 }}>
          {(['search', 'images'] as const).map((kind) => {
            const label = kind === 'search' ? 'Search the Web' : 'Search Images';
            return <button key={kind} className="btn" type="button" disabled={!query.trim()}
              onClick={() => preview(kind)}>Review {label.toLowerCase()}</button>;
          })}
        </div>
        {searchError && <p role="alert">{searchError}</p>}
        {search && (
          <div>
            <p>Brave will receive these terms in a new browser tab.</p>
            <p>{search.payload}</p>
            <a className="btn" href={search.browser_url} target="_blank" rel="noreferrer"><ExternalLink size={14} /> Open Brave</a>
          </div>
        )}
        </>}
        {user?.role === 'admin' && (
          <form onSubmit={save} style={{ display: 'grid', gap: 10, paddingTop: 12, borderTop: '1px solid var(--border-subtle)' }}>
            <div className="field">
              <label htmlFor={`${fields}-url`}>Confirmed source URL</label>
              <input id={`${fields}-url`} className="input" type="url" required maxLength={2048} value={url} onChange={(e) => setUrl(e.target.value)} />
            </div>
            <div className="field">
              <label htmlFor={`${fields}-summary`}>Summary (optional)</label>
              <textarea id={`${fields}-summary`} className="input" rows={3} maxLength={1200} value={summary} onChange={(e) => setSummary(e.target.value)} />
            </div>
            <label style={{ display: 'flex', gap: 8, alignItems: 'flex-start' }}>
              <input type="checkbox" checked={applyDescription} onChange={(e) => setApplyDescription(e.target.checked)} />
              {asset.description?.trim() ? 'Replace the current asset description with this summary' : 'Use this summary as the asset description'}
            </label>
            {error && <p role="alert" className="text-danger" style={{ margin: 0 }}>{error}</p>}
            <button type="submit" className="btn btn-primary" style={{ justifySelf: 'start' }} disabled={saving}>
              {saving ? 'Saving…' : 'Save Source'}
            </button>
          </form>
        )}
      </div>
    </Modal>
  );
}
