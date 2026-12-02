import { createContext, useCallback, useContext, useEffect, useMemo, useState } from 'react';
import { createCrawlJob, createSource, getCrawlerRecords, getCrawlJobs, getSources } from '../api';

const CrawlerContext = createContext(null);

export function CrawlerProvider({ children }) {
  const [sources, setSources] = useState([]);
  const [jobs, setJobs] = useState([]);
  const [records, setRecords] = useState([]);
  const [recordCount, setRecordCount] = useState(0);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');

  const refresh = useCallback(async () => {
    setError('');
    try {
      const [nextSources, nextJobs, nextRecords] = await Promise.all([
        getSources(),
        getCrawlJobs(),
        getCrawlerRecords(),
      ]);
      setSources(nextSources);
      setJobs(nextJobs);
      setRecords(nextRecords.records);
      setRecordCount(nextRecords.total);
    } catch (err) {
      setError(err.message || 'Could not load crawler data');
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    refresh();
    const timer = window.setInterval(refresh, 5000);
    return () => window.clearInterval(timer);
  }, [refresh]);

  const startCrawl = useCallback(async (sourceId) => {
    setError('');
    try {
      const job = await createCrawlJob({
        intent_id: globalThis.crypto?.randomUUID?.() || `crawl-${Date.now()}`,
        source_id: sourceId,
        kind: 'manual',
      });
      setJobs((current) => [job, ...current]);
      await refresh();
      return job;
    } catch (err) {
      setError(err.message || 'Could not start the crawler');
      throw err;
    }
  }, [refresh]);

  const registerSource = useCallback(async (source) => {
    setError('');
    try {
      const created = await createSource(source);
      await refresh();
      return created;
    } catch (err) {
      setError(err.message || 'Could not register the source');
      throw err;
    }
  }, [refresh]);

  const status = jobs.some((job) => job.state === 'running')
    ? 'running'
    : jobs.some((job) => job.state === 'queued')
      ? 'queued'
      : jobs.length
        ? 'idle'
        : 'not configured';

  const value = useMemo(
    () => ({ sources, jobs, records, recordCount, loading, error, status, refresh, startCrawl, registerSource }),
    [sources, jobs, records, recordCount, loading, error, status, refresh, startCrawl, registerSource]
  );
  return <CrawlerContext.Provider value={value}>{children}</CrawlerContext.Provider>;
}

export function useCrawlerData() {
  const value = useContext(CrawlerContext);
  if (!value) throw new Error('useCrawlerData must be used within CrawlerProvider');
  return value;
}

export function useCrawlerStatus() {
  const { status } = useCrawlerData();
  return { status };
}
