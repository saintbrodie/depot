import React, { useCallback, useEffect, useState } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import { api } from '../api';
import { AssetWebSourceModal } from '../components/AssetWebSourceModal';

type Action = 'confirm' | 'reject' | 'unlink' | 'replace' | 'lock_fields';
type Field = { name: string; current: string | null; proposed: string; current_provenance: string };
type Candidate = {
  id: string; provider: string; external_id: string | null; url: string; state: string;
  fetch_status: string; evidence: string; conflict: string | null; fields: Field[];
  edition: string | null; application: string | null;
  revision: string; decision_id: string | null;
};
type Review = {
  item_id: string; title: string; publisher: string | null; public_title: string; asset_id: string | null;
  applications: string[]; candidates: Candidate[]; reasons?: string[]; allow_browser_search: boolean; description: string;
};
type Decision = {
  item_id: string; source_id: string; expected_revision: string; action: Action;
  selected_fields: string[]; replace_source_id?: string;
};
type Result = { item_id: string; status: number; decision_id?: string; reason?: string };

const filters = {
  all: 'All items', unmatched: 'Unmatched', suggested: 'Suggestions', conflict: 'Conflicts',
  confirmed: 'Confirmed', stale: 'Stale links', missing_preview: 'Missing preview',
  missing_publisher: 'Missing publisher', unknown_rights: 'Unknown rights', available_updates: 'Available updates',
};

function label(value: string) {
  return value.replace(/_/g, ' ');
}

const SourceCandidate: React.FC<{
  review: Review; candidate: Candidate; disabled: boolean; queue: (decision: Decision) => void;
  save: (decision: Decision) => Promise<void>; undo: (item: string, decision: string) => Promise<void>;
}> = ({ review, candidate, disabled, queue, save, undo }) => {
  const [fields, setFields] = useState<string[]>([]);
  const [replacement, setReplacement] = useState('');
  useEffect(() => { setFields([]); setReplacement(''); }, [candidate.revision]);
  const current = ['confirmed', 'verified_local'].includes(candidate.state);
  const canConfirm = ['suggested', 'unlinked', 'rejected'].includes(candidate.state);
  const others = review.candidates.filter(other => other.id !== candidate.id && ['confirmed', 'verified_local'].includes(other.state));
  const decision = (action: Action): Decision => ({
    item_id: review.item_id, source_id: candidate.id, expected_revision: candidate.revision, action,
    selected_fields: ['confirm', 'replace', 'lock_fields'].includes(action) ? fields : [],
    replace_source_id: action === 'replace' ? replacement : undefined,
  });
  return (
    <fieldset disabled={disabled} className="review-candidate">
      <legend>{candidate.provider} · <span className={`badge ${current ? 'badge-success' :
        candidate.state === 'conflict' ? 'badge-danger' : 'badge-neutral'}`}>{label(candidate.state)}</span></legend>
      <p className="review-url">{candidate.url}</p>
      <p className="text-secondary">{label(candidate.evidence)} · Retrieval {label(candidate.fetch_status)}
        {candidate.external_id && <> · ID {candidate.external_id}</>}
        {candidate.edition && <> · Edition {candidate.edition}</>}
        {candidate.application && <> · {candidate.application}</>}</p>
      {candidate.conflict && <p className="review-conflict" role="status">{candidate.conflict}</p>}
      {candidate.fields.map(field => (
        <div className="field review-field" key={field.name}>
          <label><input type="checkbox" checked={fields.includes(field.name)} onChange={event =>
            setFields(event.target.checked ? [...fields, field.name] : fields.filter(name => name !== field.name))
          } /> Apply {field.name}</label>
          <dl className="review-values">
            <div><dt>Current ({label(field.current_provenance)})</dt><dd>{field.current || 'Empty'}</dd></div>
            <div><dt>Proposed</dt><dd>{field.proposed}</dd></div>
          </dl>
        </div>
      ))}
      <div className="creative-actions">
        {canConfirm && <button className="btn btn-primary btn-sm" onClick={() => void save(decision('confirm'))}>Confirm source</button>}
        {['suggested', 'conflict'].includes(candidate.state) &&
          <button className="btn btn-sm" onClick={() => void save(decision('reject'))}>Reject suggestion</button>}
        {current && <>
          <button className="btn btn-sm" disabled={!fields.length} onClick={() => void save(decision('lock_fields'))}>Lock selected fields</button>
          <button className="btn btn-sm" onClick={() => void save(decision('unlink'))}>Unlink source</button>
        </>}
        {canConfirm && others.length > 0 && <>
          <select className="select" aria-label="Current source to replace" value={replacement}
            onChange={event => setReplacement(event.target.value)}>
            <option value="">Choose source to replace</option>
            {others.map(other => <option key={other.id} value={other.id}>{other.provider} · {other.external_id || other.url}</option>)}
          </select>
          <button className="btn btn-sm" disabled={!replacement} onClick={() => void save(decision('replace'))}>Replace source</button>
        </>}
        {canConfirm && <button className="btn btn-sm" onClick={() => queue(decision('confirm'))}>Queue confirmation</button>}
        {['suggested', 'conflict'].includes(candidate.state) &&
          <button className="btn btn-sm" onClick={() => queue(decision('reject'))}>Queue rejection</button>}
        {candidate.decision_id && <button className="btn btn-sm"
          onClick={() => void undo(review.item_id, candidate.decision_id!)}>Undo review</button>}
      </div>
    </fieldset>
  );
};

export const SourceReviewPage: React.FC = () => {
  const [params] = useSearchParams();
  const item = params.get('item_id');
  const scope = new URLSearchParams();
  for (const key of ['library_id', 'library_set_id']) {
    const value = params.get(key);
    if (value) scope.set(key, value);
  }
  const scopeQuery = scope.toString();
  const [reason, setReason] = useState('all');
  const [after, setAfter] = useState('');
  const [next, setNext] = useState<string | null>(null);
  const [reviews, setReviews] = useState<Review[]>([]);
  const [providers, setProviders] = useState<string[]>([]);
  const [batch, setBatch] = useState<Decision[]>([]);
  const [results, setResults] = useState<Result[]>([]);
  const [web, setWeb] = useState<Review | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');

  const load = useCallback(async () => {
    if (item) {
      setReviews([await api<Review>(`/api/enrichment/review/${item}`)]);
      setNext(null);
    } else {
      const query = new URLSearchParams(scopeQuery);
      query.set('reason', reason);
      if (after) query.set('after', after);
      const data = await api<{ items: Review[]; next: string | null }>(`/api/enrichment/review?${query}`);
      setReviews(data.items);
      setNext(data.next);
    }
  }, [item, scopeQuery, reason, after]);
  useEffect(() => { setError(''); setReviews([]); void load().catch(err => setError(err.message)); }, [load]);
  useEffect(() => {
    api<{ providers: { id: string; status: string }[] }>('/api/enrichment/providers')
      .then(result => setProviders(result.providers.map(provider => `${provider.id} ${provider.status}`)))
      .catch(err => setError(err.message));
  }, []);

  const run = async (action: () => Promise<unknown>) => {
    setBusy(true);
    setError('');
    try { await action(); await load(); }
    catch (err) { setError(err instanceof Error ? err.message : 'Source review failed'); }
    finally { setBusy(false); }
  };
  const save = (decision: Decision) => run(() => api(`/api/items/${decision.item_id}/source-decisions`, {
    method: 'POST', body: JSON.stringify(decision),
  }));
  const undo = (itemId: string, decisionId: string) => run(async () => {
    await api(`/api/items/${itemId}/source-decisions/${decisionId}/undo`, { method: 'POST' });
    setResults(rows => rows.filter(row => row.decision_id !== decisionId));
  });
  const applyBatch = () => run(async () => {
    const result = await api<{ results: Result[] }>('/api/enrichment/review/batch', {
      method: 'POST', body: JSON.stringify({ reviews: batch }),
    });
    setResults(result.results);
    setBatch([]);
  });

  return (
    <div className="page-container">
      <div className="page-header">
        <div><h1 className="page-title">Enrichment Center</h1><p className="page-subtitle">Review local source evidence and field changes.</p></div>
        <Link className="btn" to={item ? '/admin/source-review' : '/admin'}>{item ? 'All reviews' : 'Administration'}</Link>
      </div>
      <div className="panel creative-toolbar">
        {!item && <div className="field">
          <label htmlFor="review-filter">Review filter</label>
          <select id="review-filter" className="select" value={reason} onChange={event => {
            setReason(event.target.value); setAfter('');
          }}>{Object.entries(filters).map(([key, name]) => <option key={key} value={key}>{name}</option>)}</select>
        </div>}
        <div className="creative-actions">
          <span className="badge badge-neutral">Provider currency unknown</span>
          {providers.map(provider => <span className="badge badge-neutral" key={provider}>{provider}</span>)}
        </div>
      </div>
      {error && <p role="alert">{error}</p>}
      {batch.length > 0 && (
        <section className="panel review-card" aria-label="Batch preview">
          <h2>{batch.length} queued {batch.length === 1 ? 'review' : 'reviews'}</h2>
          <ul>{batch.map(row => <li key={row.source_id}>{label(row.action)} · {row.item_id}
            <button className="btn btn-sm" onClick={() => setBatch(batch.filter(entry => entry !== row))}>Remove</button>
          </li>)}</ul>
          <button className="btn btn-primary" disabled={busy} onClick={() => void applyBatch()}>Apply queued reviews</button>
        </section>
      )}
      {results.length > 0 && <ul className="panel review-card review-results" aria-label="Batch results">{results.map((result, index) => (
        <li key={index}>{result.item_id} · {result.reason || 'Applied'}
          {result.decision_id && <button className="btn btn-sm" disabled={busy}
            onClick={() => void undo(result.item_id, result.decision_id!)}>Undo batch review</button>}
        </li>
      ))}</ul>}
      {reviews.map(review => (
        <section className="panel review-card" key={review.item_id}>
          <div className="creative-toolbar">
            <div>
              <h2><Link to={`/items/${review.item_id}`}>{review.title}</Link></h2>
              {(review.publisher || review.applications.length > 0) &&
                <p className="text-secondary">{[review.publisher, ...review.applications].filter(Boolean).join(' · ')}</p>}
            </div>
            <button className="btn btn-sm" onClick={() => setWeb(review)}>Add web source</button>
          </div>
          {!!review.reasons?.length && <div className="creative-actions">
            {review.reasons.map(reason => <span className="badge badge-neutral" key={reason}>{label(reason)}</span>)}
          </div>}
          {review.candidates.length === 0 && <p className="text-secondary">No local source candidates.</p>}
          {review.candidates.map(candidate => <SourceCandidate key={candidate.id} review={review} candidate={candidate}
            disabled={busy} save={save} undo={undo} queue={row => {
              if (batch.length === 25 && !batch.some(entry => entry.item_id === row.item_id)) {
                setError('Apply or remove queued reviews before adding another.');
                return;
              }
              setBatch([...batch.filter(entry => entry.item_id !== row.item_id), row]);
            }} />)}
        </section>
      ))}
      {!reviews.length && !error && <p>No reviews on this page.</p>}
      {(after || next) && <nav className="creative-actions" aria-label="Review pages">
        {after && <button className="btn btn-sm" onClick={() => setAfter('')}>First page</button>}
        {next && <button className="btn btn-sm" onClick={() => setAfter(next)}>Next page</button>}
      </nav>}
      {web && <AssetWebSourceModal
        asset={{ id: web.item_id, title: web.public_title, publisher: web.publisher || '', description: web.description }}
        itemLevel allowSearch={web.allow_browser_search} onClose={() => setWeb(null)}
        onSave={() => { setWeb(null); void run(async () => undefined); }} />}
    </div>
  );
};
