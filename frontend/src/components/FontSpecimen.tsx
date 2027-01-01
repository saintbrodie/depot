import { useEffect, useRef, useState } from 'react';

export function FontSpecimen({ assetId }: { assetId: string }) {
  const [text, setText] = useState('Aa Bb Cc · 0123456789');
  const [url, setUrl] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const pending = useRef<AbortController | null>(null);

  useEffect(() => () => pending.current?.abort(), []);
  useEffect(() => () => { if (url) URL.revokeObjectURL(url); }, [url]);

  async function render() {
    pending.current?.abort();
    const controller = new AbortController();
    pending.current = controller;
    setError('');
    setBusy(true);
    try {
      const response = await fetch(`/api/media/font-samples/${assetId}`, {
        credentials: 'include', method: 'POST', signal: controller.signal,
        headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ text }),
      });
      if (!response.ok) {
        const body = await response.json();
        throw new Error(body.detail || 'Font sample unavailable');
      }
      const blob = await response.blob();
      if (!controller.signal.aborted) setUrl(URL.createObjectURL(blob));
    } catch (exc) {
      if (!controller.signal.aborted) setError(exc instanceof Error ? exc.message : 'Font sample unavailable');
    } finally {
      if (!controller.signal.aborted) setBusy(false);
    }
  }

  return <section aria-labelledby="font-sample-label">
    <h2 id="font-sample-label">Font specimen</h2>
    <label htmlFor="font-sample-text">Sample text</label>
    <textarea id="font-sample-text" value={text} onChange={event => setText(event.target.value)} rows={2} maxLength={160} />
    <button className="btn btn-sm" type="button" disabled={!text.trim() || busy} onClick={render}>Render sample</button>
    {error && <p role="alert">{error}</p>}
    {url && <img src={url} alt={text} style={{ maxWidth: '100%', display: 'block' }} />}
  </section>;
}
