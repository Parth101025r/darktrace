import { useMemo, useState } from 'react';
import { useCrawlerData } from '../../context/CrawlerContext';
import '../DarkWebCrawler/crawler-ops.css';

export default function ThreatIntelligence() {
  const { records, recordCount, loading, error, refresh } = useCrawlerData();
  const [query, setQuery] = useState('');
  const visibleRecords = useMemo(() => {
    const needle = query.trim().toLowerCase();
    return records.filter((record) =>
      !needle || [record.title, record.url, record.source, record.content]
        .some((value) => String(value || '').toLowerCase().includes(needle))
    );
  }, [records, query]);

  return (
    <section className="crawler-panel" aria-label="Collected crawler records">
      <header className="crawler-panel__header">
        <div>
          <h2>Collected records</h2>
          <p>{recordCount} normalized records stored by the crawler. Showing the most recent records.</p>
        </div>
        <button type="button" onClick={refresh} disabled={loading}>Refresh</button>
      </header>
      {error && <p role="alert" className="crawler-error">{error}</p>}
      <label className="crawler-search">
        <span>Search collected content</span>
        <input value={query} onChange={(event) => setQuery(event.target.value)} type="search" />
      </label>
      {visibleRecords.length ? visibleRecords.map((record) => (
        <article className="crawler-record" key={record.record_id}>
          <header>
            <div>
              <h3>{record.title || 'Untitled crawler record'}</h3>
              <a href={record.url} target="_blank" rel="noreferrer">{record.url}</a>
            </div>
            <time>{record.collected_at ? new Date(record.collected_at).toLocaleString() : '—'}</time>
          </header>
          <p className="crawler-record__meta">{record.source} · {record.source_type}</p>
          <pre>{record.content}{record.content_truncated ? '\n\n[Preview truncated]' : ''}</pre>
        </article>
      )) : (
        <p className="crawler-empty">
          {loading ? 'Loading crawler records…' : records.length ? 'No records match this search.' : 'The crawler has not stored any records yet.'}
        </p>
      )}
    </section>
  );
}
