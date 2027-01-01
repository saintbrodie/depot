import React, { useEffect, useState } from 'react';
import { Clock, FolderSearch, Loader2, XCircle } from 'lucide-react';
import { formatJobType } from '../api';
import { BackgroundJob } from '../types';

export function formatElapsed(seconds: number): string {
  const s = Math.max(0, Math.floor(seconds));
  if (s < 60) return `${s}s`;
  const m = Math.floor(s / 60);
  const remS = s % 60;
  if (m < 60) return `${m}m ${String(remS).padStart(2, '0')}s`;
  const h = Math.floor(m / 60);
  const remM = m % 60;
  return `${h}h ${String(remM).padStart(2, '0')}m`;
}

function computeElapsed(startedAt?: string | null, finishedAt?: string | null): number | null {
  if (!startedAt) return null;
  const startMs = Date.parse(startedAt);
  if (Number.isNaN(startMs)) return null;
  const endMs = finishedAt ? Date.parse(finishedAt) : Date.now();
  if (Number.isNaN(endMs)) return null;
  return Math.max(0, (endMs - startMs) / 1000);
}

export function useLiveElapsedSeconds(
  startedAt?: string | null,
  finishedAt?: string | null,
  isActive = false
): number | null {
  const [elapsed, setElapsed] = useState<number | null>(() => computeElapsed(startedAt, finishedAt));

  useEffect(() => {
    setElapsed(computeElapsed(startedAt, finishedAt));
    if (!isActive || !startedAt) return;
    const id = setInterval(() => {
      setElapsed(computeElapsed(startedAt, finishedAt));
    }, 1000);
    return () => clearInterval(id);
  }, [startedAt, finishedAt, isActive]);

  return elapsed;
}

export function useLiveTick(active: boolean, intervalMs = 1000): number {
  const [tick, setTick] = useState(0);
  useEffect(() => {
    if (!active) return;
    const id = setInterval(() => setTick((t) => t + 1), intervalMs);
    return () => clearInterval(id);
  }, [active, intervalMs]);
  return tick;
}

export function getJobElapsedSeconds(job: BackgroundJob): number | null {
  const isActive = job.status === 'running' || job.status === 'queued';
  return computeElapsed(job.started_at || job.created_at, isActive ? null : job.finished_at);
}

export function formatJobHeadlineMetric(job: BackgroundJob, elapsedSec: number | null): string {
  const d = job.progress_details || {};
  const elapsedPart = elapsedSec !== null ? ` · ${formatElapsed(elapsedSec)}` : '';

  if (!job.progress_total || job.progress_total <= 0) {
    const found = d.assets_found ?? 0;
    const checked = d.entries_scanned ?? 0;
    const dirs = d.dirs_scanned ?? 0;
    if (found > 0) {
      return `${found.toLocaleString()} found · ${checked.toLocaleString()} checked${elapsedPart}`;
    }
    if (dirs > 0 || checked > 0) {
      return `${dirs.toLocaleString()} folders · ${checked.toLocaleString()} items${elapsedPart}`;
    }
    return `Working…${elapsedPart}`;
  }

  const pct =
    job.percent ?? Math.min(100, Math.round((job.progress_current / job.progress_total) * 100));
  const etaPart =
    typeof d.eta_seconds === 'number' && d.eta_seconds > 0
      ? ` · ~${formatElapsed(d.eta_seconds)} left`
      : elapsedPart;
  return `${job.progress_current.toLocaleString()} / ${job.progress_total.toLocaleString()} (${pct}%)${etaPart}`;
}

export function formatCompletedResultSummary(job: BackgroundJob): string | null {
  const r = job.result;
  if (!r || typeof r !== 'object') return null;
  if (job.job_type === 'scan_library') {
    if (r.status === 'offline') {
      const preserved = typeof r.preserved_assets === 'number' ? ` (${r.preserved_assets.toLocaleString()} preserved)` : '';
      return `Source offline${preserved}`;
    }
    const parts: string[] = [];
    if (r.status === 'partial') parts.push('Partial coverage');
    if (r.status === 'cancelled') parts.push('Cancelled');
    if (typeof r.discovered === 'number') parts.push(`${r.discovered.toLocaleString()} items found`);
    if (typeof r.added === 'number' && r.added > 0) parts.push(`${r.added.toLocaleString()} new`);
    if (typeof r.updated === 'number' && r.updated > 0) parts.push(`${r.updated.toLocaleString()} updated`);
    if (typeof r.skipped === 'number' && r.skipped > 0) parts.push(`${r.skipped.toLocaleString()} unchanged`);
    if (typeof r.marked_missing === 'number' && r.marked_missing > 0) {
      parts.push(`${r.marked_missing.toLocaleString()} missing`);
    }
    return parts.length > 0 ? parts.join(' · ') : null;
  }
  if (job.job_type === 'enrich_library') {
    const parts: string[] = [];
    if (typeof r.total === 'number') parts.push(`${r.total.toLocaleString()} total`);
    if (typeof r.enriched === 'number' && r.enriched > 0) parts.push(`${r.enriched.toLocaleString()} enriched`);
    if (typeof r.local_enriched === 'number' && r.local_enriched > 0) {
      parts.push(`${r.local_enriched.toLocaleString()} local`);
    }
    if (typeof r.failed === 'number' && r.failed > 0) parts.push(`${r.failed.toLocaleString()} failed`);
    return parts.length > 0 ? parts.join(' · ') : null;
  }
  if (job.job_type === 'generate_library_derivatives') {
    const parts: string[] = [];
    if (typeof r.total === 'number') parts.push(`${r.total.toLocaleString()} total`);
    if (typeof r.completed === 'number' && r.completed > 0) parts.push(`${r.completed.toLocaleString()} generated`);
    if (typeof r.unsupported === 'number' && r.unsupported > 0) {
      parts.push(`${r.unsupported.toLocaleString()} skipped`);
    }
    if (typeof r.failed === 'number' && r.failed > 0) parts.push(`${r.failed.toLocaleString()} failed`);
    return parts.length > 0 ? parts.join(' · ') : null;
  }
  return null;
}

interface ActiveJobDetailCardProps {
  job: BackgroundJob;
  onCancel?: (jobId: string) => void;
}

export const ActiveJobDetailCard: React.FC<ActiveJobDetailCardProps> = ({ job, onCancel }) => {
  const isActive = job.status === 'running' || job.status === 'queued';
  const elapsed = useLiveElapsedSeconds(job.started_at || job.created_at, job.finished_at, isActive);
  const d = job.progress_details || {};
  const indeterminate = !job.progress_total || job.progress_total <= 0;
  const pct =
    job.percent ??
    (indeterminate ? 0 : Math.min(100, Math.round((job.progress_current / job.progress_total) * 100)));

  const metrics: { label: string; value: string }[] = [];
  if (d.recovery === 'recheck' || d.recovery === 'replan') {
    metrics.push({ label: 'Recovery', value: d.recovery === 'recheck' ? 'Rechecking committed inventory' : 'Reviewing changed scope' });
  }
  if (typeof d.pending_dirs === 'number') {
    metrics.push({ label: 'Folders pending', value: d.pending_dirs.toLocaleString() });
  }
  if (d.retryable_gaps) {
    metrics.push({ label: 'Gaps to recheck', value: d.retryable_gaps.toLocaleString() });
  }
  if (typeof d.dirs_scanned === 'number' && d.dirs_scanned > 0) {
    metrics.push({ label: 'Folders scanned', value: d.dirs_scanned.toLocaleString() });
  }
  if (typeof d.entries_scanned === 'number' && d.entries_scanned > 0) {
    metrics.push({ label: 'Items checked', value: d.entries_scanned.toLocaleString() });
  }
  if (typeof d.assets_found === 'number' && d.assets_found > 0) {
    metrics.push({ label: 'Assets found', value: d.assets_found.toLocaleString() });
  }
  if (typeof d.excluded_count === 'number' && d.excluded_count > 0) {
    metrics.push({ label: 'Excluded', value: d.excluded_count.toLocaleString() });
  }
  if (typeof d.added === 'number' && (d.added > 0 || d.phase === 'indexing')) {
    metrics.push({ label: 'New', value: d.added.toLocaleString() });
  }
  if (typeof d.updated === 'number' && (d.updated > 0 || d.phase === 'indexing')) {
    metrics.push({ label: 'Updated', value: d.updated.toLocaleString() });
  }
  if (typeof d.skipped === 'number' && (d.skipped > 0 || d.phase === 'indexing')) {
    metrics.push({ label: 'Unchanged', value: d.skipped.toLocaleString() });
  }
  if (typeof d.completed === 'number' && d.completed > 0) {
    metrics.push({ label: 'Completed', value: d.completed.toLocaleString() });
  }
  if (typeof d.failed === 'number' && d.failed > 0) {
    metrics.push({ label: 'Issues', value: d.failed.toLocaleString() });
  }
  if (typeof d.rate_per_sec === 'number' && d.rate_per_sec > 0) {
    metrics.push({ label: 'Speed', value: `${d.rate_per_sec.toLocaleString()} ${d.rate_unit || '/s'}` });
  }
  if (typeof d.eta_seconds === 'number' && d.eta_seconds > 0) {
    metrics.push({ label: 'Est. remaining', value: `~${formatElapsed(d.eta_seconds)}` });
  }

  const recentItems = Array.isArray(d.recent_items) ? d.recent_items.slice(0, 6) : [];
  const title = job.library_name ? `${formatJobType(job.job_type)} — ${job.library_name}` : formatJobType(job.job_type);

  return (
    <div
      className="panel"
      style={{
        display: 'flex',
        flexDirection: 'column',
        gap: 12,
        borderColor: 'rgba(245, 158, 11, 0.35)',
        background: 'linear-gradient(180deg, rgba(245, 158, 11, 0.06), rgba(20, 25, 35, 0.9))',
      }}
    >
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: 9, flexWrap: 'wrap', minWidth: 0 }}>
          {job.status === 'failed' ? (
            <XCircle size={16} color="#fda4af" />
          ) : (
            <Loader2 size={16} className="spin" color="#fbbf24" />
          )}
          <strong style={{ fontSize: 15 }}>{title}</strong>
          {d.phase_label && <span className="badge badge-accent">{d.phase_label}</span>}
          {elapsed !== null && (
            <span className="mono" style={{ display: 'inline-flex', alignItems: 'center', gap: 4, fontSize: 12, color: 'var(--text-secondary)' }}>
              <Clock size={12} /> {formatElapsed(elapsed)} elapsed
            </span>
          )}
        </div>
        <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
          <span className="mono" style={{ fontSize: 12.5, color: 'var(--accent-hover)' }}>
            {formatJobHeadlineMetric(job, elapsed)}
          </span>
          {onCancel && isActive && (
            <button type="button" className="btn btn-sm btn-danger" onClick={() => onCancel(job.id)}>
              Cancel
            </button>
          )}
        </div>
      </div>

      <div className="progress-track">
        <div
          className={`progress-fill ${indeterminate ? 'indeterminate' : ''}`}
          style={indeterminate ? undefined : { width: `${pct}%` }}
        />
      </div>

      {metrics.length > 0 && (
        <div
          style={{
            display: 'grid',
            gridTemplateColumns: 'repeat(auto-fit, minmax(120px, 1fr))',
            gap: 8,
          }}
        >
          {metrics.map((m) => (
            <div
              key={m.label}
              style={{
                padding: '7px 10px',
                borderRadius: 'var(--radius-sm)',
                background: 'var(--bg-input)',
                border: '1px solid var(--border-subtle)',
              }}
            >
              <div style={{ fontSize: 11, color: 'var(--text-muted)' }}>{m.label}</div>
              <div className="mono" style={{ fontSize: 14, fontWeight: 600, marginTop: 1 }}>{m.value}</div>
            </div>
          ))}
        </div>
      )}

      {d.current_path && (
        <div
          style={{
            display: 'flex',
            alignItems: 'center',
            gap: 7,
            padding: '7px 10px',
            borderRadius: 'var(--radius-sm)',
            background: 'var(--bg-input)',
            border: '1px solid var(--border-subtle)',
            minWidth: 0,
          }}
        >
          <FolderSearch size={13} color="var(--text-muted)" style={{ flexShrink: 0 }} />
          <span style={{ fontSize: 11.5, color: 'var(--text-muted)', flexShrink: 0 }}>
            {d.phase === 'indexing' ? 'Indexing' : d.phase === 'enriching' ? 'Enriching' : d.phase === 'derivatives' ? 'Rendering' : 'Scanning'}:
          </span>
          <span
            className="mono"
            title={d.current_path}
            style={{
              fontSize: 12,
              color: 'var(--text-primary)',
              overflow: 'hidden',
              textOverflow: 'ellipsis',
              whiteSpace: 'nowrap',
              minWidth: 0,
            }}
          >
            {d.current_path}
          </span>
        </div>
      )}

      {recentItems.length > 0 && (
        <div style={{ display: 'flex', flexDirection: 'column', gap: 3 }}>
          <div style={{ fontSize: 11.5, fontWeight: 600, color: 'var(--text-muted)' }}>Recent activity</div>
          <div
            style={{
              display: 'flex',
              flexDirection: 'column',
              gap: 2,
              padding: '6px 10px',
              borderRadius: 'var(--radius-sm)',
              background: 'rgba(15, 20, 30, 0.55)',
              border: '1px solid var(--border-subtle)',
            }}
          >
            {recentItems.map((item, idx) => (
              <div
                key={`${item}-${idx}`}
                className="mono"
                title={item}
                style={{
                  fontSize: 11.5,
                  color: idx === 0 ? 'var(--text-secondary)' : 'var(--text-muted)',
                  overflow: 'hidden',
                  textOverflow: 'ellipsis',
                  whiteSpace: 'nowrap',
                }}
              >
                {item}
              </div>
            ))}
          </div>
        </div>
      )}
    </div>
  );
};
