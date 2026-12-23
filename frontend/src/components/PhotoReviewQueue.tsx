import React, { useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { api } from '../api';
import { useAuth } from '../AuthContext';
import { PhotoFile } from '../types';

type ReviewItem = {
  id: string;
  file_id: string;
  filename: string;
  original_id: string;
  original_filename: string;
  role: PhotoFile['role'];
  evidence: string;
};

export function PhotoReviewQueue() {
  const [items, setItems] = useState<ReviewItem[] | null>(null);
  const [error, setError] = useState('');
  const [pending, setPending] = useState('');
  const { notify } = useAuth();

  useEffect(() => {
    let active = true;
    api<{ items: ReviewItem[] }>('/api/photos/review')
      .then((result) => { if (active) setItems(result.items); })
      .catch((failure) => { if (active) setError(failure.message); });
    return () => { active = false; };
  }, []);

  const review = async (id: string, decision: 'accepted' | 'rejected') => {
    setPending(id);
    try {
      await api(`/api/photos/review/${id}`, { method: 'POST', body: JSON.stringify({ decision }) });
      setItems((current) => current?.filter((item) => item.id !== id) ?? null);
    } catch (failure) {
      notify(failure instanceof Error ? failure.message : 'Could not save review', 'error');
    } finally {
      setPending('');
    }
  };

  if (error) return <p role="alert">{error}</p>;
  if (items === null) return <p role="status">Loading photo reviews…</p>;
  if (!items.length) return <p className="empty-state">No photo relationships need review.</p>;

  return (
    <section className="panel" aria-label="Photo relationships awaiting review">
      <ul className="photo-files">
        {items.map((item) => (
          <li key={item.id}>
            <div>
              <Link to={`/assets/${item.file_id}`}>{item.filename}</Link>
              <span>Original <Link to={`/assets/${item.original_id}`}>{item.original_filename}</Link></span>
              <span>{item.evidence}</span>
            </div>
            <div className="photo-control-row">
              <button className="btn btn-sm" type="button" disabled={Boolean(pending)}
                aria-label={`Reject link for ${item.filename}`} onClick={() => review(item.id, 'rejected')}>Reject</button>
              <button className="btn btn-sm btn-primary" type="button" disabled={Boolean(pending)}
                aria-label={`Approve link for ${item.filename}`} onClick={() => review(item.id, 'accepted')}>Approve</button>
            </div>
          </li>
        ))}
      </ul>
    </section>
  );
}
