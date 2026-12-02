import { PageHeader } from './PageShell';
import CrawlerTab from '../modules/DarkWebCrawler/CrawlerTab'; // Himanshu

export default function DarkWebCrawler() {
  return (
    <div className="page">
      <PageHeader
        eyebrow="Collection"
        title="Dark Web Crawler"
        description="Run the authorized M2 crawler against registered sources and inspect real pipeline results."
      />
      <div className="crawler-host">
        <CrawlerTab />
      </div>
    </div>
  );
}
