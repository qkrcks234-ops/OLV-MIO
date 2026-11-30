import { useId, useState, useSyncExternalStore } from 'react';
import {
  type AppearanceId,
  getAppearanceModelKey,
  getAppearanceSnapshot,
  resetAppearance,
  setAppearanceOutfit,
  subscribeAppearance,
  toggleAppearance,
} from '@cubismsdksamples/lappappearancestudio';
import './appearance-studio.css';

export function AppearanceStudio({ modelUrl }: { modelUrl?: string }): JSX.Element {
  const [expanded, setExpanded] = useState(false);
  const controlsId = useId();
  const snapshot = useSyncExternalStore(subscribeAppearance, getAppearanceSnapshot);
  const current = snapshot.modelKey !== '' && snapshot.modelKey === getAppearanceModelKey(modelUrl);
  const status = current ? snapshot.status : 'waiting';
  const ready = status === 'ready';
  const activeIds = ready ? snapshot.activeIds : [];
  const isActive = (id: AppearanceId) => activeIds.includes(id);

  const appearanceButton = (id: AppearanceId, label: string, onClick: () => void) => (
    <button
      type="button"
      aria-pressed={isActive(id)}
      onClick={onClick}
    >
      {label}
    </button>
  );

  return (
    <section
      className="appearance-studio"
      aria-label="MIO Appearance Studio"
      onPointerDown={(event) => event.stopPropagation()}
      onPointerMove={(event) => event.stopPropagation()}
      onMouseDown={(event) => event.stopPropagation()}
      onMouseMove={(event) => event.stopPropagation()}
      onMouseUp={(event) => event.stopPropagation()}
      onContextMenu={(event) => event.stopPropagation()}
    >
      <button
        className="appearance-studio__toggle"
        type="button"
        aria-controls={controlsId}
        aria-expanded={expanded}
        onClick={() => setExpanded(!expanded)}
      >
        MIO Appearance Studio <span aria-hidden="true">{expanded ? '−' : '+'}</span>
      </button>
      <div className="appearance-studio__body" id={controlsId} hidden={!expanded}>
        {(status === 'waiting' || status === 'loading') && <p role="status">Waiting for Live2D model…</p>}
        {status === 'unsupported' && <p role="status">Appearance controls are available for Alexia.</p>}
        <fieldset disabled={!ready}>
          <legend>Outfit</legend>
          <button
            type="button"
            aria-pressed={!isActive('yf') && !isActive('yfmz')}
            onClick={() => setAppearanceOutfit(null)}
          >
            Default
          </button>
          {appearanceButton('yf', 'Pajamas (hood up)', () => setAppearanceOutfit('yf'))}
          {appearanceButton('yfmz', 'Pajamas (hood down)', () => setAppearanceOutfit('yfmz'))}
        </fieldset>
        <fieldset disabled={!ready}>
          <legend>Eye color</legend>
          {appearanceButton('yjys1', 'Eye color 1', () => toggleAppearance('yjys1'))}
          {appearanceButton('yjys2', 'Eye color 2', () => toggleAppearance('yjys2'))}
        </fieldset>
        <fieldset disabled={!ready}>
          <legend>Pose</legend>
          {appearanceButton('zs1', 'Pose 1', () => toggleAppearance('zs1'))}
        </fieldset>
        <p>Choose either pajamas or Pose 1 (crossed arms).</p>
        <div className="appearance-studio__footer">
          <div aria-live="polite">Active IDs <code>{activeIds.join(', ') || '—'}</code></div>
          <button type="button" disabled={!ready} onClick={resetAppearance}>Reset all</button>
        </div>
        {current && snapshot.error && <p role="alert">{snapshot.error}</p>}
        {ready && snapshot.conflicts.length > 0 && (
          <p role="alert">Appearance conflict · {snapshot.conflicts.join(', ')}</p>
        )}
        {ready && snapshot.emotionOverlap.length > 0 && (
          <p role="status">Shared with emotion · {snapshot.emotionOverlap.join(', ')}</p>
        )}
      </div>
    </section>
  );
}
