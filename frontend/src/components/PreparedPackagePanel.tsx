import { useEffect, useState } from 'react';
import { api, formatBytes } from '../api';
import { useAuth } from '../AuthContext';
import { ProductMember } from '../types';

interface PackageReview {
  confirmation: string;
  member_count: number;
  estimated_bytes: number;
}

interface PackageJob {
  id: string;
  status: string;
  stage: string;
  bytes_written: number;
  bytes_total: number;
  error: string | null;
}

export function PreparedPackagePanel({ itemId, members, scope }: {
  itemId: string;
  members?: ProductMember[];
  scope?: string;
}) {
  const { user, notify } = useAuth();
  const key = `depot-package-${user?.id}-${itemId}`;
  const [expanded, setExpanded] = useState(false);
  const [jobId, setJobId] = useState(() => sessionStorage.getItem(key) || '');
  const [selected, setSelected] = useState<string[]>([]);
  const [review, setReview] = useState<PackageReview>();
  const [job, setJob] = useState<PackageJob>();
  const [busy, setBusy] = useState(false);
  const choices = members?.filter(member => member.download_url) || [];
  const request = members ? { scope: 'approved_subset', selected_member_ids: selected } : { scope };

  useEffect(() => {
    if (!jobId) return;
    let active = true;
    let timer: number | undefined;
    async function poll() {
      try {
        const result = await api<PackageJob>(`/api/packages/${jobId}`);
        if (!active) return;
        setJob(result);
        if (result.status === 'queued' || result.status === 'running') timer = window.setTimeout(poll, 900);
      } catch (error) {
        if (!active) return;
        setJobId('');
        sessionStorage.removeItem(key);
        notify(error instanceof Error ? error.message : 'Package unavailable', 'error');
      }
    }
    void poll();
    return () => {
      active = false;
      window.clearTimeout(timer);
    };
  }, [jobId, key, notify]);

  async function run(operation: () => Promise<unknown>) {
    setBusy(true);
    try {
      await operation();
    } catch (error) {
      notify(error instanceof Error ? error.message : 'Could not prepare package', 'error');
    } finally {
      setBusy(false);
    }
  }

  if (members && !choices.length && !job) return null;
  return (
    <section aria-label="Prepare package">
      <button type="button" className="btn btn-sm" aria-expanded={expanded}
        onClick={() => setExpanded(value => !value)}>Prepare package</button>
      {(expanded || job) && <div>
        {expanded && members && <fieldset>
          <legend>Files in package</legend>
          {choices.map(member => <div key={member.occurrence_id}>
            <label><input type="checkbox" checked={selected.includes(member.occurrence_id)} onChange={event => {
              setSelected(event.target.checked ? [...selected, member.occurrence_id] : selected.filter(id => id !== member.occurrence_id));
              setReview(undefined);
            }} /> {member.title} · {member.format}{member.width && member.height ? ` · ${member.width} × ${member.height}` : ''}</label>
          </div>)}
        </fieldset>}
        {expanded && <button type="button" className="btn btn-sm" disabled={busy || (!!members && !selected.length)}
          onClick={() => run(async () => {
            setReview(await api<PackageReview>(`/api/packages/items/${itemId}/preview`, {
              method: 'POST', body: JSON.stringify(request),
            }));
          })}>Review package</button>}
        {expanded && review && <div>
          <p>{review.member_count} files · {formatBytes(review.estimated_bytes)} estimated</p>
          <button type="button" className="btn btn-sm btn-primary" disabled={busy}
            onClick={() => run(async () => {
              const queued = await api<PackageJob>(`/api/packages/items/${itemId}`, {
                method: 'POST', body: JSON.stringify({ ...request, confirmation: review.confirmation }),
              });
              sessionStorage.setItem(key, queued.id);
              setJob(queued);
              setJobId(queued.id);
              setReview(undefined);
              setExpanded(false);
            })}>Queue package</button>
        </div>}
        {job && <div role="status">
          <p>{job.status === 'expired' ? 'Package expired' : job.stage}{job.error ? ` · ${job.error}` : ''}</p>
          {job.status === 'running' && <progress aria-label="Package bytes written" value={job.bytes_written} max={job.bytes_total || 1} />}
          {job.status === 'completed' && <a className="btn btn-sm" href={`/api/packages/${job.id}/file`}>Download prepared package</a>}
          {['queued', 'running', 'completed'].includes(job.status) &&
            <button className="btn btn-sm" type="button" onClick={() => run(async () => {
              await api(`/api/packages/${job.id}`, { method: 'DELETE' });
              sessionStorage.removeItem(key);
              setJob(undefined);
              setJobId('');
            })}>Cancel package</button>}
        </div>}
      </div>}
    </section>
  );
}
