import React, { useCallback, useEffect, useRef, useState } from 'react';
import { ArrowUp, Folder, HardDrive, Loader2 } from 'lucide-react';
import { api } from '../api';
import { Modal } from './Modal';

interface BrowseEntry {
  name: string;
  path: string;
}

interface BrowseResponse {
  current_path: string;
  parent_path: string | null;
  entries: BrowseEntry[];
  next_cursor?: string | null;
  entry_errors?: boolean;
}

interface Props {
  open: boolean;
  initialPath?: string;
  onClose: () => void;
  onSelect: (path: string) => void;
}

export const FolderBrowserModal: React.FC<Props> = ({ open, initialPath = '', onClose, onSelect }) => {
  const [currentPath, setCurrentPath] = useState('');
  const [parentPath, setParentPath] = useState<string | null>(null);
  const [pathInput, setPathInput] = useState('');
  const [entries, setEntries] = useState<BrowseEntry[]>([]);
  const [cursor, setCursor] = useState<string | null>(null);
  const generation = useRef(0);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');

  const loadPath = useCallback(async (target: string, continuation?: string) => {
    const revision = ++generation.current;
    setCursor(null);
    setLoading(true);
    setError('');
    try {
      const params = new URLSearchParams({ path: target.trim() });
      if (continuation) params.set('cursor', continuation);
      const qs = `?${params}`;
      const res = await api<BrowseResponse>(`/api/libraries/browse${qs}`);
      if (revision !== generation.current) return;
      setCurrentPath(res.current_path);
      setParentPath(res.parent_path);
      setPathInput(res.current_path);
      setEntries(previous => continuation ? [...previous, ...res.entries] : res.entries);
      setCursor(res.next_cursor ?? null);
      if (res.entry_errors) setError('Some entries could not be read.');
    } catch (err: any) {
      if (revision === generation.current) setError(err.message || 'Could not open folder');
    } finally {
      if (revision === generation.current) setLoading(false);
    }
  }, []);

  useEffect(() => {
    if (open) {
      loadPath(initialPath || '');
    }
    return () => { generation.current++; };
  }, [open, initialPath, loadPath]);

  const handleGo = (e: React.FormEvent) => {
    e.preventDefault();
    loadPath(pathInput);
  };

  return (
    <Modal
      open={open}
      onClose={onClose}
      title="Choose Folder"
      maxWidth={560}
      footer={
        <>
          <button type="button" className="btn" onClick={onClose}>
            Cancel
          </button>
          <button
            type="button"
            className="btn btn-primary"
            disabled={!currentPath}
            onClick={() => {
              if (currentPath) {
                onSelect(currentPath);
                onClose();
              }
            }}
          >
            Select This Folder
          </button>
        </>
      }
    >
      <div style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
        <form onSubmit={handleGo} style={{ display: 'flex', gap: 6, alignItems: 'center' }}>
          <button
            type="button"
            className="btn btn-sm"
            disabled={parentPath === null || loading}
            onClick={() => loadPath(parentPath || '')}
            title="Go up one level"
            style={{ flexShrink: 0, height: 34 }}
          >
            <ArrowUp size={14} /> Up
          </button>
          <input
            className="input mono"
            style={{ flex: 1, minWidth: 0, height: 34, fontSize: 12.5 }}
            placeholder="Paste a folder path or pick a drive below…"
            value={pathInput}
            onChange={(e) => setPathInput(e.target.value)}
          />
          <button type="submit" className="btn btn-sm" disabled={loading} style={{ flexShrink: 0, height: 34 }}>
            Go
          </button>
        </form>

        {error && (
          <div
            style={{
              background: 'var(--rose-soft)',
              border: '1px solid rgba(244,63,94,0.35)',
              color: '#fda4af',
              padding: '7px 10px',
              borderRadius: 'var(--radius-sm)',
              fontSize: 12.5,
            }}
          >
            {error}
          </div>
        )}

        <div
          style={{
            border: '1px solid var(--border-subtle)',
            borderRadius: 'var(--radius-sm)',
            background: 'var(--bg-input)',
            minHeight: 240,
            maxHeight: 340,
            overflowY: 'auto',
          }}
        >
          {loading ? (
            <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'center', gap: 8, padding: 36, color: 'var(--text-secondary)', fontSize: 13 }}>
              <Loader2 size={15} className="spin" /> Loading folders…
            </div>
          ) : entries.length === 0 ? (
            <div style={{ padding: 36, textAlign: 'center', color: 'var(--text-muted)', fontSize: 13 }}>
              {currentPath
                ? 'No subfolders here. Click "Select This Folder" to use this location.'
                : 'No drives or mount folders found.'}
            </div>
          ) : (
            entries.map((entry) => (
              <button
                key={entry.path}
                type="button"
                onClick={() => loadPath(entry.path)}
                style={{
                  display: 'flex',
                  alignItems: 'center',
                  gap: 10,
                  width: '100%',
                  padding: '9px 12px',
                  background: 'transparent',
                  border: 'none',
                  borderBottom: '1px solid var(--border-subtle)',
                  color: 'var(--text-primary)',
                  fontSize: 13,
                  textAlign: 'left',
                  cursor: 'pointer',
                }}
              >
                {currentPath ? (
                  <Folder size={15} color="var(--accent)" style={{ flexShrink: 0 }} />
                ) : (
                  <HardDrive size={15} color="var(--cyan)" style={{ flexShrink: 0 }} />
                )}
                <span style={{ overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>{entry.name}</span>
              </button>
            ))
          )}
        </div>

        {cursor && (
          <button type="button" className="btn" disabled={loading} onClick={() => loadPath(currentPath, cursor)}>
            Load more folders
          </button>
        )}
      </div>
    </Modal>
  );
};
