import { useEffect, useState } from 'react';
import { api } from '../api';

const operations = {
  cataloging: 'Cataloging',
  metadata: 'Enhanced metadata',
  preview: 'Preview',
  member_listing: 'Member listing',
  original_download: 'Original download',
  component_export: 'Component export',
} as const;

type Format = {
  id: string;
  name: string;
  extensions: string[];
  evidence: string;
  limits: string;
  level: string;
  operations: Record<keyof typeof operations, string>;
  tools: { name: string; status: string }[];
};

export function SupportedFormatsPage() {
  const [formats, setFormats] = useState<Format[]>();
  const [error, setError] = useState('');
  const [query, setQuery] = useState('');

  useEffect(() => {
    const controller = new AbortController();
    api<{ formats: Format[] }>('/api/capabilities/formats', { signal: controller.signal })
      .then(result => setFormats(result.formats))
      .catch(err => {
        if (!controller.signal.aborted) setError(err.message);
      });
    return () => controller.abort();
  }, []);

  const term = query.trim().toLowerCase().replace(/^\./, '');
  const filtered = formats?.filter(format => [format.name, ...format.extensions]
    .some(value => value.toLowerCase().includes(term)));

  return (
    <div className="page-container">
      <div className="page-header"><h1>Supported formats</h1></div>
      <p>Capabilities apply to recognized files. Previewing and downloading each file requires access to its source.</p>
      <div className="form-group">
        <label htmlFor="format-filter">Find a format</label>
        <input id="format-filter" className="input" type="search" value={query}
          onChange={event => setQuery(event.target.value)} />
      </div>
      {error && <p role="alert">{error}</p>}
      {!formats && !error && <p role="status">Loading formats…</p>}
      {filtered?.length === 0 && <p role="status">No matching formats.</p>}
      {filtered?.map(format => (
        <section className="panel format-capability" key={format.id} aria-labelledby={`format-${format.id}`}>
          <h2 id={`format-${format.id}`}>{format.name}</h2>
          <p className="text-secondary">{format.extensions.map(ext => `.${ext}`).join(', ')} · {format.level}</p>
          <p>{format.evidence}{format.limits && ` · ${format.limits}`}</p>
          <dl className="format-operations">
            {(Object.keys(operations) as (keyof typeof operations)[]).map(key => (
              <div key={key}><dt>{operations[key]}</dt><dd>{format.operations[key]}</dd></div>
            ))}
            {format.tools.map(tool => <div key={tool.name}><dt>{tool.name}</dt><dd>{tool.status}</dd></div>)}
          </dl>
        </section>
      ))}
    </div>
  );
}
