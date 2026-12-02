import { useCrawlerData } from '../../context/CrawlerContext';
import '../DarkWebCrawler/crawler-ops.css';
import './CommandCenter.css';

export default function CommandCenter() {
  const { sources, jobs, recordCount, loading, error, refresh } = useCrawlerData();
  const activeJobs = jobs.filter((job) => job.state === 'queued' || job.state === 'running').length;
  const failedJobs = jobs.filter((job) => job.state === 'failed' || job.state === 'dead').length;
  const fetched = jobs.reduce((sum, job) => sum + (job.stats?.fetched || 0), 0);

  return (
    <section className="cc">
      <header className="cc-head">
        <div>
          <h2>Collection status</h2>
          <p>Live totals from registered sources, backend crawl jobs and stored crawler records.</p>
        </div>
        <button type="button" onClick={refresh} disabled={loading}>Refresh</button>
      </header>
      {error && <p role="alert" className="crawler-error">{error}</p>}
      <section className="crawler-summary" aria-label="Crawler statistics">
        <div><span>Active sources</span><strong>{sources.length}</strong></div>
        <div><span>Queued / running jobs</span><strong>{activeJobs}</strong></div>
        <div><span>Successful fetches</span><strong>{fetched}</strong></div>
        <div><span>Stored records</span><strong>{recordCount}</strong></div>
        <div><span>Failed jobs</span><strong>{failedJobs}</strong></div>
      </section>
      <h3>Latest jobs</h3>
      {jobs.length ? jobs.slice(0, 10).map((job) => {
        const source = sources.find((item) => item.source_id === job.source_id);
        return (
          <article className="crawler-row" key={job.job_id}>
            <div><strong>{source?.name || job.source_id}</strong><span>{job.state} · {job.stats?.fetched || 0} fetched · {job.error || job.job_id}</span></div>
            <time>{job.finished_at || job.started_at || 'Not started'}</time>
          </article>
        );
      }) : <p className="crawler-empty">{loading ? 'Loading backend status…' : 'No crawler jobs yet.'}</p>}
    </section>
  );
}
