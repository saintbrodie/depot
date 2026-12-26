import { useEffect, useState } from 'react';
import { Download, Loader2 } from 'lucide-react';
import { api, formatBytes } from '../api';

interface Member {
  id: string;
  name: string;
  size_bytes: number;
}

interface Inventory {
  members: Member[];
  can_request_export: boolean;
}

interface ExportJob {
  job_id: string;
  status: 'queued' | 'running' | 'ready' | 'failed' | 'cancelled' | 'expired';
  download_url?: string | null;
}

const labels: Record<ExportJob['status'], string> = {
  queued: 'Waiting to export',
  running: 'Verifying and packaging components',
  ready: 'Export ready',
  failed: 'Export could not be verified',
  cancelled: 'Export cancelled',
  expired: 'Export expired',
};

const listPageSize = 100;
const maximumSelection = 64;

export default function ZipExportPanel({ assetId, initialQuery = '' }: { assetId: string; initialQuery?: string }) {
  const [inventory, setInventory] = useState<Inventory>();
  const [selected, setSelected] = useState<string[]>([]);
  const [query, setQuery] = useState(initialQuery);
  const [limit, setLimit] = useState(listPageSize);
  const [job, setJob] = useState<ExportJob>();
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const pending = job?.status === 'queued' || job?.status === 'running';
  const jobId = job?.job_id;

  useEffect(() => {
    if (!jobId || !pending) return;
    const controller = new AbortController();
    let timer: number;
    const poll = async () => {
      try {
        const result = await api<ExportJob>(`/api/jobs/${jobId}`, { signal: controller.signal });
        if (controller.signal.aborted) return;
        setJob(result);
        if (result.status === 'queued' || result.status === 'running') timer = window.setTimeout(poll, 900);
      } catch (err) {
        if (controller.signal.aborted) return;
        setError(err instanceof Error ? err.message : 'Could not check the export');
        setJob(undefined);
      }
    };
    timer = window.setTimeout(poll, 400);
    return () => {
      controller.abort();
      window.clearTimeout(timer);
    };
  }, [jobId, pending]);

  const perform = async (operation: () => Promise<void>) => {
    setBusy(true);
    setError('');
    try {
      await operation();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not complete the export request');
    } finally {
      setBusy(false);
    }
  };

  const visible = inventory?.members.filter(member => member.name.toLowerCase().includes(query.trim().toLowerCase()));

  return (
    <section className="zip-export-panel" aria-label="ZIP components">
      {!inventory && (
        <button type="button" className="btn btn-sm" disabled={busy} onClick={() => perform(async () => {
          setInventory(await api<Inventory>(`/api/assets/${assetId}/zip-members`));
        })}>
          {busy && <Loader2 size={14} className="spin" />}
          Inspect ZIP components
        </button>
      )}
      {inventory && (
        <>
          <input type="search" className="input" aria-label="Filter ZIP components" placeholder="Filter ZIP components"
            value={query} onChange={event => { setQuery(event.target.value); setLimit(listPageSize); }} />
          <ul className="zip-component-list">
            {visible?.slice(0, limit).map(member => (
              <li key={member.id}>
                <label>
                  {inventory.can_request_export && (
                    <input type="checkbox" checked={selected.includes(member.id)}
                      disabled={pending || (!selected.includes(member.id) && selected.length >= maximumSelection)}
                      onChange={event => setSelected(previous => event.target.checked
                        ? [...previous, member.id] : previous.filter(id => id !== member.id))} />
                  )}
                  <span>{member.name}</span>
                </label>
                <small>{formatBytes(member.size_bytes, true)}</small>
              </li>
            ))}
          </ul>
          {visible?.length === 0 && <p>No matching ZIP components.</p>}
          {(visible?.length ?? 0) > limit && (
            <button type="button" className="btn btn-sm" onClick={() => setLimit(current => current + listPageSize)}>
              Show more components
            </button>
          )}
          {inventory.can_request_export ? (
            <>
              <p>Recognized license and attribution files are included automatically.</p>
              <div className="zip-export-actions">
                <button type="button" className="btn" disabled={busy || pending || selected.length === 0}
                  onClick={() => perform(async () => {
                    const requested = await api<ExportJob>(`/api/assets/${assetId}/exports`, {
                      method: 'POST', body: JSON.stringify({ member_ids: selected }),
                    });
                    setJob(requested.status === 'ready'
                      ? await api<ExportJob>(`/api/jobs/${requested.job_id}`) : requested);
                  })}>
                  Export selected{selected.length > 0 ? ` (${selected.length})` : ''}
                </button>
                {pending && (
                  <button type="button" className="btn" disabled={busy} onClick={() => perform(async () => {
                    await api(`/api/jobs/${jobId}/cancel`, { method: 'POST' });
                  })}>Cancel export</button>
                )}
                {job?.download_url && (
                  <a className="btn btn-primary" href={job.download_url}><Download size={14} /> Download export</a>
                )}
              </div>
            </>
          ) : <p>Component export is unavailable under the current source permissions.</p>}
          {job && <p role="status">{labels[job.status]}</p>}
        </>
      )}
      {error && <p role="alert">{error}</p>}
    </section>
  );
}
