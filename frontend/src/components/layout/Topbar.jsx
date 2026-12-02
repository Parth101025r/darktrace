// Top bar for navigation and the real crawler status.
import { useEffect, useState } from 'react';
import { useApp } from '../../context/AppContext';
import { useCrawlerStatus } from '../../context/CrawlerContext';
import Icon from './Icon';
import { TABS } from './Sidebar';

function Clock() {
  const [t, setT] = useState(new Date());
  useEffect(() => {
    const iv = setInterval(() => setT(new Date()), 1000);
    return () => clearInterval(iv);
  }, []);
  return <span className="mono clock">{t.toISOString().slice(11, 19)} UTC</span>;
}

export default function Topbar() {
  const { activeTab, rainEnabled, setRainEnabled, setPaletteOpen } = useApp();
  const { status: fleetStatus } = useCrawlerStatus();
  const tab = TABS.find((t) => t.id === activeTab);
  const isMac = typeof navigator !== 'undefined' && /Mac|iPhone|iPad/.test(navigator.platform);

  return (
    <>
      <header className="topbar">
        <div className="crumbs">
          <span className="muted">DarkTrace</span>
          <Icon name="chevron" size={14} />
          <strong key={tab.id}>{tab.label}</strong>
        </div>

        <button className="cmd-btn" data-magnetic onClick={() => setPaletteOpen(true)} aria-label="Open command palette">
          <Icon name="search" size={15} />
          <span>Search or run a command…</span>
          <kbd>{isMac ? '⌘' : 'Ctrl'} K</kbd>
        </button>

        <div className="topbar-right">
          <span className={`live-pill ${fleetStatus === 'running' ? '' : 'is-off'}`}>
            <i />
            {fleetStatus.toUpperCase()}
          </span>
          <Clock />
          <button
            data-magnetic
            className={`icon-btn ${rainEnabled ? 'on' : ''}`}
            onClick={() => setRainEnabled(!rainEnabled)}
            title={rainEnabled ? 'Turn off digital rain' : 'Turn on digital rain'}
            aria-label="Toggle digital rain"
            aria-pressed={rainEnabled}
          >
            <Icon name="rain" />
          </button>
        </div>
      </header>
    </>
  );
}
