import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';

const api = vi.hoisted(() => ({
  createCrawlJob: vi.fn(),
  getCrawlerRecords: vi.fn(),
  getCrawlJobs: vi.fn(),
  getSources: vi.fn(),
}));

vi.mock('../api', () => api);

import { CrawlerProvider } from './CrawlerContext';
import CrawlerTab from '../modules/DarkWebCrawler/CrawlerTab';
import ThreatIntelligence from '../modules/ThreatIntelligence/ThreatIntelligence';

const source = {
  source_id: 'src-actual',
  name: 'Authorized research source',
  source_type: 'forum',
  onion_addr: 'https://research.example.test',
  status: 'active',
};
const record = {
  record_id: 'record-actual',
  source: source.source_id,
  source_type: 'forum',
  title: 'Collected page title',
  url: 'https://research.example.test/page',
  content: 'Actual normalized content returned by the crawler.',
  collected_at: '2026-12-02T00:00:00Z',
};

beforeEach(() => {
  api.getSources.mockResolvedValue([source]);
  api.getCrawlJobs.mockResolvedValue([]);
  api.getCrawlerRecords.mockResolvedValue({ records: [record], total: 1 });
  api.createCrawlJob.mockResolvedValue({ job_id: 'job-actual', source_id: source.source_id, state: 'queued' });
});

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

describe('backend crawler data', () => {
  it('starts a real job for a registered source and displays backend job state', async () => {
    render(<CrawlerProvider><CrawlerTab /></CrawlerProvider>);
    await screen.findByText('Authorized research source (forum)');
    api.getCrawlJobs.mockResolvedValue([
      { job_id: 'job-actual', source_id: source.source_id, state: 'queued', kind: 'manual', stats: {} },
    ]);
    fireEvent.click(screen.getByRole('button', { name: 'Start crawl' }));
    await waitFor(() => expect(api.createCrawlJob).toHaveBeenCalledWith(
      expect.objectContaining({ source_id: source.source_id, kind: 'manual' })
    ));
    expect(await screen.findByText(/Authorized research source · queued/)).toBeTruthy();
  });

  it('renders only normalized records returned by the crawler-record API', async () => {
    render(<CrawlerProvider><ThreatIntelligence /></CrawlerProvider>);
    expect(await screen.findByText('Collected page title')).toBeTruthy();
    expect(screen.getByText(record.content)).toBeTruthy();
  });
});
