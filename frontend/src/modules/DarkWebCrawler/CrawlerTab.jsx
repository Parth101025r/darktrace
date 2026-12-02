import { useState } from 'react';
import { useCrawlerData } from '../../context/CrawlerContext';
import './crawler-ops.css';

const displayDate = (value) => (value ? new Date(value).toLocaleString() : '—');

export default function CrawlerTab() {
  const { sources, jobs, records, recordCount, loading, error, startCrawl, registerSource, refresh } = useCrawlerData();
  const [sourceId, setSourceId] = useState('');
  const [starting, setStarting] = useState(false);
  const [registering, setRegistering] = useState(false);
  const [sourceFormOpen, setSourceFormOpen] = useState(false);

  const selectedSource = sources.find((source) => source.source_id === sourceId) || sources[0];
  const totalFetched = jobs.reduce((sum, job) => sum + (job.stats?.fetched || 0), 0);

  const start = async () => {
    if (!selectedSource) return;
    setStarting(true);
    try {
      await startCrawl(selectedSource.source_id);
    } catch {
      // The context publishes the API error in the panel.
    } finally {
      setStarting(false);
    }
  };

  const addSource = async (event) => {
    event.preventDefault();
    const formElement = event.currentTarget;
    const form = new FormData(formElement);
    setRegistering(true);
    try {
      const created = await registerSource({
        name: form.get('name'),
        source_type: form.get('source_type'),
        onion_addr: form.get('url'),
        auth_ref: form.get('auth_ref'),
      });
      setSourceId(created.source_id);
      formElement.reset();
      setSourceFormOpen(false);
    } catch {
      // The context publishes the API error in the panel.
    } finally {
      setRegistering(false);
    }
  };

  return (
    <section className="crawler-panel" aria-label="Crawler operations">
      <header className="crawler-panel__header">
        <div>
          <h2>Authorized sources</h2>
          <p>Jobs run through the M2 crawler pipeline; fetches and records shown here are persisted backend results.</p>
        </div>
        <button type="button" onClick={refresh} disabled={loading}>Refresh</button>
      </header>

      {error && <p role="alert" className="crawler-error">{error}</p>}

      <div className="crawler-summary">
        <div><span>Active sources</span><strong>{sources.length}</strong></div>
        <div><span>Crawl jobs</span><strong>{jobs.length}</strong></div>
        <div><span>Successful fetches</span><strong>{totalFetched}</strong></div>
        <div><span>Records stored</span><strong>{recordCount}</strong></div>
      </div>

      {sources.length > 0 ? (
        <div className="crawler-start">
          <label htmlFor="crawl-source">Source</label>
          <select
            id="crawl-source"
            value={sourceId || selectedSource?.source_id || ''}
            onChange={(event) => setSourceId(event.target.value)}
          >
            {sources.map((source) => (
              <option key={source.source_id} value={source.source_id}>
                {source.name} ({source.source_type})
              </option>
            ))}
          </select>
          <button type="button" onClick={start} disabled={starting || loading}>
            {starting ? 'Queueing…' : 'Start crawl'}
          </button>
        </div>
      ) : (
        <p className="crawler-empty">
          {loading ? 'Loading registered sources…' : 'No active source is configured. Add an authorized source with an HTTP(S) URL to enable crawling.'}
        </p>
      )}
      <button type="button" onClick={() => setSourceFormOpen((open) => !open)}>
        {sourceFormOpen ? 'Cancel source registration' : 'Register authorized source'}
      </button>
      {sourceFormOpen && (
        <form className="crawler-register" onSubmit={addSource}>
          <label>Source name<input name="name" required /></label>
          <label>HTTP(S) URL<input name="url" type="url" required placeholder="https://…" /></label>
          <label>Source type
            <select name="source_type" defaultValue="forum">
              {['onion_site', 'forum', 'marketplace', 'paste', 'blog', 'i2p_site'].map((type) => (
                <option key={type} value={type}>{type}</option>
              ))}
            </select>
          </label>
          <label>Authorization reference<input name="auth_ref" required /></label>
          <button type="submit" disabled={registering}>{registering ? 'Registering…' : 'Save authorized source'}</button>
        </form>
      )}

      <div className="crawler-section">
        <h3>Registered sources</h3>
        {sources.map((source) => (
          <article className="crawler-row" key={source.source_id}>
            <div><strong>{source.name}</strong><span>{source.onion_addr || 'No URL registered'}</span></div>
            <span>{source.health?.status || source.health_status || source.status}</span>
          </article>
        ))}
      </div>

      <div className="crawler-section">
        <h3>Recent crawl jobs</h3>
        {jobs.length ? jobs.slice(0, 20).map((job) => {
          const source = sources.find((item) => item.source_id === job.source_id);
          return (
            <article className="crawler-row" key={job.job_id}>
              <div>
                <strong>{source?.name || job.source_id} · {job.state}</strong>
                <span>{displayDate(job.started_at || job.finished_at)} · fetched {job.stats?.fetched || 0}, skipped {job.stats?.fetch_skipped_incremental || 0}, failed {job.stats?.fetch_failed || 0}</span>
                {job.error && <span className="crawler-error">{job.error}</span>}
              </div>
              <span>{job.kind}</span>
            </article>
          );
        }) : <p className="crawler-empty">{loading ? 'Loading crawl jobs…' : 'No crawl jobs have run.'}</p>}
      </div>
    </section>
  );
}
