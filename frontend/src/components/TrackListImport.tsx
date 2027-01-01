import { useState } from 'react';
import { api } from '../api';
import { useAuth } from '../AuthContext';
import { Modal } from './Modal';

interface TrackReview {
  revision: string;
  matches: { asset_id: string; disc: number; track: number; title: string; current_title: string }[];
  unresolved: { disc: number; track: number; status: string }[];
}

export function TrackListImport({ libraryId, batch, onBatch, onChanged }: {
  libraryId: string;
  batch: string;
  onBatch: (batch: string) => void;
  onChanged: () => void;
}) {
  const { notify } = useAuth();
  const [open, setOpen] = useState(false);
  const [folder, setFolder] = useState('');
  const [text, setText] = useState('');
  const [review, setReview] = useState<TrackReview>();
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [busy, setBusy] = useState(false);
  const scope = { library_id: libraryId, folder, text };

  async function run(operation: () => Promise<void>) {
    setBusy(true);
    try {
      await operation();
    } catch (error) {
      notify(error instanceof Error ? error.message : 'Track-list operation failed', 'error');
    } finally {
      setBusy(false);
    }
  }

  return <>
    <button type="button" className="btn btn-sm" onClick={() => setOpen(true)}>Import track titles</button>
    {batch && <button type="button" className="btn btn-sm" disabled={busy} onClick={() => run(async () => {
      await api(`/api/assets/bulk/${batch}/undo`, { method: 'POST' });
      onBatch('');
      onChanged();
    })}>Undo track titles</button>}
    {open && <Modal open={open} title="Import track titles" onClose={() => setOpen(false)}>
      <div className="form-group">
        <label htmlFor="track-folder">Folder relative to the library</label>
        <input id="track-folder" className="input" value={folder} onChange={event => {
          setFolder(event.target.value);
          setReview(undefined);
        }} />
      </div>
      <div className="form-group">
        <label htmlFor="track-file">Track list (.txt or .csv)</label>
        <input id="track-file" type="file" accept=".txt,.csv,text/plain,text/csv" onChange={event => {
          const file = event.target.files?.[0];
          setText('');
          setReview(undefined);
          if (file) void run(async () => {
            if (file.size > 65536) throw new Error('Use a track list up to 64 KiB.');
            setText(await file.text());
          });
        }} />
        <p>Use a numbered list with optional disc headings, or CSV with disc, track and title columns.</p>
      </div>
      <button type="button" className="btn" disabled={!text || busy} onClick={() => run(async () => {
        const response = await api<TrackReview>('/api/assets/track-list/preview', {
          method: 'POST', body: JSON.stringify(scope),
        });
        setReview(response);
        setSelected(new Set(response.matches.map(row => row.asset_id)));
      })}>Review matches</button>
      {review && <>
        <ul>
          {review.matches.map(row => <li key={row.asset_id}>
            <label><input type="checkbox" checked={selected.has(row.asset_id)} onChange={event => {
              const next = new Set(selected);
              if (event.target.checked) next.add(row.asset_id);
              else next.delete(row.asset_id);
              setSelected(next);
            }} /> Disc {row.disc}, track {row.track} · {row.current_title} → {row.title}</label>
          </li>)}
          {review.unresolved.map((row, index) => <li key={index}>
            Disc {row.disc}, track {row.track} · {row.status}
          </li>)}
        </ul>
        <button type="button" className="btn btn-primary" disabled={!selected.size || busy} onClick={() => run(async () => {
          const result = await api<{ batch_id: string }>('/api/assets/track-list/apply', {
            method: 'POST', body: JSON.stringify({
              ...scope, revision: review.revision, selected_asset_ids: [...selected],
            }),
          });
          onBatch(result.batch_id);
          setOpen(false);
          setReview(undefined);
          onChanged();
        })}>Apply {selected.size} {selected.size === 1 ? 'title' : 'titles'}</button>
      </>}
    </Modal>}
  </>;
}
